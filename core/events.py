"""Live updates over Postgres NOTIFY. The API listens and fans out to browsers."""

import json
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.models import Document

CHANNEL = "papertrail_events"
EventType = Literal["document.status", "job.update", "issue.created", "report.ready"]


def publish(session: Session, event: EventType, payload: dict[str, Any]) -> None:
    """Delivered when the surrounding transaction commits, so listeners never see
    an event for data they cannot read yet."""
    message = json.dumps({"type": event, "data": payload}, default=str)
    session.execute(select(func.pg_notify(CHANNEL, message)))


def set_document_status(
    session: Session, document: Document, status: str, error: str | None = None
) -> None:
    document.status = status
    document.error = error
    session.flush()
    publish_status(session, document, status)


def publish_status(session: Session, document: Document, status: str) -> None:
    publish(
        session,
        "document.status",
        {
            "document_id": document.id,
            "status": status,
            "doc_type": document.doc_type,
            # NOTIFY payloads are limited to 8000 bytes.
            "filename": document.original_filename[:200],
        },
    )
