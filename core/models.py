"""SQLAlchemy models."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, get_args

from sqlalchemy import (
    ARRAY,
    CHAR,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from core import types as t

Money = Numeric(14, 2)
Confidence = Numeric(4, 3)


def one_of(column: str, literal: Any) -> CheckConstraint:
    values = ", ".join(f"'{v}'" for v in get_args(literal))
    return CheckConstraint(f"{column} IN ({values})", name=f"{column}_valid")


def document_fk(*, nullable: bool = False, ondelete: str = "CASCADE") -> Mapped[Any]:
    return mapped_column(
        ForeignKey("documents.id", ondelete=ondelete), nullable=nullable, index=True
    )


class Base(DeclarativeBase):
    type_annotation_map = {  # noqa: RUF012 (SQLAlchemy reads this as plain class state)
        str: Text,
        int: BigInteger,
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
        list[dict[str, Any]]: JSONB,
        list[str]: ARRAY(Text),
    }


Base.metadata.naming_convention = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s",
    "pk": "pk_%(table_name)s",
}


class Record:
    """Every table has a surrogate key and a creation time."""

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Mutable(Record):
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


# --- pipeline / system ------------------------------------------------------------------


class SystemState(Base):
    """Small key/value store for process state shared between worker and API:
    worker heartbeat, Claude health, queue pause."""

    __tablename__ = "system_state"

    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[dict[str, Any]]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Document(Mutable, Base):
    __tablename__ = "documents"
    __table_args__ = (
        one_of("doc_type", t.DocType),
        one_of("status", t.DocStatus),
        one_of("source", t.DocSource),
    )

    original_filename: Mapped[str]
    storage_path: Mapped[str]
    sha256: Mapped[str] = mapped_column(CHAR(64), unique=True)
    mime_type: Mapped[str]
    page_count: Mapped[int | None]
    doc_type: Mapped[str | None]
    doc_type_confidence: Mapped[Decimal | None] = mapped_column(Confidence)
    status: Mapped[str] = mapped_column(server_default="queued", index=True)
    source: Mapped[str] = mapped_column(server_default="upload")
    error: Mapped[str | None]


class Page(Record, Base):
    __tablename__ = "pages"
    __table_args__ = (UniqueConstraint("document_id", "page_number"),)

    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    page_number: Mapped[int]
    has_text_layer: Mapped[bool]
    ocr_used: Mapped[bool]
    text: Mapped[str]
    # [{text, x0, y0, x1, y1}] in PDF points, origin top-left, in reading order.
    words: Mapped[list[dict[str, Any]]]
    width: Mapped[float]
    height: Mapped[float]
    image_path: Mapped[str]


class Job(Mutable, Base):
    __tablename__ = "jobs"
    __table_args__ = (
        one_of("kind", t.JobKind),
        one_of("status", t.JobStatus),
        Index(None, "status", "run_after"),
    )

    document_id: Mapped[int | None] = document_fk(nullable=True)
    kind: Mapped[str]
    payload: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(server_default="pending")
    attempts: Mapped[int] = mapped_column(server_default="0")
    max_attempts: Mapped[int] = mapped_column(server_default="3")
    rate_limit_hits: Mapped[int] = mapped_column(server_default="0")
    run_after: Mapped[datetime] = mapped_column(server_default=func.now())
    locked_at: Mapped[datetime | None]
    last_error: Mapped[str | None]


class ExtractionRun(Record, Base):
    __tablename__ = "extraction_runs"
    __table_args__ = (one_of("stage", t.Stage), one_of("status", t.RunStatus))

    document_id: Mapped[int] = document_fk()
    stage: Mapped[str]
    runtime: Mapped[str]
    model: Mapped[str | None]
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    finished_at: Mapped[datetime | None]
    duration_ms: Mapped[int | None]
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    session_id: Mapped[str | None]
    exit_code: Mapped[int | None]
    status: Mapped[str] = mapped_column(server_default="running")
    raw_output: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))


class FieldProvenance(Record, Base):
    __tablename__ = "field_provenance"
    __table_args__ = (
        one_of("source", t.ProvenanceSource),
        Index(None, "table_name", "row_id"),
    )

    extraction_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("extraction_runs.id", ondelete="SET NULL")
    )
    document_id: Mapped[int] = document_fk()
    table_name: Mapped[str]
    row_id: Mapped[int]
    column_name: Mapped[str]
    value_text: Mapped[str | None]
    source_quote: Mapped[str | None]
    page_number: Mapped[int | None]
    # {x0, y0, x1, y1}; computed by the server from source_quote, never by the model.
    bbox: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    confidence: Mapped[Decimal] = mapped_column(Confidence)
    source: Mapped[str] = mapped_column(server_default="agent")


class ReviewItem(Record, Base):
    __tablename__ = "review_queue"
    __table_args__ = (one_of("reason", t.ReviewReason), one_of("status", t.ReviewStatus))

    document_id: Mapped[int] = document_fk()
    table_name: Mapped[str | None]
    row_id: Mapped[int | None]
    column_name: Mapped[str | None]
    reason: Mapped[str]
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    proposed_value: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="open", index=True)
    resolved_value: Mapped[str | None]
    resolved_at: Mapped[datetime | None]


class Issue(Record, Base):
    __tablename__ = "issue_log"
    __table_args__ = (
        one_of("severity", t.Severity),
        one_of("component", t.Component),
        Index(None, "resolved", "created_at"),
    )

    severity: Mapped[str]
    component: Mapped[str]
    # Issues outlive what they refer to: a deleted document keeps its failure history.
    document_id: Mapped[int | None] = document_fk(nullable=True, ondelete="SET NULL")
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    code: Mapped[str]
    message: Mapped[str]
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    resolved: Mapped[bool] = mapped_column(server_default=text("false"))


class Report(Record, Base):
    __tablename__ = "reports"
    __table_args__ = (one_of("kind", t.ReportKind), one_of("status", t.ReportStatus))

    kind: Mapped[str]
    template: Mapped[str]
    params: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    file_path: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="pending")
    error: Mapped[str | None]


class ReportSchedule(Mutable, Base):
    __tablename__ = "report_schedules"
    __table_args__ = (one_of("kind", t.ReportKind),)

    template: Mapped[str]
    kind: Mapped[str]
    params: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    cron: Mapped[str]
    enabled: Mapped[bool] = mapped_column(server_default=text("true"))
    last_run_at: Mapped[datetime | None]


# --- business ---------------------------------------------------------------------------


class Vendor(Mutable, Base):
    __tablename__ = "vendors"
    __table_args__ = (
        Index(
            "ix_vendors_normalized_name_trgm",
            "normalized_name",
            postgresql_using="gin",
            postgresql_ops={"normalized_name": "gin_trgm_ops"},
        ),
    )

    name: Mapped[str]
    normalized_name: Mapped[str] = mapped_column(unique=True)
    aliases: Mapped[list[str]] = mapped_column(server_default=text("'{}'::text[]"))
    gstin: Mapped[str | None] = mapped_column(index=True)
    tax_id: Mapped[str | None] = mapped_column(index=True)
    email: Mapped[str | None]
    phone: Mapped[str | None]
    address: Mapped[str | None]


class Invoice(Mutable, Base):
    __tablename__ = "invoices"
    __table_args__ = (UniqueConstraint("vendor_id", "invoice_number"),)

    document_id: Mapped[int] = document_fk()
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), index=True)
    invoice_number: Mapped[str]
    invoice_date: Mapped[date | None] = mapped_column(index=True)
    due_date: Mapped[date | None]
    currency: Mapped[str] = mapped_column(CHAR(3), server_default="INR")
    subtotal: Mapped[Decimal | None] = mapped_column(Money)
    tax_amount: Mapped[Decimal | None] = mapped_column(Money)
    total_amount: Mapped[Decimal] = mapped_column(Money)
    po_number: Mapped[str | None]
    bill_to: Mapped[str | None]


class LineItem(Mutable):
    """Columns shared by invoice and purchase order lines."""

    line_no: Mapped[int]
    description: Mapped[str]
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    unit_price: Mapped[Decimal | None] = mapped_column(Money)
    amount: Mapped[Decimal] = mapped_column(Money)
    tax_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))


class InvoiceLineItem(LineItem, Base):
    __tablename__ = "invoice_line_items"
    __table_args__ = (UniqueConstraint("invoice_id", "line_no"),)

    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"))


class Receipt(Mutable, Base):
    __tablename__ = "receipts"

    document_id: Mapped[int] = document_fk()
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), index=True)
    receipt_date: Mapped[date | None]
    currency: Mapped[str] = mapped_column(CHAR(3), server_default="INR")
    total_amount: Mapped[Decimal] = mapped_column(Money)
    payment_method: Mapped[str | None]


class PurchaseOrder(Mutable, Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (UniqueConstraint("vendor_id", "po_number"),)

    document_id: Mapped[int] = document_fk()
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), index=True)
    po_number: Mapped[str]
    po_date: Mapped[date | None]
    currency: Mapped[str] = mapped_column(CHAR(3), server_default="INR")
    total_amount: Mapped[Decimal] = mapped_column(Money)


class PurchaseOrderItem(LineItem, Base):
    __tablename__ = "purchase_order_items"
    __table_args__ = (UniqueConstraint("purchase_order_id", "line_no"),)

    purchase_order_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_orders.id", ondelete="CASCADE")
    )


class Contract(Mutable, Base):
    __tablename__ = "contracts"

    document_id: Mapped[int] = document_fk()
    title: Mapped[str]
    effective_date: Mapped[date | None]
    end_date: Mapped[date | None] = mapped_column(index=True)
    renewal_terms: Mapped[str | None]
    contract_value: Mapped[Decimal | None] = mapped_column(Money)
    currency: Mapped[str | None] = mapped_column(CHAR(3))
    governing_law: Mapped[str | None]


class ContractParty(Mutable, Base):
    __tablename__ = "contract_parties"
    __table_args__ = (one_of("role", t.PartyRole),)

    contract_id: Mapped[int] = mapped_column(
        ForeignKey("contracts.id", ondelete="CASCADE"), index=True
    )
    party_name: Mapped[str]
    role: Mapped[str]
    vendor_id: Mapped[int | None] = mapped_column(ForeignKey("vendors.id", ondelete="SET NULL"))


BUSINESS_MODELS: dict[str, type[Mutable]] = {
    "vendors": Vendor,
    "invoices": Invoice,
    "invoice_line_items": InvoiceLineItem,
    "receipts": Receipt,
    "purchase_orders": PurchaseOrder,
    "purchase_order_items": PurchaseOrderItem,
    "contracts": Contract,
    "contract_parties": ContractParty,
}

# Everything the read-only role may see.
READABLE_TABLES = (*BUSINESS_MODELS, "documents")
