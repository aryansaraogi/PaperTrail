"""Read and write `system_state` entries."""

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.models import SystemState

WORKER_HEARTBEAT = "worker_heartbeat"
CLAUDE_STATUS = "claude_status"


def set_state(session: Session, key: str, value: dict[str, Any]) -> None:
    stmt = insert(SystemState).values(key=key, value=value)
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=[SystemState.key],
            set_={"value": stmt.excluded.value, "updated_at": func.now()},
        )
    )


def get_state(session: Session, key: str) -> tuple[dict[str, Any], datetime] | None:
    row = session.execute(
        select(SystemState.value, SystemState.updated_at).where(SystemState.key == key)
    ).one_or_none()
    return (row[0], row[1]) if row else None
