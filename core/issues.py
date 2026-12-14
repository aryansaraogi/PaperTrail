"""The issue log: every failure ends up here, even when the app keeps working."""

import json
import traceback
from typing import Any

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from core.db import session_scope
from core.events import publish
from core.logging import get_logger
from core.models import Issue
from core.types import Component, Severity

log = get_logger()


def log_issue(
    severity: Severity,
    component: Component,
    code: str,
    message: str,
    *,
    document_id: int | None = None,
    job_id: int | None = None,
    details: dict[str, Any] | None = None,
    exc: BaseException | None = None,
) -> int | None:
    """Record an issue in its own transaction, so it survives a rollback in the caller.

    Never raises: failing to log must not hide the original failure.
    """
    payload = json.loads(json.dumps(details or {}, default=str).replace("\\u0000", ""))
    if exc is not None:
        payload["traceback"] = "".join(traceback.format_exception(exc))[-8000:]
    log.log(
        {"info": 20, "warning": 30, "error": 40}[severity],
        message,
        code=code,
        document_id=document_id,
        job_id=job_id,
    )
    values: dict[str, Any] = {
        "severity": severity,
        "component": component,
        "code": code,
        "message": message.replace("\x00", ""),
        "details": payload,
    }
    try:
        try:
            return _insert(values | {"document_id": document_id, "job_id": job_id})
        except IntegrityError:
            # The document or job is gone. Keep the issue and note what it was about.
            payload |= {"missing_document_id": document_id, "missing_job_id": job_id}
            return _insert(values)
    except SQLAlchemyError as db_error:
        log.error("issue_log_write_failed", error=str(db_error), issue=values)
        return None


def _insert(values: dict[str, Any]) -> int:
    with session_scope() as session:
        issue = Issue(**values)
        session.add(issue)
        session.flush()
        publish(
            session,
            "issue.created",
            {"issue_id": issue.id, "severity": issue.severity, "message": issue.message},
        )
        return issue.id
