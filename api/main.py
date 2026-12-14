"""FastAPI application."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from api.routes import health
from core.config import get_settings
from core.logging import configure_logging


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    configure_logging("api")
    get_settings().ensure_dirs()
    yield


app = FastAPI(title="PaperTrail", lifespan=lifespan)
app.include_router(health.router, prefix="/api")
