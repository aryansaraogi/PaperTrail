"""Shared pieces of the API routes."""

from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import Depends
from sqlalchemy.orm import Session

from core.db import session_scope
from core.models import ReviewItem


def _session() -> Iterator[Session]:
    with session_scope() as session:
        yield session


# scope="function": commit before the response is sent, so a client that reads right after
# a write always sees it.
DbSession = Annotated[Session, Depends(_session, scope="function")]


def review_json(item: ReviewItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "document_id": item.document_id,
        "table_name": item.table_name,
        "row_id": item.row_id,
        "column_name": item.column_name,
        "reason": item.reason,
        "details": item.details,
        "proposed_value": item.proposed_value,
        "status": item.status,
        "resolved_value": item.resolved_value,
        "resolved_at": item.resolved_at,
        "created_at": item.created_at,
    }
