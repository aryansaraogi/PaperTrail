"""Store incoming files and queue them for processing."""

import hashlib
import shutil
from dataclasses import dataclass

from sqlalchemy import delete, exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import get_settings
from core.events import publish_status
from core.models import (
    ContractParty,
    Document,
    FieldProvenance,
    Invoice,
    Job,
    PurchaseOrder,
    Receipt,
    Vendor,
)
from core.types import DocSource

# Decided by content, not by file name or the browser's Content-Type.
_SIGNATURES = (
    (b"%PDF-", "application/pdf", ".pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
)


class UnsupportedFile(ValueError):
    """Not a PDF, PNG or JPEG, or too large."""


@dataclass(frozen=True)
class Ingested:
    document: Document
    created: bool


def sniff_type(data: bytes) -> tuple[str, str]:
    for signature, mime, extension in _SIGNATURES:
        # The PDF spec allows junk before the header; readers accept it in the first 1 KB.
        if data.startswith(signature) or (mime == "application/pdf" and signature in data[:1024]):
            return mime, extension
    raise UnsupportedFile("Only PDF, PNG and JPEG files are supported")


def ingest(session: Session, filename: str, data: bytes, source: DocSource) -> Ingested:
    """Store a file once per content hash, create its row and queue a job.

    A file that was already ingested returns the existing document and queues nothing.
    """
    settings = get_settings()
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise UnsupportedFile(f"File is larger than {settings.max_upload_mb} MB")
    mime, extension = sniff_type(data)
    digest = hashlib.sha256(data).hexdigest()

    path = settings.originals_dir / f"{digest}{extension}"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(data)

    document_id = session.scalar(
        insert(Document)
        .values(
            original_filename=filename,
            storage_path=f"originals/{path.name}",
            sha256=digest,
            mime_type=mime,
            source=source,
        )
        .on_conflict_do_nothing(index_elements=[Document.sha256])
        .returning(Document.id)
    )
    if document_id is None:
        existing = session.scalars(select(Document).where(Document.sha256 == digest)).one()
        return Ingested(existing, created=False)

    document = session.get_one(Document, document_id)
    enqueue_document(session, document)
    return Ingested(document, created=True)


def enqueue_document(session: Session, document: Document, doc_type: str | None = None) -> Job:
    """Queue processing. `doc_type` skips classification, for when a person chose the type."""
    job = Job(
        kind="process_document",
        document_id=document.id,
        payload={"doc_type": doc_type} if doc_type else {},
    )
    session.add(job)
    document.status = "queued"
    document.error = None
    session.flush()
    publish_status(session, document, "queued")
    return job


def is_processing(session: Session, document_id: int, *, running_only: bool = False) -> bool:
    active = ("running",) if running_only else ("pending", "running", "retry_wait")
    return bool(
        session.scalar(
            select(exists().where(Job.document_id == document_id, Job.status.in_(active)))
        )
    )


def clear_provenance(session: Session, document_id: int) -> None:
    """Remove a document's provenance, and vendors known only through it. Call this after
    deleting the document's records."""
    vendor_ids = select(FieldProvenance.row_id).where(
        FieldProvenance.table_name == "vendors", FieldProvenance.document_id == document_id
    )
    candidates = set(session.scalars(vendor_ids))
    session.execute(delete(FieldProvenance).where(FieldProvenance.document_id == document_id))
    if candidates:
        used = [
            exists().where(model.vendor_id == Vendor.id)
            for model in (Invoice, Receipt, PurchaseOrder, ContractParty)
        ]
        known_elsewhere = exists().where(
            FieldProvenance.table_name == "vendors", FieldProvenance.row_id == Vendor.id
        )
        session.execute(
            delete(Vendor)
            .where(Vendor.id.in_(candidates), ~known_elsewhere, *(~u for u in used))
            .execution_options(synchronize_session=False)
        )


def delete_document(session: Session, document: Document) -> None:
    """Delete a document with everything extracted from it. Files: see `remove_files`."""
    document_id = document.id
    for model in (Invoice, Receipt, PurchaseOrder):
        session.execute(delete(model).where(model.document_id == document_id))
    clear_provenance(session, document_id)
    session.execute(delete(Document).where(Document.id == document_id))
    publish_status(session, document, "deleted")


def remove_files(document: Document) -> None:
    settings = get_settings()
    (settings.storage_dir / document.storage_path).unlink(missing_ok=True)
    shutil.rmtree(settings.page_images_dir / document.sha256, ignore_errors=True)
