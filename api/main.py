"""FastAPI application."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from api.routes import ask, data, documents, events, health, issues, reports, review
from api.scheduler import scheduler
from core.config import get_settings
from core.issues import log_issue
from core.logging import configure_logging

LOCAL_HOSTS = ["127.0.0.1", "localhost"]


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    configure_logging("api")
    get_settings().ensure_dirs()
    events.broker.start(asyncio.get_running_loop())
    await run_in_threadpool(scheduler.start)
    yield
    scheduler.stop()
    events.broker.stop()


app = FastAPI(title="PaperTrail", lifespan=lifespan)


@app.middleware("http")
async def only_from_this_app(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """There is no login, so any website open in the same browser could otherwise send
    requests here. Browsers name the sending site in Origin; only our own may write."""
    origin = request.headers.get("origin")
    if (
        request.method not in ("GET", "HEAD", "OPTIONS")
        and origin
        and urlsplit(origin).hostname not in LOCAL_HOSTS
    ):
        return JSONResponse({"detail": "Requests from other sites are not allowed"}, 403)
    return await call_next(request)


# Refuses other Host names, which stops DNS rebinding.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    await run_in_threadpool(
        log_issue,
        "error",
        "api",
        "API_ERROR",
        f"{request.method} {request.url.path}: {type(exc).__name__}: {exc}",
        exc=exc,
    )
    return JSONResponse({"detail": "Something went wrong. See the issue log for details"}, 500)


for module in (health, documents, data, review, ask, reports, issues, events):
    app.include_router(module.router, prefix="/api")
