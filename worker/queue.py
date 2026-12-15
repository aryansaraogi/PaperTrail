"""The job queue: a Postgres table claimed with FOR UPDATE SKIP LOCKED."""

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from core.events import publish
from core.models import Job

RATE_LIMIT_BACKOFF = (timedelta(minutes=2), timedelta(minutes=8), timedelta(minutes=30))
RETRY_DELAY = timedelta(seconds=10)
# The worker refreshes locks every few seconds; one this old belongs to a dead worker.
STALE_LOCK = timedelta(seconds=90)


def _changed(session: Session, job: Job) -> None:
    session.flush()
    publish(
        session,
        "job.update",
        {
            "job_id": job.id,
            "document_id": job.document_id,
            "status": job.status,
            "run_after": job.run_after,
        },
    )


def claim(session: Session, kinds: Sequence[str]) -> Job | None:
    """Take the oldest job that is due, or None. Safe with any number of workers."""
    job = session.scalars(
        select(Job)
        .where(
            Job.kind.in_(kinds),
            Job.status.in_(("pending", "retry_wait")),
            Job.run_after <= func.now(),
        )
        .order_by(Job.run_after, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).one_or_none()
    if job is None:
        return None
    job.status = "running"
    job.attempts += 1
    job.locked_at = datetime.now(UTC)
    _changed(session, job)
    return job


def finish(session: Session, job: Job) -> None:
    job.status, job.locked_at, job.last_error = "done", None, None
    _changed(session, job)


def fail(session: Session, job: Job, error: str) -> None:
    job.status, job.locked_at, job.last_error = "failed", None, error
    _changed(session, job)


def retry(session: Session, job: Job, error: str) -> bool:
    """Queue another attempt. False if none are left, in which case the job has failed."""
    if job.attempts >= job.max_attempts:
        fail(session, job, error)
        return False
    job.status, job.locked_at, job.last_error = "retry_wait", None, error
    job.run_after = datetime.now(UTC) + RETRY_DELAY * job.attempts
    _changed(session, job)
    return True


def back_off(session: Session, job: Job, error: str) -> datetime:
    """Wait out a rate limit: 2, 8, then 30 minutes. Does not use up an attempt."""
    delay = RATE_LIMIT_BACKOFF[min(job.rate_limit_hits, len(RATE_LIMIT_BACKOFF) - 1)]
    job.rate_limit_hits += 1
    job.attempts -= 1
    job.status, job.locked_at, job.last_error = "retry_wait", None, error
    job.run_after = datetime.now(UTC) + delay
    _changed(session, job)
    return job.run_after


def release(session: Session, job: Job, error: str) -> None:
    """Put a job back untouched, for when the worker itself cannot run anything."""
    job.attempts -= 1
    job.status, job.locked_at, job.last_error = "pending", None, error
    _changed(session, job)


def refresh_locks(session: Session, job_ids: Iterable[int]) -> None:
    ids = list(job_ids)
    if ids:
        session.execute(
            update(Job).where(Job.id.in_(ids), Job.status == "running").values(locked_at=func.now())
        )


def requeue_stale(session: Session) -> list[Job]:
    """Give jobs of a crashed worker another chance."""
    stale = session.scalars(
        select(Job)
        .where(
            Job.status == "running",
            or_(Job.locked_at.is_(None), Job.locked_at < func.now() - STALE_LOCK),
        )
        .with_for_update(skip_locked=True)
    ).all()
    for job in stale:
        retry(session, job, "The worker stopped while this job was running")
    return list(stale)
