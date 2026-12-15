"""The issue log: list, resolve, export, and reports from the browser."""

import csv
import io
import json
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from api.deps import DbSession
from core.issues import log_issue
from core.models import Issue
from core.types import Component, Severity

router = APIRouter(prefix="/issues", tags=["issues"])


class Resolution(BaseModel):
    resolved: bool


class BrowserError(BaseModel):
    message: Annotated[str, Field(min_length=1, max_length=2000)]
    stack: Annotated[str | None, Field(max_length=8000)] = None
    url: Annotated[str | None, Field(max_length=2000)] = None


def _json(issue: Issue) -> dict[str, Any]:
    return {
        "id": issue.id,
        "created_at": issue.created_at,
        "severity": issue.severity,
        "component": issue.component,
        "code": issue.code,
        "message": issue.message,
        "document_id": issue.document_id,
        "job_id": issue.job_id,
        "details": issue.details,
        "resolved": issue.resolved,
    }


def _conditions(
    severity: Severity | None, component: Component | None, resolved: bool | None
) -> list[Any]:
    conditions: list[Any] = []
    if severity is not None:
        conditions.append(Issue.severity == severity)
    if component is not None:
        conditions.append(Issue.component == component)
    if resolved is not None:
        conditions.append(Issue.resolved.is_(resolved))
    return conditions


@router.get("")
def list_issues(
    session: DbSession,
    severity: Severity | None = None,
    component: Component | None = None,
    resolved: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, Any]:
    where = _conditions(severity, component, resolved)
    issues = session.scalars(select(Issue).where(*where).order_by(Issue.id.desc()).limit(limit))
    return {
        "items": [_json(issue) for issue in issues],
        "total": session.scalar(select(func.count()).select_from(Issue).where(*where)),
        "unresolved": session.scalar(
            # Info entries are notes, not something to act on, so the badge leaves them out.
            select(func.count())
            .select_from(Issue)
            .where(Issue.resolved.is_(False), Issue.severity != "info")
        ),
    }


@router.get("/export")
def export_issues(
    session: DbSession,
    severity: Severity | None = None,
    component: Component | None = None,
    resolved: bool | None = None,
) -> Response:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    columns = [
        "id",
        "created_at",
        "severity",
        "component",
        "code",
        "message",
        "document_id",
        "job_id",
        "resolved",
        "details",
    ]
    writer.writerow(columns)
    where = _conditions(severity, component, resolved)
    for issue in session.scalars(select(Issue).where(*where).order_by(Issue.id.desc())):
        row = _json(issue) | {"details": json.dumps(issue.details, ensure_ascii=False)}
        writer.writerow([_cell(row[column]) for column in columns])
    return Response(
        # The byte order mark makes Excel read the file as UTF-8.
        "﻿" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="papertrail-issues.csv"'},
    )


def _cell(value: Any) -> Any:
    """Messages can contain document text, and spreadsheets run cells that look like
    formulas. A leading apostrophe keeps them as text."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


@router.post("", status_code=201)
def report_browser_error(body: BrowserError) -> dict[str, Any]:
    details = {"stack": body.stack, "url": body.url}
    return {"id": log_issue("error", "web", "FRONTEND_ERROR", body.message, details=details)}


@router.patch("/{issue_id}")
def resolve_issue(session: DbSession, issue_id: int, body: Resolution) -> dict[str, Any]:
    issue = session.get(Issue, issue_id)
    if issue is None:
        raise HTTPException(404, "This issue does not exist")
    issue.resolved = body.resolved
    return _json(issue)
