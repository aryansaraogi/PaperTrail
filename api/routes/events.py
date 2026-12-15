"""Live updates: Postgres NOTIFY in, Server-Sent Events out."""

import asyncio
import contextlib
import threading
from collections.abc import AsyncIterator

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from core.config import get_settings
from core.events import CHANNEL
from core.logging import get_logger

router = APIRouter(tags=["events"])
log = get_logger()

KEEPALIVE_S = 15
QUEUE_SIZE = 500


class Broker:
    """One LISTEN connection, on its own thread, feeding any number of browsers."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[asyncio.Queue[str | None]] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._stop.clear()
        self._thread = threading.Thread(target=self._listen, name="events", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        for queue in list(self._clients):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(None)
        if self._thread:
            self._thread.join(timeout=3)

    def _listen(self) -> None:
        url = get_settings().database_url.replace("postgresql+psycopg://", "postgresql://")
        while not self._stop.is_set():
            try:
                with psycopg.connect(url, autocommit=True, connect_timeout=5) as connection:
                    connection.execute(f"LISTEN {CHANNEL}".encode())
                    while not self._stop.is_set():
                        for notification in connection.notifies(timeout=1):
                            self._send(notification.payload)
            except psycopg.Error as exc:
                log.error("event_listener_lost", error=str(exc))
                self._stop.wait(3)

    def _send(self, message: str) -> None:
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._fan_out, message)

    def _fan_out(self, message: str) -> None:
        for queue in self._clients:
            # A browser that stopped reading misses events. It refetches when it reconnects.
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(message)

    async def stream(self, request: Request) -> AsyncIterator[str]:
        queue: asyncio.Queue[str | None] = asyncio.Queue(QUEUE_SIZE)
        self._clients.add(queue)
        try:
            yield "retry: 2000\n\n"
            while not self._stop.is_set():
                try:
                    message = await asyncio.wait_for(queue.get(), KEEPALIVE_S)
                except TimeoutError:
                    if await request.is_disconnected():
                        return
                    yield ": keepalive\n\n"
                    continue
                if message is None:
                    return
                yield f"data: {message}\n\n"
        finally:
            self._clients.discard(queue)


broker = Broker()


@router.get("/events")
async def events(request: Request) -> StreamingResponse:
    return StreamingResponse(
        broker.stream(request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
