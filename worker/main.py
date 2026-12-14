"""Worker process. Runs on the host because `claude -p` needs the host's login."""

import os
import signal
import threading

from sqlalchemy.exc import SQLAlchemyError

from core.config import get_settings
from core.db import session_scope
from core.logging import configure_logging, get_logger
from core.state import WORKER_HEARTBEAT, set_state

HEARTBEAT_INTERVAL_S = 5
log = get_logger()


def heartbeat_loop(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            with session_scope() as session:
                set_state(session, WORKER_HEARTBEAT, {"pid": os.getpid()})
        except SQLAlchemyError as exc:
            # The issue log lives in the same database, so stderr is all that is left.
            log.error("heartbeat_failed", error=str(exc))
        stop.wait(HEARTBEAT_INTERVAL_S)


def main() -> None:
    configure_logging("worker")
    get_settings().ensure_dirs()
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())

    threading.Thread(target=heartbeat_loop, args=(stop,), daemon=True).start()
    log.info("worker_started", concurrency=get_settings().worker_concurrency)
    while not stop.wait(0.5):
        pass
    log.info("worker_stopped")


if __name__ == "__main__":
    main()
