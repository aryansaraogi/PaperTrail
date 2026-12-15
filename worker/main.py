"""Worker process: claims jobs, runs the pipeline, watches the inbox.

Runs on the host, not in Docker, because `claude -p` uses the host's Claude Code login.
"""

import os
import signal
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial

from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from core.config import get_settings
from core.db import session_scope
from core.events import set_document_status
from core.issues import log_issue
from core.logging import configure_logging, get_logger
from core.models import Document, Job, ReviewItem
from core.state import CLAUDE_STATUS, WORKER_HEARTBEAT, get_state, set_state
from mcp_servers.reports_server import run_report_job
from worker import queue
from worker.inbox_watcher import InboxWatcher
from worker.pipeline import DocumentUnreadable, Pipeline, StageFailed
from worker.runtime import ClaudeCodeRuntime

HEARTBEAT_S = 5
LOGIN_RECHECK_S = 30
POLL_S = 0.5
log = get_logger()


def set_claude_status(status: str, message: str, **extra: str) -> None:
    with session_scope() as session:
        set_state(session, CLAUDE_STATUS, {"status": status, "message": message, **extra})


def claude_gate() -> str:
    """Whether agent jobs may run now: "open", "closed", or "recheck" the login."""
    with session_scope() as session:
        state = get_state(session, CLAUDE_STATUS)
    if state is None:
        return "open"
    value, _ = state
    if value["status"] == "not_logged_in":
        return "recheck"
    if value["status"] == "rate_limited":
        return (
            "open" if datetime.now(UTC) >= datetime.fromisoformat(value["retry_at"]) else "closed"
        )
    return "open"


class Worker:
    def __init__(self, runtime: ClaudeCodeRuntime) -> None:
        self.runtime = runtime
        self.pipeline = Pipeline(runtime)
        self.stop = threading.Event()
        self._active: dict[int, Future[None]] = {}
        self._handlers: dict[str, Callable[[Job], None]] = {
            "process_document": self._document,
            "generate_report": self._report,
        }

    # --- background loops ---------------------------------------------------------------

    def heartbeat(self) -> None:
        while not self.stop.is_set():
            try:
                with session_scope() as session:
                    set_state(session, WORKER_HEARTBEAT, {"pid": os.getpid()})
                    queue.refresh_locks(session, list(self._active))
            except SQLAlchemyError as exc:
                # The issue log lives in the same database, so stderr is all that is left.
                log.error("heartbeat_failed", error=str(exc))
            self.stop.wait(HEARTBEAT_S)

    def check_claude(self) -> bool:
        """Full health check: installed, logged in, and answering."""
        version = self.runtime.version()
        if version is None:
            set_claude_status("not_installed", "Claude Code is not installed")
            log_issue(
                "error",
                "runtime",
                "CLAUDE_NOT_INSTALLED",
                "Claude Code was not found. Install it, or set CLAUDE_BIN in .env",
            )
            return False
        result = self.runtime.ping() if self.runtime.logged_in() else None
        if result is None or result.error_code == "CLAUDE_AUTH":
            self._pause_for_login("Claude Code is installed but not logged in")
            return False
        if result.error_code == "RATE_LIMITED":
            # Jobs find out for themselves and set the waiting time.
            set_claude_status("ready", "Claude Code ready, near its limit", version=version)
            return True
        if result.error_code is not None:
            set_claude_status("error", "Claude Code is not answering", version=version)
            log_issue(
                "error",
                "runtime",
                result.error_code,
                f"Health check: {result.error_message}",
                details={"exit_code": result.exit_code, "stderr": result.stderr_tail},
            )
            return False
        set_claude_status("ready", "Claude Code ready", version=version)
        return True

    def _pause_for_login(self, message: str) -> None:
        set_claude_status("not_logged_in", "Not logged in")
        log_issue(
            "error",
            "runtime",
            "CLAUDE_AUTH",
            f"{message}. Run `claude` once in a terminal and sign in. "
            "The queue continues by itself afterwards.",
        )

    # --- main loop ----------------------------------------------------------------------

    def run(self) -> None:
        settings = get_settings()
        settings.ensure_dirs()
        self.runtime.prepare()
        threading.Thread(target=self.heartbeat, daemon=True).start()
        threading.Thread(
            target=InboxWatcher(settings.inbox_dir).run, args=(self.stop,), daemon=True
        ).start()
        self.check_claude()
        log.info("worker_started", concurrency=settings.worker_concurrency)

        last_recheck = last_reap = 0.0
        with ThreadPoolExecutor(settings.worker_concurrency, "job") as pool:
            while not self.stop.is_set():
                try:
                    if time.monotonic() - last_reap > HEARTBEAT_S * 3:
                        last_reap = time.monotonic()
                        self._reap()
                    gate = claude_gate()
                    if gate == "recheck" and time.monotonic() - last_recheck > LOGIN_RECHECK_S:
                        last_recheck = time.monotonic()
                        if self.runtime.logged_in():
                            set_claude_status("ready", "Claude Code ready")
                            gate = "open"
                    claimed = self._claim(pool, gate == "open")
                except OperationalError as exc:
                    log.error("database_unavailable", error=str(exc))
                    self.stop.wait(5)
                    continue
                if not claimed:
                    self.stop.wait(POLL_S)
            log.info("worker_stopping", active_jobs=list(self._active))

    def _claim(self, pool: ThreadPoolExecutor, agents_allowed: bool) -> bool:
        if len(self._active) >= get_settings().worker_concurrency:
            return False
        kinds = [k for k in self._handlers if agents_allowed or k != "process_document"]
        with session_scope() as session:
            job = queue.claim(session, kinds) if kinds else None
        if job is None:
            return False
        future = pool.submit(self.handle, job)
        self._active[job.id] = future
        future.add_done_callback(partial(self._forget, job.id))
        return True

    def _forget(self, job_id: int, _: Future[None]) -> None:
        self._active.pop(job_id, None)

    def _reap(self) -> None:
        with session_scope() as session:
            jobs = queue.requeue_stale(session)
            for job in jobs:
                if job.status == "failed":
                    _set_status(session, job, "failed", job.last_error)
        for job in jobs:
            log_issue(
                "warning",
                "worker",
                "JOB_INTERRUPTED",
                job.last_error or "Interrupted",
                document_id=job.document_id,
                job_id=job.id,
            )

    # --- jobs ---------------------------------------------------------------------------

    def handle(self, job: Job) -> None:
        """Run one claimed job and settle it. Never raises: nobody would see it."""
        try:
            self._handlers[job.kind](job)
        except Exception as exc:  # noqa: BLE001 (last line of defence for a worker thread)
            log_issue(
                "error",
                "worker",
                "JOB_CRASHED",
                f"{type(exc).__name__}: {exc}",
                document_id=job.document_id,
                job_id=job.id,
                exc=exc,
            )
            try:
                self._retry(job, f"Unexpected error: {exc}")
            except SQLAlchemyError as db_error:
                # The lock goes stale and the job is picked up again later.
                log.error("job_settle_failed", job_id=job.id, error=str(db_error))

    def _document(self, job: Job) -> None:
        assert job.document_id is not None
        try:
            self.pipeline.process(job.document_id, job.id, job.payload.get("doc_type"))
        except DocumentUnreadable as exc:
            # Already in the issue log, from the parser.
            with session_scope() as session:
                queue.fail(session, session.get_one(Job, job.id), str(exc))
                _set_status(session, job, "failed", str(exc))
        except StageFailed as exc:
            self._stage_failed(job, exc)
        else:
            with session_scope() as session:
                queue.finish(session, session.get_one(Job, job.id))
                state = get_state(session, CLAUDE_STATUS)
                recovered = state is not None and state[0]["status"] != "ready"
            if recovered:
                set_claude_status("ready", "Claude Code ready")

    def _report(self, job: Job) -> None:
        run_report_job(job.payload["report_id"], job.id)
        with session_scope() as session:
            queue.finish(session, session.get_one(Job, job.id))

    def _stage_failed(self, job: Job, exc: StageFailed) -> None:
        """Decide what each kind of agent failure means for the job. The issue itself was
        logged by the pipeline."""
        message = str(exc)
        if exc.code == "RATE_LIMITED":
            with session_scope() as session:
                retry_at = queue.back_off(session, session.get_one(Job, job.id), message)
                _set_status(session, job, "queued", None)
            set_claude_status(
                "rate_limited",
                f"Rate limited – retrying at {retry_at.astimezone():%H:%M}",
                retry_at=retry_at.isoformat(),
            )
        elif exc.code == "CLAUDE_AUTH":
            with session_scope() as session:
                queue.release(session, session.get_one(Job, job.id), message)
                _set_status(session, job, "queued", None)
            set_claude_status("not_logged_in", "Not logged in")
        elif exc.code == "CLAUDE_NOT_INSTALLED":
            with session_scope() as session:
                queue.fail(session, session.get_one(Job, job.id), message)
                _set_status(session, job, "failed", message)
            set_claude_status("not_installed", "Claude Code is not installed")
        elif exc.code == "NO_STRUCTURED_OUTPUT":
            with session_scope() as session:
                queue.finish(session, session.get_one(Job, job.id))
                session.add(
                    ReviewItem(
                        document_id=job.document_id,
                        reason="validation_failed",
                        details={
                            "code": exc.code,
                            "message": f"The {exc.stage} step gave no result",
                        },
                    )
                )
                _set_status(session, job, "needs_review", message)
        else:
            self._retry(job, message)

    def _retry(self, job: Job, error: str) -> None:
        with session_scope() as session:
            will_retry = queue.retry(session, session.get_one(Job, job.id), error)
            _set_status(
                session, job, "queued" if will_retry else "failed", None if will_retry else error
            )


def _set_status(session: Session, job: Job, status: str, error: str | None) -> None:
    document = session.get(Document, job.document_id) if job.document_id else None
    if document is not None:
        set_document_status(session, document, status, error)


def main() -> None:
    configure_logging("worker")
    worker = Worker(ClaudeCodeRuntime())
    signal.signal(signal.SIGINT, lambda *_: worker.stop.set())
    signal.signal(signal.SIGTERM, lambda *_: worker.stop.set())
    worker.run()


if __name__ == "__main__":
    main()
