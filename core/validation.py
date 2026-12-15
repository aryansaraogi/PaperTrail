"""Deterministic checks on extracted records. These run before any LLM validation:
arithmetic and formats do not need a model's opinion."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import exists, func, literal, or_, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import Session

from core.models import (
    Contract,
    Document,
    FieldProvenance,
    Invoice,
    InvoiceLineItem,
    Page,
    PurchaseOrder,
    PurchaseOrderItem,
    Receipt,
    ReviewItem,
    Vendor,
)

ABSOLUTE_TOLERANCE = Decimal("1.00")
RELATIVE_TOLERANCE = Decimal("0.005")
FUTURE_GRACE = timedelta(days=7)
DUPLICATE_WINDOW = timedelta(days=3)

GSTIN_PATTERN = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

CURRENCIES = frozenset(
    """
    AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN
    BWP BYN BZD CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD
    FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY
    KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP
    MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR
    RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT
    TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XCD XOF XPF YER ZAR ZMW
    ZWG
    """.split()
)


@dataclass(frozen=True)
class Target:
    """The stored value a check is about."""

    table: str
    row_id: int
    column: str | None = None


@dataclass(frozen=True)
class ValidationResult:
    code: str
    passed: bool
    message: str
    details: dict[str, Any] = field(default_factory=dict)
    target: Target | None = None


def close_enough(actual: Decimal, expected: Decimal) -> bool:
    tolerance = max(ABSOLUTE_TOLERANCE, abs(expected) * RELATIVE_TOLERANCE)
    return abs(actual - expected) <= tolerance


def check_line_total(
    amounts: Sequence[Decimal], subtotal: Decimal, target: Target | None = None
) -> ValidationResult:
    total = sum(amounts, Decimal(0))
    return ValidationResult(
        "LINE_ITEMS_MISMATCH",
        close_enough(total, subtotal),
        f"Line items add up to {total}, but the document says {subtotal}",
        {"line_items_sum": total, "expected": subtotal},
        target,
    )


def check_grand_total(
    subtotal: Decimal, tax: Decimal, total: Decimal, target: Target | None = None
) -> ValidationResult:
    return ValidationResult(
        "TOTAL_MISMATCH",
        close_enough(subtotal + tax, total),
        f"Subtotal {subtotal} plus tax {tax} is {subtotal + tax}, but the total is {total}",
        {"subtotal": subtotal, "tax_amount": tax, "total_amount": total},
        target,
    )


def check_line_arithmetic(
    quantity: Decimal, unit_price: Decimal, amount: Decimal, target: Target | None = None
) -> ValidationResult:
    expected = (quantity * unit_price).quantize(Decimal("0.01"))
    return ValidationResult(
        "LINE_AMOUNT_MISMATCH",
        close_enough(amount, expected),
        f"{quantity.normalize():f} × {unit_price} is {expected}, but the line says {amount}",
        {"quantity": quantity, "unit_price": unit_price, "amount": amount},
        target,
    )


def check_not_future(value: date, today: date, target: Target | None = None) -> ValidationResult:
    return ValidationResult(
        "DATE_IN_FUTURE",
        value <= today + FUTURE_GRACE,
        f"The date {value} is in the future",
        {"date": value},
        target,
    )


def check_date_order(
    start: date, end: date, code: str, message: str, target: Target | None = None
) -> ValidationResult:
    return ValidationResult(code, end >= start, message, {"start": start, "end": end}, target)


def check_dated(value: date | None, today: date, target: Target, name: str) -> ValidationResult:
    """The record's own date: present, and not in the future."""
    if value is None:
        return ValidationResult(
            "MISSING_VALUE",
            False,
            f"The {name} could not be read. Enter it from the document",
            {},
            target,
        )
    return check_not_future(value, today, target)


def check_currency(code: str, target: Target | None = None) -> ValidationResult:
    return ValidationResult(
        "INVALID_CURRENCY",
        code in CURRENCIES,
        f"{code} is not an ISO 4217 currency code",
        {"currency": code},
        target,
    )


def check_gstin(gstin: str, target: Target | None = None) -> ValidationResult:
    return ValidationResult(
        "INVALID_GSTIN",
        GSTIN_PATTERN.match(gstin) is not None,
        f"{gstin} is not a valid GSTIN",
        {"gstin": gstin},
        target,
    )


def _lines(
    items: Sequence[InvoiceLineItem | PurchaseOrderItem], table: str
) -> list[ValidationResult]:
    return [
        check_line_arithmetic(
            item.quantity, item.unit_price, item.amount, Target(table, item.id, "amount")
        )
        for item in items
        if item.quantity is not None and item.unit_price is not None
    ]


def _validate_invoice(session: Session, invoice: Invoice, today: date) -> list[ValidationResult]:
    def target(column: str) -> Target:
        return Target("invoices", invoice.id, column)

    items = session.scalars(
        select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice.id)
    ).all()
    subtotal, tax, total = invoice.subtotal, invoice.tax_amount, invoice.total_amount
    results = [
        check_currency(invoice.currency, target("currency")),
        check_dated(invoice.invoice_date, today, target("invoice_date"), "invoice date"),
        *_lines(items, "invoice_line_items"),
    ]
    if items:
        amounts = [i.amount for i in items]
        expected = subtotal if subtotal is not None else total - (tax or Decimal(0))
        result = check_line_total(amounts, expected, target("subtotal"))
        # Many invoices print each line with its tax included. Then the lines add up to the
        # total, not to the amount before tax, and nothing is wrong.
        if not result.passed and close_enough(sum(amounts, Decimal(0)), total):
            result = ValidationResult(
                result.code, True, "Line items include tax and add up to the total"
            )
        results.append(result)
    if subtotal is not None:
        results.append(
            check_grand_total(subtotal, tax or Decimal(0), total, target("total_amount"))
        )
    if invoice.due_date is not None and invoice.invoice_date is not None:
        results.append(
            check_date_order(
                invoice.invoice_date,
                invoice.due_date,
                "DUE_BEFORE_INVOICE",
                f"Due date {invoice.due_date} is before the invoice date {invoice.invoice_date}",
                target("due_date"),
            )
        )
    results.append(_check_duplicate_invoice(session, invoice))
    return results


def _check_duplicate_invoice(session: Session, invoice: Invoice) -> ValidationResult:
    """Same number written differently, or same total within a few days. An identical
    number is already refused by the unique constraint when the invoice is created."""
    others = session.scalars(
        select(Invoice).where(Invoice.vendor_id == invoice.vendor_id, Invoice.id != invoice.id)
    ).all()
    for other in others:
        same_number = _canonical(other.invoice_number) == _canonical(invoice.invoice_number)
        same_total = (
            other.total_amount == invoice.total_amount
            and other.invoice_date is not None
            and invoice.invoice_date is not None
            and abs(other.invoice_date - invoice.invoice_date) <= DUPLICATE_WINDOW
        )
        if same_number or same_total:
            return _duplicate("invoices", invoice.id, other.id, other.document_id)
    return _unstored_copy(session, invoice) or ValidationResult(
        "POSSIBLE_DUPLICATE", True, "No duplicate found"
    )


# Text matching. A document whose vendor could not be read stores no invoice, so record
# checks cannot see it. Its page text is kept, though, and still shows the invoice number
# and total. Both must match, and short numbers are ignored, so chance matches are rare.
MIN_TEXT_MATCH_LENGTH = 4


def _squashed_text() -> Any:
    """A document's page text, lowercase, letters and digits only, all pages joined."""
    letters_and_digits = func.regexp_replace(func.lower(Page.text), "[^a-z0-9]", "", "g")
    return func.string_agg(letters_and_digits, aggregate_order_by(literal(""), Page.page_number))


def _ascii_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _amount_key(amount: Decimal) -> str:
    """49,425.48 on the page and Decimal("49425.48") both become "4942548"."""
    return f"{amount:.2f}".replace(".", "").lstrip("-")


def _without_records() -> Any:
    """Documents that stored nothing and are not already known as a duplicate: a copy
    refused when its invoice was created has its own review item, and needs no second."""
    stored = [
        exists().where(model.document_id == Page.document_id)
        for model in (Invoice, Receipt, PurchaseOrder, Contract)
    ]
    return ~or_(*stored, _known_duplicate(Page.document_id))


def _known_duplicate(document_id: Any) -> Any:
    return exists().where(
        ReviewItem.document_id == document_id, ReviewItem.reason == "possible_duplicate"
    )


def _unstored_copy(session: Session, invoice: Invoice) -> ValidationResult | None:
    """A document that stored nothing but shows this invoice's number and total."""
    number = _ascii_key(invoice.invoice_number)
    if len(number) < MIN_TEXT_MATCH_LENGTH:
        return None
    text = _squashed_text().label("text")
    candidates = (
        select(Page.document_id, text)
        .where(Page.document_id != invoice.document_id, _without_records())
        .group_by(Page.document_id)
        .subquery()
    )
    match = session.execute(
        select(candidates.c.document_id, Document.original_filename)
        .join(Document, Document.id == candidates.c.document_id)
        .where(
            candidates.c.text.contains(number),
            candidates.c.text.contains(_amount_key(invoice.total_amount)),
        )
        .order_by(candidates.c.document_id)
        .limit(1)
    ).first()
    if match is None:
        return None
    return ValidationResult(
        "POSSIBLE_DUPLICATE",
        False,
        f"{match.original_filename} shows the same invoice number {invoice.invoice_number} and "
        f"total {invoice.total_amount}. Nothing was stored for it, so it may be this invoice.",
        {"other_document_id": match.document_id},
        Target("invoices", invoice.id),
    )


def _shows_stored_invoice(session: Session, document_id: int) -> ValidationResult | None:
    """For a document that stored nothing: a stored invoice whose number and total it shows."""
    if session.scalar(select(_known_duplicate(document_id))):
        return None
    text = session.scalar(select(_squashed_text()).where(Page.document_id == document_id))
    if not text:
        return None
    for row in session.execute(
        select(Invoice.id, Invoice.document_id, Invoice.invoice_number, Invoice.total_amount)
        .where(Invoice.document_id != document_id)
        .order_by(Invoice.id)
    ):
        number = _ascii_key(row.invoice_number)
        found = len(number) >= MIN_TEXT_MATCH_LENGTH and number in text
        if found and _amount_key(row.total_amount) in text:
            return ValidationResult(
                "POSSIBLE_DUPLICATE",
                False,
                f"This document shows invoice {row.invoice_number} with total "
                f"{row.total_amount}, already stored from document {row.document_id}.",
                {"other_row_id": row.id, "other_document_id": row.document_id},
            )
    return None


def _validate_receipt(session: Session, receipt: Receipt, today: date) -> list[ValidationResult]:
    # Receipts have no number, and buying the same thing on consecutive days is normal,
    # so only the same day counts here.
    other = (
        session.scalars(
            select(Receipt).where(
                Receipt.vendor_id == receipt.vendor_id,
                Receipt.id != receipt.id,
                Receipt.total_amount == receipt.total_amount,
                Receipt.receipt_date == receipt.receipt_date,
            )
        ).first()
        if receipt.receipt_date is not None
        else None
    )
    return [
        check_currency(receipt.currency, Target("receipts", receipt.id, "currency")),
        check_dated(
            receipt.receipt_date, today, Target("receipts", receipt.id, "receipt_date"), "date"
        ),
        _duplicate("receipts", receipt.id, other.id, other.document_id)
        if other
        else ValidationResult("POSSIBLE_DUPLICATE", True, "No duplicate found"),
    ]


def _validate_purchase_order(
    session: Session, order: PurchaseOrder, today: date
) -> list[ValidationResult]:
    items = session.scalars(
        select(PurchaseOrderItem).where(PurchaseOrderItem.purchase_order_id == order.id)
    ).all()
    results = [
        check_currency(order.currency, Target("purchase_orders", order.id, "currency")),
        check_dated(
            order.po_date, today, Target("purchase_orders", order.id, "po_date"), "order date"
        ),
        *_lines(items, "purchase_order_items"),
    ]
    if items:
        # Only the total is stored, and it may include tax, so it can exceed the lines.
        total = sum((i.amount for i in items), Decimal(0))
        results.append(
            ValidationResult(
                "LINE_ITEMS_MISMATCH",
                total <= order.total_amount or close_enough(total, order.total_amount),
                f"Line items add up to {total}, more than the total {order.total_amount}",
                {"line_items_sum": total, "total_amount": order.total_amount},
                Target("purchase_orders", order.id, "total_amount"),
            )
        )
    return results


def _validate_contract(contract: Contract) -> list[ValidationResult]:
    target = Target("contracts", contract.id, "effective_date")
    if contract.effective_date is None:
        return [check_dated(None, date.today(), target, "start date")]
    results = []
    if contract.currency is not None:
        results.append(
            check_currency(contract.currency, Target("contracts", contract.id, "currency"))
        )
    if contract.end_date is not None:
        results.append(
            check_date_order(
                contract.effective_date,
                contract.end_date,
                "END_BEFORE_START",
                f"End date {contract.end_date} is before the start {contract.effective_date}",
                Target("contracts", contract.id, "end_date"),
            )
        )
    return results


def _duplicate(table: str, row_id: int, other_id: int, other_document: int) -> ValidationResult:
    return ValidationResult(
        "POSSIBLE_DUPLICATE",
        False,
        f"Looks like a duplicate of record {other_id}, from document {other_document}",
        {"other_row_id": other_id, "other_document_id": other_document},
        Target(table, row_id),
    )


def _canonical(number: str) -> str:
    return "".join(c for c in number.casefold() if c.isalnum())


def validate_document(
    session: Session, document_id: int, today: date | None = None
) -> list[ValidationResult]:
    """Run every check on the records extracted from one document."""
    today = today or date.today()
    results: list[ValidationResult] = []
    for invoice in session.scalars(select(Invoice).where(Invoice.document_id == document_id)):
        results += _validate_invoice(session, invoice, today)
    for receipt in session.scalars(select(Receipt).where(Receipt.document_id == document_id)):
        results += _validate_receipt(session, receipt, today)
    for order in session.scalars(
        select(PurchaseOrder).where(PurchaseOrder.document_id == document_id)
    ):
        results += _validate_purchase_order(session, order, today)
    for contract in session.scalars(select(Contract).where(Contract.document_id == document_id)):
        results += _validate_contract(contract)
    if not results and (copy := _shows_stored_invoice(session, document_id)):
        results.append(copy)

    # Only vendors whose GSTIN came from this document, not every vendor it mentions.
    for vendor in session.scalars(
        select(Vendor)
        .join(FieldProvenance, FieldProvenance.row_id == Vendor.id)
        .where(
            FieldProvenance.table_name == "vendors",
            FieldProvenance.column_name == "gstin",
            FieldProvenance.document_id == document_id,
        )
        .distinct()
    ):
        if vendor.gstin:
            results.append(check_gstin(vendor.gstin, Target("vendors", vendor.id, "gstin")))
    return results


def open_review_for(document_id: int, result: ValidationResult) -> ReviewItem:
    """The review item for a failed check."""
    target = result.target
    return ReviewItem(
        document_id=document_id,
        table_name=target.table if target else None,
        row_id=target.row_id if target else None,
        column_name=target.column if target else None,
        reason=(
            "possible_duplicate" if result.code == "POSSIBLE_DUPLICATE" else "validation_failed"
        ),
        details={
            "code": result.code,
            "message": result.message,
            **{k: v if isinstance(v, int) else str(v) for k, v in result.details.items()},
        },
    )
