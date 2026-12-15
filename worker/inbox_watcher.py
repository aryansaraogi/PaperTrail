"""Watch the inbox folder and ingest files dropped into it."""

import shutil
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from core.db import session_scope
from core.documents import UnsupportedFile, ingest
from core.issues import log_issue
from core.logging import get_logger

log = get_logger()

# A file counts as completely written once its size has held still for this long.
SETTLE_S = 1.0
RESCAN_S = 30.0


class InboxWatcher:
    """Ingested files move to `processed/`, unusable ones to `rejected/`."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._pending: dict[Path, tuple[int, float]] = {}
        self._wake = threading.Event()

    def run(self, stop: threading.Event) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        observer = Observer()
        observer.schedule(_Waker(self._wake), str(self.folder), recursive=False)
        observer.start()
        try:
            last_scan = 0.0
            while not stop.is_set():
                # Events only say "look again". The scan decides, so nothing is missed when
                # an event gets lost or files were dropped while the worker was down.
                if self._wake.is_set() or self._pending or time.monotonic() - last_scan > RESCAN_S:
                    self._wake.clear()
                    last_scan = time.monotonic()
                    self.scan()
                stop.wait(0.5)
        finally:
            observer.stop()
            observer.join(timeout=5)

    def scan(self) -> None:
        """Ingest every file whose size has settled since an earlier scan."""
        now = time.monotonic()
        seen: dict[Path, tuple[int, float]] = {}
        for path in sorted(self.folder.iterdir()):
            if not path.is_file() or path.name.startswith((".", "~$")):
                continue
            size = path.stat().st_size
            previous = self._pending.get(path)
            if previous is None or previous[0] != size:
                seen[path] = (size, now)
            elif now - previous[1] < SETTLE_S or not self._ingest(path):
                seen[path] = previous
        self._pending = seen

    def _ingest(self, path: Path) -> bool:
        """False if the file is still in use and should be tried again."""
        try:
            data = path.read_bytes()
        except OSError:
            return False
        try:
            with session_scope() as session:
                result = ingest(session, path.name, data, "inbox")
                document_id, created = result.document.id, result.created
        except UnsupportedFile as exc:
            _move(path, self.folder / "rejected")
            log_issue("warning", "worker", "UNSUPPORTED_FILE", f"{path.name}: {exc}")
            return True
        _move(path, self.folder / "processed")
        log.info("inbox_ingested", file=path.name, document_id=document_id, created=created)
        return True


class _Waker(FileSystemEventHandler):
    def __init__(self, wake: threading.Event) -> None:
        self._wake = wake

    def on_any_event(self, event: FileSystemEvent) -> None:
        self._wake.set()


def _move(path: Path, folder: Path) -> None:
    folder.mkdir(exist_ok=True)
    target = folder / path.name
    for n in range(1, 10_000):
        if not target.exists():
            break
        target = folder / f"{path.stem} ({n}){path.suffix}"
    shutil.move(path, target)
