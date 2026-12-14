"""Fixtures. Tests run against `papertrail_test`, with storage in a temp directory."""

import os
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="papertrail-test-")
_HOST = "127.0.0.1:5432/papertrail_test"
# Set before anything imports core.config, so no test can reach the real database.
os.environ |= {
    "DATABASE_URL": f"postgresql+psycopg://papertrail_app:papertrail@{_HOST}",
    "DATABASE_URL_READONLY": f"postgresql+psycopg://papertrail_reader:reader@{_HOST}",
    "STORAGE_DIR": str(Path(_TMP) / "storage"),
    "INBOX_DIR": str(Path(_TMP) / "inbox"),
    "REVIEW_CONFIDENCE_THRESHOLD": "0.85",
    "ALWAYS_LLM_VALIDATE": "false",
    "DEFAULT_CURRENCY": "INR",
}

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from core import db  # noqa: E402
from core.config import REPO_ROOT, get_settings  # noqa: E402
from core.documents import ingest  # noqa: E402
from core.models import Base, Document  # noqa: E402
from tests import samples  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _schema() -> None:
    assert "papertrail_test" in get_settings().database_url
    get_settings().ensure_dirs()
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", get_settings().database_url)
    command.upgrade(config, "head")
    _truncate()


def _truncate() -> None:
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with db.get_engine().begin() as connection:
        connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    """One transaction per test, rolled back at the end. Every session_scope() in the
    process joins it, so code under test can commit freely."""
    with db.get_engine().connect() as connection:
        outer = connection.begin()
        factory = sessionmaker(
            connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        monkeypatch.setattr(db, "_session_factory", lambda: factory)
        with factory() as test_session:
            yield test_session
        outer.rollback()


@pytest.fixture
def committed_db() -> Iterator[None]:
    """Real commits, for tests that need a second connection (reader role, threads)."""
    _truncate()
    yield
    _truncate()


MakeDocument = Callable[..., Document]


@pytest.fixture
def make_document(session: Session) -> MakeDocument:
    def make(data: bytes | None = None, filename: str = "invoice.pdf") -> Document:
        document = ingest(session, filename, data or samples.invoice_pdf(), "upload").document
        session.commit()
        return document

    return make
