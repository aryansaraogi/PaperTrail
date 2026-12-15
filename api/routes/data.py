"""Browse the extracted tables, and trace each value back to its page."""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Response
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session

from api.deps import DbSession
from core.catalog import DESCRIPTIONS
from core.config import get_settings
from core.export import export_workbook
from core.models import (
    BUSINESS_MODELS,
    Contract,
    Document,
    FieldProvenance,
    Invoice,
    Mutable,
    Page,
    PurchaseOrder,
    Vendor,
)
from core.sqlsafe import plain

router = APIRouter(tags=["data"])

# What to show instead of a bare foreign key.
_LABELS: dict[str, tuple[type[Any], Any]] = {
    "vendor_id": (Vendor, Vendor.name),
    "invoice_id": (Invoice, Invoice.invoice_number),
    "purchase_order_id": (PurchaseOrder, PurchaseOrder.po_number),
    "contract_id": (Contract, Contract.title),
    "document_id": (Document, Document.original_filename),
}
_HIDDEN = {"created_at", "updated_at", "normalized_name"}


def _model(name: str) -> type[Mutable]:
    model = BUSINESS_MODELS.get(name)
    if model is None:
        raise HTTPException(404, f"There is no table called {name}")
    return model


def _kind(column: Any) -> str:
    if column.name == "id" or column.foreign_keys:
        return "id"
    name = column.type.python_type.__name__
    return {"Decimal": "number", "int": "number", "date": "date"}.get(name, "text")


@router.get("/export/xlsx")
def export_all(session: DbSession) -> Response:
    """Every business table, and the documents, as sheets of one Excel file."""
    return Response(
        export_workbook(session),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="papertrail-data-{date.today()}.xlsx"'
        },
    )


@router.get("/tables")
def tables(session: DbSession) -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "description": DESCRIPTIONS[name],
            "row_count": session.scalar(select(func.count()).select_from(model)),
        }
        for name, model in BUSINESS_MODELS.items()
    ]


@router.get("/tables/{name}")
def table_rows(
    session: DbSession,
    name: str,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    sort: str | None = None,
    filter: Annotated[str | None, Query(max_length=200)] = None,
) -> dict[str, Any]:
    """`sort` is a column name, with "-" in front for descending. `filter` is matched
    against every column, including the names behind vendor_id and the like."""
    model = _model(name)
    columns = [c for c in model.__table__.columns if c.name not in _HIDDEN]  # type: ignore[attr-defined]
    labels = {c.name: _LABELS[c.name] for c in columns if c.name in _LABELS}

    query = select(model)
    count = select(func.count()).select_from(model)
    if filter and filter.strip():
        pattern = "%{}%".format(
            filter.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        matches = [cast(c, String).ilike(pattern) for c in columns if c.name not in labels]
        matches += [
            getattr(model, column).in_(select(other.id).where(label.ilike(pattern)))
            for column, (other, label) in labels.items()
        ]
        query, count = query.where(or_(*matches)), count.where(or_(*matches))

    if sort:
        column_name = sort.removeprefix("-")
        if column_name not in {c.name for c in columns}:
            raise HTTPException(422, f"Cannot sort by {column_name}")
        key: Any = getattr(model, column_name)
        if column_name in labels:
            other, label = labels[column_name]
            key = select(label).where(other.id == key).scalar_subquery()
        query = query.order_by(key.desc().nulls_last() if sort[0] == "-" else key.asc())
    query = query.order_by(model.id.desc()).limit(page_size).offset((page - 1) * page_size)

    rows = session.scalars(query).all()
    doubtful = _doubtful_cells(session, name, [row.id for row in rows])
    return {
        "name": name,
        "columns": [{"name": c.name, "kind": _kind(c)} for c in columns],
        "rows": [
            {c.name: plain(getattr(row, c.name)) for c in columns}
            | {"_doubtful": doubtful.get(row.id, [])}
            for row in rows
        ],
        "labels": {
            column: _label_map(session, other, label, {getattr(r, column) for r in rows})
            for column, (other, label) in labels.items()
        },
        "total": session.scalar(count),
        "page": page,
        "page_size": page_size,
    }


def _label_map(session: Session, other: type[Any], label: Any, ids: set[Any]) -> dict[int, str]:
    found = session.execute(select(other.id, label).where(other.id.in_(ids - {None})))
    return {row_id: str(text) for row_id, text in found}


def _doubtful_cells(session: Session, table: str, row_ids: list[int]) -> dict[int, list[str]]:
    """Columns per row that the agent was unsure about and nobody has corrected."""
    cells: dict[int, list[str]] = {}
    for row_id, column in session.execute(
        select(FieldProvenance.row_id, FieldProvenance.column_name).where(
            FieldProvenance.table_name == table,
            FieldProvenance.row_id.in_(row_ids),
            or_(
                FieldProvenance.confidence < get_settings().review_confidence_threshold,
                FieldProvenance.bbox.is_(None),
            ),
            FieldProvenance.source == "agent",
        )
    ):
        cells.setdefault(row_id, []).append(column)
    return cells


@router.get("/records/{table}/{row_id}")
def record(session: DbSession, table: str, row_id: int) -> dict[str, Any]:
    row = session.get(_model(table), row_id)
    if row is None:
        raise HTTPException(404, "This record does not exist any more")
    columns = [c.name for c in row.__table__.columns if c.name not in _HIDDEN]  # type: ignore[attr-defined]
    provenance = session.execute(
        select(FieldProvenance, Page.width, Page.height, Document)
        .join(Document, Document.id == FieldProvenance.document_id)
        .outerjoin(
            Page,
            (Page.document_id == FieldProvenance.document_id)
            & (Page.page_number == FieldProvenance.page_number),
        )
        .where(FieldProvenance.table_name == table, FieldProvenance.row_id == row_id)
        .order_by(FieldProvenance.id)
    )
    return {
        "table": table,
        "row_id": row_id,
        "values": {c: plain(getattr(row, c)) for c in columns},
        "provenance": {
            p.column_name: {
                "value": p.value_text,
                "source_quote": p.source_quote,
                "page_number": p.page_number,
                "bbox": p.bbox,
                "confidence": float(p.confidence),
                "source": p.source,
                "page_width": width,
                "page_height": height,
                "document_id": document.id,
                "filename": document.original_filename,
                "mime_type": document.mime_type,
            }
            for p, width, height, document in provenance
        },
    }
