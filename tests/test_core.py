import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from api.main import app
from core import db
from core.config import Settings
from core.documents import UnsupportedFile, ingest
from core.issues import log_issue
from core.models import Document, Issue, Job
from tests import samples


def test_same_file_twice_reuses_the_document(session):
    data = samples.invoice_pdf()
    first = ingest(session, "a.pdf", data, "upload")
    second = ingest(session, "b.pdf", data, "inbox")
    assert (first.created, second.created) == (True, False)
    assert first.document.id == second.document.id
    assert len(session.scalars(select(Document)).all()) == 1
    assert len(session.scalars(select(Job)).all()) == 1


def test_file_type_is_decided_by_content(session):
    with pytest.raises(UnsupportedFile):
        ingest(session, "renamed.pdf", b"MZ\x90\x00 not a pdf", "upload")


def test_issue_survives_rollback_of_the_caller(committed_db):
    with pytest.raises(RuntimeError), db.session_scope() as outer:
        outer.add(Job(kind="process_document"))
        log_issue("error", "worker", "BOOM", "Something broke", details={"n": 1})
        raise RuntimeError
    with db.session_scope() as fresh:
        assert fresh.scalars(select(Issue.code)).all() == ["BOOM"]
        assert fresh.scalars(select(Job)).all() == []


def test_issue_about_a_missing_document_is_kept(session):
    log_issue("warning", "api", "GONE", "Document vanished", document_id=12345)
    issue = session.scalars(select(Issue)).one()
    assert issue.document_id is None
    assert issue.details["missing_document_id"] == 12345


def test_reader_role_cannot_see_pages_or_write():
    with db.get_readonly_engine().connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM invoices")) == 0
    for statement in ("SELECT * FROM pages", "DELETE FROM invoices", "SELECT * FROM system_state"):
        with db.get_readonly_engine().connect() as connection, pytest.raises(DBAPIError):
            connection.execute(text(statement))


def test_relative_paths_resolve_against_the_repo():
    settings = Settings(storage_dir="./storage")
    assert settings.storage_dir.is_absolute()


def test_health_reports_a_missing_worker(committed_db):
    with TestClient(app, base_url="http://127.0.0.1") as client:
        body = client.get("/api/health").json()
    assert body["ok"] is True
    assert body["worker"] == {"ok": False, "last_seen": None}
