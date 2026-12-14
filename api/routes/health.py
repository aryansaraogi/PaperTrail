"""GET /api/health: database, worker heartbeat, Claude status."""

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from core.db import session_scope
from core.logging import get_logger
from core.state import CLAUDE_STATUS, WORKER_HEARTBEAT, get_state

router = APIRouter(tags=["health"])
log = get_logger()

HEARTBEAT_STALE_S = 20


@router.get("/health")
def health() -> dict[str, Any]:
    try:
        with session_scope() as session:
            session.execute(text("SELECT 1"))
            heartbeat = get_state(session, WORKER_HEARTBEAT)
            claude = get_state(session, CLAUDE_STATUS)
    except SQLAlchemyError as exc:
        log.error("health_db_failed", error=str(exc))
        return {
            "ok": False,
            "db": {"ok": False, "error": "Database is not reachable"},
            "worker": {"ok": False, "last_seen": None},
            "claude": {"status": "unknown", "message": "Unknown while the database is down"},
        }

    last_seen = heartbeat[1] if heartbeat else None
    worker_ok = (
        last_seen is not None
        and (datetime.now(UTC) - last_seen).total_seconds() < HEARTBEAT_STALE_S
    )
    return {
        "ok": True,
        "db": {"ok": True},
        "worker": {"ok": worker_ok, "last_seen": last_seen},
        "claude": claude[0] if claude else {"status": "unknown", "message": "Not checked yet"},
    }
