"""Upload, list, inspect, reprocess and delete documents."""

from typing import Annotated, Any

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from api.deps import DbSession, review_json
from core.config import get_settings
from core.db import session_scope
from core.documents import (
    UnsupportedFile,
    delete_document,
    enqueue_document,
    ingest,
    is_processing,
    remove_files,
)
from core.models import (
    Contract,
    Document,
    ExtractionRun,
    Invoice,
    Job,
    Page,
    PurchaseOrder,
    Receipt,
    ReviewItem,
)
from core.sqlsafe import plain
from core.types import DocStatus, DocType

router = APIRouter(prefix="/documents", tags=["documents"])

# How each kind of record is named in the document view.
_RECORD_LABELS = (
    (Invoice, Invoice.invoice_number),
    (Receipt, Receipt.receipt_date),
    (PurchaseOrder, PurchaseOrder.po_number),
    (Contract, Contract.title),
)


def get_document(session: Session, document_id: int) -> Document:
    document = session.get(Document, document_id)
    if document is None:
        raise HTTPException(404, "This document does not exist")
    return document


def _summary(document: Document) -> dict[str, Any]:
    return {
        "id": document.id,
        "filename": document.original_filename,
        "mime_type": document.mime_type,
        "page_count": document.page_count,
        "doc_type": document.doc_type,
        "doc_type_confidence": plain(document.doc_type_confidence),
        "status": document.status,
        "source": document.source,
        "error": document.error,
        "created_at": document.created_at,
    }


@router.post("")
async def upload(files: Annotated[list[UploadFile], File()]) -> list[dict[str, Any]]:
    """Each file is judged on its own, so one bad file does not block the others."""
    limit = get_settings().max_upload_mb * 1024 * 1024
    results = []
    for file in files:
        # One byte over the limit is enough to know; never read a huge file whole.
        data = await file.read(limit + 1)
        results.append(await run_in_threadpool(_ingest_upload, file.filename or "document", data))
    return results


def _ingest_upload(filename: str, data: bytes) -> dict[str, Any]:
    try:
        with session_scope() as session:
            result = ingest(session, filename, data, "upload")
            return {
                "filename": filename,
                "document_id": result.document.id,
                "created": result.created,
                "error": None,
            }
    except UnsupportedFile as exc:
        return {"filename": filename, "document_id": None, "created": False, "error": str(exc)}


@router.get("")
def list_documents(
    session: DbSession,
    status: DocStatus | None = None,
    type: DocType | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    conditions = []
    if status:
        conditions.append(Document.status == status)
    if type:
        conditions.append(Document.doc_type == type)
    total = session.scalar(select(func.count()).select_from(Document).where(*conditions))

    runs = (
        select(
            ExtractionRun.document_id,
            func.sum(ExtractionRun.duration_ms).label("duration_ms"),
            func.sum(ExtractionRun.cost_usd).label("cost_usd"),
        )
        .group_by(ExtractionRun.document_id)
        .subquery()
    )
    reviews = (
        select(ReviewItem.document_id, func.count().label("open"))
        .where(ReviewItem.status == "open")
        .group_by(ReviewItem.document_id)
        .subquery()
    )
    rows = session.execute(
        select(Document, runs.c.duration_ms, runs.c.cost_usd, reviews.c.open)
        .outerjoin(runs, runs.c.document_id == Document.id)
        .outerjoin(reviews, reviews.c.document_id == Document.id)
        .where(*conditions)
        .order_by(Document.id.desc())
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [
            _summary(document)
            | {
                "duration_ms": plain(duration),
                "cost_usd": plain(cost),
                "open_reviews": open_reviews or 0,
            }
            for document, duration, cost, open_reviews in rows
        ],
    }


@router.get("/{document_id}")
def document_detail(session: DbSession, document_id: int) -> dict[str, Any]:
    document = get_document(session, document_id)
    pages = session.execute(
        select(Page.page_number, Page.width, Page.height, Page.ocr_used)
        .where(Page.document_id == document_id)
        .order_by(Page.page_number)
    ).mappings()
    runs = session.scalars(
        select(ExtractionRun)
        .where(ExtractionRun.document_id == document_id)
        .order_by(ExtractionRun.id)
    )
    reviews = session.scalars(
        select(ReviewItem).where(ReviewItem.document_id == document_id).order_by(ReviewItem.id)
    )
    job = session.scalars(
        select(Job).where(Job.document_id == document_id).order_by(Job.id.desc()).limit(1)
    ).one_or_none()
    records = []
    for model, label in _RECORD_LABELS:
        for row_id, name in session.execute(
            select(model.id, label).where(model.document_id == document_id)
        ):
            records.append({"table": model.__tablename__, "row_id": row_id, "label": str(name)})
    return _summary(document) | {
        "pages": [dict(p) for p in pages],
        "runs": [
            {
                "id": r.id,
                "stage": r.stage,
                "status": r.status,
                "model": r.model,
                "started_at": r.started_at,
                "duration_ms": r.duration_ms,
                "cost_usd": plain(r.cost_usd),
                "notes": ((r.raw_output or {}).get("structured_output") or {}).get("notes"),
            }
            for r in runs
        ],
        "records": records,
        "review_items": [review_json(item) for item in reviews],
        "job": {
            "status": job.status,
            "attempts": job.attempts,
            "max_attempts": job.max_attempts,
            "run_after": job.run_after,
            "last_error": job.last_error,
        }
        if job
        else None,
    }


@router.get("/{document_id}/file")
def document_file(session: DbSession, document_id: int) -> FileResponse:
    document = get_document(session, document_id)
    path = get_settings().storage_dir / document.storage_path
    if not path.is_file():
        raise HTTPException(404, "The original file is missing from storage")
    return FileResponse(
        path,
        media_type=document.mime_type,
        filename=document.original_filename,
        content_disposition_type="inline",
        # Uploaded files are untrusted. Keep the browser from treating one as a web page.
        headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"},
    )


@router.get("/{document_id}/pages/{page_number}/image")
def page_image(session: DbSession, document_id: int, page_number: int) -> FileResponse:
    image_path = session.scalar(
        select(Page.image_path).where(
            Page.document_id == document_id, Page.page_number == page_number
        )
    )
    path = get_settings().storage_dir / image_path if image_path else None
    if path is None or not path.is_file():
        raise HTTPException(404, "This page has no image")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@router.post("/{document_id}/reprocess", status_code=202)
def reprocess(session: DbSession, document_id: int) -> dict[str, Any]:
    document = get_document(session, document_id)
    if is_processing(session, document_id):
        raise HTTPException(409, "This document is already being processed")
    return {"job_id": enqueue_document(session, document).id}


@router.delete("/{document_id}", status_code=204)
def delete(document_id: int) -> None:
    with session_scope() as session:
        document = get_document(session, document_id)
        if is_processing(session, document_id, running_only=True):
            raise HTTPException(409, "This document is being processed. Try again in a moment")
        delete_document(session, document)
    # Only once the rows are really gone.
    remove_files(document)
