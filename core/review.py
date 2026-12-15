"""Review items: what is waiting for a person, and what their decision changes."""

from datetime import UTC, date, datetime
from typing import Any, get_args

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import schemas
from core.documents import enqueue_document
from core.events import set_document_status
from core.models import (
    BUSINESS_MODELS,
    Document,
    FieldProvenance,
    Invoice,
    InvoiceLineItem,
    Mutable,
    ReviewItem,
    Vendor,
)
from core.types import DocType, PartyRole
from core.validation import ValidationResult, validate_document
from core.writes import normalize_vendor_name

# The values each check compares.
_CHECKED_COLUMNS = {
    "LINE_AMOUNT_MISMATCH": ("quantity", "unit_price", "amount"),
    "TOTAL_MISMATCH": ("subtotal", "tax_amount", "total_amount"),
    "LINE_ITEMS_MISMATCH": ("subtotal", "total_amount"),
    "DUE_BEFORE_INVOICE": ("invoice_date", "due_date"),
    "END_BEFORE_START": ("effective_date", "end_date"),
}


class ReviewError(Exception):
    """The decision cannot be applied. The message is meant for the person."""


def open_review_count(session: Session, document_id: int) -> int:
    count = session.scalar(
        select(func.count())
        .select_from(ReviewItem)
        .where(ReviewItem.document_id == document_id, ReviewItem.status == "open")
    )
    return count or 0


def settle_status(session: Session, document: Document) -> str:
    """A document counts as stored only with nothing left to review."""
    status = "needs_review" if open_review_count(session, document.id) else "stored"
    set_document_status(session, document, status)
    return status


def approve(session: Session, item: ReviewItem) -> None:
    """Accept the stored value, or the record, as it is."""
    _resolve(session, item, "approved", item.proposed_value)


def correctable_columns(item: ReviewItem) -> tuple[str, ...]:
    """The values a person may correct from this item. A failed check is about several
    values, and any of them can be the wrong one."""
    if item.row_id is None or item.column_name is None:
        return ()
    columns = _CHECKED_COLUMNS.get(item.details.get("code", ""), (item.column_name,))
    known = BUSINESS_MODELS[item.table_name or ""].__table__.columns  # type: ignore[attr-defined]
    return tuple(column for column in columns if column in known)


def correct(session: Session, item: ReviewItem, value: str, column: str | None = None) -> None:
    """Replace a value. For an unclear document type, process it again as that type.

    When the item is about a failed check that still fails afterwards, it stays open.
    """
    if item.reason == "unknown_doc_type":
        allowed = [t for t in get_args(DocType) if t != "unknown"]
        if value not in allowed:
            raise ReviewError(f"Choose one of: {', '.join(allowed)}")
        document = session.get_one(Document, item.document_id)
        _close(item, "corrected", value)
        document.doc_type = value
        enqueue_document(session, document, doc_type=value)
        return

    row = _row(session, item)
    column = column or item.column_name
    if row is None or column not in correctable_columns(item):
        raise ReviewError("This item is not about a single value. Approve or reject it")
    stored = set_field(session, row, column, value, item.document_id)

    still_failing = _failing_checks(session, item.document_id).get(_check_key(item))
    if still_failing is None:
        _resolve(session, item, "corrected", stored)
        return
    # The message and the agent's explanation describe the old values.
    details = {k: v for k, v in item.details.items() if k not in ("explanation", "likely_source")}
    item.details = details | {"message": still_failing.message}
    item.proposed_value = None
    session.flush()
    _close_fixed_checks(session, item.document_id)


def reject(session: Session, item: ReviewItem) -> None:
    """Drop what the item is about: the duplicate record, or the wrong value."""
    row = _row(session, item)
    if item.reason == "possible_duplicate":
        if row is not None:
            _delete_record(session, row)
    elif row is not None and item.column_name is not None:
        column = row.__table__.columns[item.column_name]  # type: ignore[attr-defined]
        if not column.nullable:
            raise ReviewError(
                f"{item.column_name.replace('_', ' ').capitalize()} is required. "
                "Enter the right value instead"
            )
        setattr(row, item.column_name, None)
        for provenance in _provenance(session, row, item.column_name):
            session.delete(provenance)
        session.flush()
    _resolve(session, item, "rejected", None)


def _delete_record(session: Session, row: Mutable) -> None:
    """Delete a record with its lines, their provenance, and questions about them."""
    doomed = {(str(row.__tablename__), row.id)}  # type: ignore[attr-defined]
    if isinstance(row, Invoice):
        lines = select(InvoiceLineItem.id).where(InvoiceLineItem.invoice_id == row.id)
        doomed |= {("invoice_line_items", line_id) for line_id in session.scalars(lines)}
    session.delete(row)
    for table, row_id in doomed:
        session.execute(
            delete(FieldProvenance).where(
                FieldProvenance.table_name == table, FieldProvenance.row_id == row_id
            )
        )
        for item in session.scalars(
            select(ReviewItem).where(
                ReviewItem.table_name == table,
                ReviewItem.row_id == row_id,
                ReviewItem.status == "open",
            )
        ):
            item.details = item.details | {"closed_by": "The record was discarded"}
            _close(item, "rejected", None)
    session.flush()


def set_field(session: Session, row: Mutable, column: str, value: str, document_id: int) -> str:
    """Store a value entered by a person. Returns it in normalized form."""
    parsed = _parse(row, column, value)
    table = str(row.__tablename__)  # type: ignore[attr-defined]
    try:
        with session.begin_nested():
            setattr(row, column, parsed)
            if isinstance(row, Vendor) and column == "name":
                row.normalized_name = normalize_vendor_name(parsed)
    except IntegrityError as exc:
        raise ReviewError(f"Another record already has this {column.replace('_', ' ')}") from exc

    existing = _provenance(session, row, column)
    provenance = existing[-1] if existing else None
    if provenance is None:
        provenance = FieldProvenance(
            document_id=document_id, table_name=table, row_id=row.id, column_name=column
        )
        session.add(provenance)
    # Quote and box stay: they still show where on the page this value belongs.
    provenance.value_text = str(parsed)
    provenance.confidence = 1  # type: ignore[assignment]
    provenance.source = "human"
    session.flush()
    return str(parsed)


def _parse(row: Mutable, column: str, value: str) -> Any:
    python_type = row.__table__.columns[column].type.python_type  # type: ignore[attr-defined]
    target: Any = schemas.TextValue
    if column == "currency":
        target = schemas.CurrencyValue
    elif column == "role":
        target = PartyRole
    elif python_type is date:
        target = schemas.DateValue
    elif column == "quantity":
        target = schemas.QuantityValue
    elif column == "tax_rate":
        target = schemas.PercentValue
    elif python_type is not str:
        target = schemas.MoneyValue
    try:
        return TypeAdapter(target).validate_python(value.strip())
    except ValidationError as exc:
        hint = " Use YYYY-MM-DD" if python_type is date else ""
        message = exc.errors()[0]["msg"].removeprefix("Value error, ")
        raise ReviewError(f"{message}.{hint}" if hint else message) from exc


def _row(session: Session, item: ReviewItem) -> Mutable | None:
    if item.table_name is None or item.row_id is None:
        return None
    return session.get(BUSINESS_MODELS[item.table_name], item.row_id)


def _provenance(session: Session, row: Mutable, column: str) -> list[FieldProvenance]:
    return list(
        session.scalars(
            select(FieldProvenance)
            .where(
                FieldProvenance.table_name == row.__tablename__,  # type: ignore[attr-defined]
                FieldProvenance.row_id == row.id,
                FieldProvenance.column_name == column,
            )
            .order_by(FieldProvenance.id)
        )
    )


def _close(item: ReviewItem, status: str, value: str | None) -> None:
    item.status = status
    item.resolved_value = value
    item.resolved_at = datetime.now(UTC)


def _resolve(session: Session, item: ReviewItem, status: str, value: str | None) -> None:
    _close(item, status, value)
    session.flush()
    if status != "approved":
        _close_fixed_checks(session, item.document_id)
    document = session.get_one(Document, item.document_id)
    if document.status in ("needs_review", "stored"):
        settle_status(session, document)


def _check_key(item: ReviewItem) -> tuple[Any, ...]:
    return (item.details.get("code"), item.table_name, item.row_id)


def _failing_checks(session: Session, document_id: int) -> dict[tuple[Any, ...], ValidationResult]:
    return {
        (r.code, r.target.table if r.target else None, r.target.row_id if r.target else None): r
        for r in validate_document(session, document_id)
        if not r.passed
    }


def _close_fixed_checks(session: Session, document_id: int) -> None:
    """Close failed checks that a correction has fixed, so nobody reviews them twice."""
    failing = _failing_checks(session, document_id)
    for item in session.scalars(
        select(ReviewItem).where(
            ReviewItem.document_id == document_id,
            ReviewItem.status == "open",
            ReviewItem.reason.in_(("validation_failed", "possible_duplicate")),
        )
    ):
        code = item.details.get("code")
        rechecked = code is not None and code not in ("NOTHING_EXTRACTED", "NO_STRUCTURED_OUTPUT")
        if rechecked and _check_key(item) not in failing:
            item.details = item.details | {"closed_by": "The check passes after a correction"}
            _close(item, "corrected", None)
    session.flush()
