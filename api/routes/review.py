"""Work through the review queue."""

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from api.deps import DbSession, review_json
from core import review
from core.models import BUSINESS_MODELS, Document, FieldProvenance, Page, ReviewItem
from core.sqlsafe import plain
from core.types import ReviewStatus

router = APIRouter(prefix="/review", tags=["review"])


class Correction(BaseModel):
    value: Annotated[str, Field(min_length=1, max_length=4000)]
    column: str | None = None


@router.get("")
def list_items(
    session: DbSession,
    status: ReviewStatus = "open",
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> dict[str, Any]:
    rows = session.execute(
        select(ReviewItem, Document)
        .join(Document, Document.id == ReviewItem.document_id)
        .where(ReviewItem.status == status)
        .order_by(ReviewItem.document_id, ReviewItem.id)
        .limit(limit)
    )
    return {
        "total": session.scalar(
            select(func.count()).select_from(ReviewItem).where(ReviewItem.status == status)
        ),
        "items": [
            review_json(item)
            | {
                "filename": document.original_filename,
                "mime_type": document.mime_type,
                **_context(session, item),
            }
            for item, document in rows
        ],
    }


def _context(session: Session, item: ReviewItem) -> dict[str, Any]:
    """The stored values now, whether the value may be cleared, and where it is on the page."""
    current, nullable, fields = None, False, []
    if item.table_name and item.row_id and item.column_name:
        model = BUSINESS_MODELS[item.table_name]
        row = session.get(model, item.row_id)
        current = plain(getattr(row, item.column_name, None))
        fields = [
            {"column": column, "value": plain(getattr(row, column, None))}
            for column in review.correctable_columns(item)
        ]
        nullable = bool(model.__table__.columns[item.column_name].nullable)  # type: ignore[attr-defined]

    source = session.execute(
        select(FieldProvenance, Page.width, Page.height)
        .outerjoin(
            Page,
            (Page.document_id == FieldProvenance.document_id)
            & (Page.page_number == FieldProvenance.page_number),
        )
        .where(
            FieldProvenance.document_id == item.document_id,
            FieldProvenance.table_name == item.table_name,
            FieldProvenance.row_id == item.row_id,
            FieldProvenance.column_name == item.column_name,
        )
        .order_by(FieldProvenance.id.desc())
        .limit(1)
    ).one_or_none()
    location = None
    if source:
        provenance, width, height = source
        location = {
            "page_number": provenance.page_number,
            "bbox": provenance.bbox,
            "source_quote": provenance.source_quote,
            "page_width": width,
            "page_height": height,
        }
    else:
        page = session.execute(
            select(Page.width, Page.height).where(
                Page.document_id == item.document_id, Page.page_number == 1
            )
        ).one_or_none()
        if page:
            location = {
                "page_number": 1,
                "bbox": None,
                "source_quote": None,
                "page_width": page.width,
                "page_height": page.height,
            }
    return {
        "current_value": current,
        "clearable": nullable,
        "fields": fields,
        "location": location,
    }


def _open_item(session: Session, item_id: int) -> ReviewItem:
    # Locked, so that two clicks cannot both resolve it.
    item = session.get(ReviewItem, item_id, with_for_update=True)
    if item is None:
        raise HTTPException(404, "This review item does not exist any more")
    if item.status != "open":
        raise HTTPException(409, f"This item was already {item.status}")
    return item


@router.post("/{item_id}/approve")
def approve(session: DbSession, item_id: int) -> dict[str, Any]:
    item = _open_item(session, item_id)
    review.approve(session, item)
    return review_json(item)


@router.post("/{item_id}/correct")
def correct(session: DbSession, item_id: int, body: Correction) -> dict[str, Any]:
    item = _open_item(session, item_id)
    try:
        review.correct(session, item, body.value, body.column)
    except review.ReviewError as exc:
        raise HTTPException(422, str(exc)) from exc
    return review_json(item)


@router.post("/{item_id}/reject")
def reject(session: DbSession, item_id: int) -> dict[str, Any]:
    item = _open_item(session, item_id)
    try:
        review.reject(session, item)
    except review.ReviewError as exc:
        raise HTTPException(422, str(exc)) from exc
    return review_json(item)
