"""API routes, on documents processed by FakeRuntime."""

import csv
import io
import json
import threading
import time
from decimal import Decimal

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from api.main import app
from core import db
from core.config import get_settings
from core.issues import log_issue
from core.models import (
    Document,
    FieldProvenance,
    Invoice,
    InvoiceLineItem,
    Issue,
    Job,
    ReviewItem,
    Vendor,
)
from core.validation import open_review_for, validate_document
from tests import samples
from tests.fake_runtime import FakeRuntime, classify_as, extract_invoice, field
from worker.pipeline import Pipeline


@pytest.fixture
def client(session) -> TestClient:
    # Without "with", so the LISTEN thread does not start. It needs real commits.
    return TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)


def process(session, make_document, data=None, **scripts) -> Document:
    document = make_document(data)
    Pipeline(FakeRuntime(**scripts)).process(document.id, None)
    session.query(Job).update({"status": "done"})
    session.commit()
    session.expire_all()
    return document


def review_item(session, **where) -> ReviewItem:
    return session.scalars(select(ReviewItem).filter_by(**where)).one()


# --- documents --------------------------------------------------------------------------


def test_upload_judges_each_file_on_its_own(client, session):
    pdf = samples.invoice_pdf()
    response = client.post(
        "/api/documents",
        files=[
            ("files", ("a.pdf", pdf, "application/pdf")),
            ("files", ("same.pdf", pdf, "application/pdf")),
            ("files", ("evil.pdf", b"<html>", "application/pdf")),
        ],
    )
    assert response.status_code == 200
    first, second, bad = response.json()
    assert first["created"] and not second["created"]
    assert first["document_id"] == second["document_id"]
    assert bad["document_id"] is None and "Only PDF" in bad["error"]
    assert session.scalar(select(func.count()).select_from(Job)) == 1


def test_upload_size_limit(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_upload_mb", 0)
    body = client.post("/api/documents", files=[("files", ("a.pdf", b"%PDF-1.4"))]).json()
    assert "larger than" in body[0]["error"]


def test_list_filter_and_detail(client, session, make_document):
    document = process(session, make_document)
    listing = client.get("/api/documents", params={"status": "stored"}).json()
    assert listing["total"] == 1
    assert listing["items"][0]["cost_usd"] == 0.02
    assert client.get("/api/documents", params={"status": "failed"}).json()["items"] == []
    assert client.get("/api/documents", params={"type": "nonsense"}).status_code == 422

    detail = client.get(f"/api/documents/{document.id}").json()
    assert [r["stage"] for r in detail["runs"]] == ["intake", "extract"]
    assert detail["records"][0]["label"] == "ST/2026/0042"
    assert client.get("/api/documents/999").status_code == 404


def test_files_are_served_safely(client, session, make_document):
    document = process(session, make_document)
    response = client.get(f"/api/documents/{document.id}/file")
    assert response.content.startswith(b"%PDF")
    assert response.headers["x-content-type-options"] == "nosniff"
    image = client.get(f"/api/documents/{document.id}/pages/1/image")
    assert image.headers["content-type"] == "image/jpeg"
    assert client.get(f"/api/documents/{document.id}/pages/2/image").status_code == 404


def test_reprocess_once_at_a_time(client, session, make_document):
    document = process(session, make_document)
    assert client.post(f"/api/documents/{document.id}/reprocess").status_code == 202
    assert client.post(f"/api/documents/{document.id}/reprocess").status_code == 409


def test_delete_removes_everything_but_shared_vendors(client, session, make_document):
    document = process(session, make_document)
    path = get_settings().storage_dir / document.storage_path
    assert path.exists()
    assert client.delete(f"/api/documents/{document.id}").status_code == 204
    for model in (Document, Invoice, InvoiceLineItem, FieldProvenance, Vendor):
        assert session.scalar(select(func.count()).select_from(model)) == 0, model
    assert not path.exists()


def test_delete_keeps_a_vendor_that_others_use(client, session, make_document):
    first = process(session, make_document)
    process(
        session,
        make_document,
        samples.invoice_pdf(pages=2),
        extract=extract_invoice(invoice_number=field("ST/2026/0099")),
    )
    assert client.delete(f"/api/documents/{first.id}").status_code == 204
    assert session.scalar(select(func.count()).select_from(Vendor)) == 1


# --- data -------------------------------------------------------------------------------


def test_tables_sort_filter_and_labels(client, session, make_document):
    process(
        session,
        make_document,
        extract=extract_invoice(due_date=field("2026-12-05", "05 Dec 2026", 0.5)),
    )
    counts = {t["name"]: t["row_count"] for t in client.get("/api/tables").json()}
    assert counts["invoices"] == 1 and counts["invoice_line_items"] == 2

    table = client.get("/api/tables/invoices").json()
    row = table["rows"][0]
    assert row["total_amount"] == 17700
    assert row["_doubtful"] == ["due_date"]
    assert table["labels"]["vendor_id"][str(row["vendor_id"])] == "Sharma Textiles Pvt Ltd"

    lines = client.get("/api/tables/invoice_line_items", params={"sort": "amount"}).json()
    assert [r["amount"] for r in lines["rows"]] == [2500, 12500]
    lines = client.get("/api/tables/invoice_line_items", params={"sort": "-amount"}).json()
    assert [r["amount"] for r in lines["rows"]] == [12500, 2500]

    def total(text: str, table: str = "invoices") -> int:
        return client.get(f"/api/tables/{table}", params={"filter": text}).json()["total"]

    assert total("sharma") == 1  # through vendor_id
    assert total("17700") == 1
    assert total("cotton", "invoice_line_items") == 1
    assert total("%") == 0  # wildcards are matched literally


@pytest.mark.parametrize("sort", ["total_amount) --", "password", "-updated_at"])
def test_sort_accepts_only_known_columns(client, sort):
    assert client.get("/api/tables/invoices", params={"sort": sort}).status_code == 422


@pytest.mark.parametrize("name", ["pages", "issue_log", "invoices; drop table invoices"])
def test_only_business_tables_are_served(client, name):
    assert client.get(f"/api/tables/{name}").status_code == 404


def test_record_has_location_of_each_value(client, session, make_document):
    document = process(session, make_document)
    invoice_id = session.scalars(select(Invoice.id)).one()
    body = client.get(f"/api/records/invoices/{invoice_id}").json()
    total = body["provenance"]["total_amount"]
    assert total["document_id"] == document.id
    assert total["bbox"]["x0"] == pytest.approx(470, abs=1)
    assert total["page_width"] == pytest.approx(595.28, abs=0.1)


# --- review -----------------------------------------------------------------------------


def test_correcting_updates_the_row_and_its_provenance(client, session, make_document):
    document = process(
        session,
        make_document,
        extract=extract_invoice(due_date=field("2026-12-06", "05 Dec 2026", 0.5)),
    )
    queue = client.get("/api/review").json()
    assert queue["total"] == 1
    item = queue["items"][0]
    assert item["current_value"] == "2026-12-06" and item["clearable"] is True
    assert item["location"]["bbox"]

    bad = client.post(f"/api/review/{item['id']}/correct", json={"value": "5 Dec"})
    assert bad.status_code == 422 and "YYYY-MM-DD" in bad.json()["detail"]

    good = client.post(f"/api/review/{item['id']}/correct", json={"value": "2026-12-05"})
    assert good.json()["status"] == "corrected"
    session.expire_all()
    assert str(session.scalars(select(Invoice.due_date)).one()) == "2026-12-05"
    provenance = session.scalars(
        select(FieldProvenance).where(FieldProvenance.column_name == "due_date")
    ).one()
    assert (provenance.source, float(provenance.confidence)) == ("human", 1.0)
    assert provenance.value_text == "2026-12-05" and provenance.bbox
    assert session.get(Document, document.id).status == "stored"
    again = client.post(f"/api/review/{item['id']}/approve")
    assert again.status_code == 409


def test_correction_closes_checks_that_now_pass(client, session, make_document):
    document = process(
        session, make_document, extract=extract_invoice(total_amount=field("18700.00", "17,700.00"))
    )
    reasons = session.scalars(select(ReviewItem.reason).order_by(ReviewItem.id)).all()
    assert reasons == ["unmatched_quote", "validation_failed"]
    item = review_item(session, reason="unmatched_quote")
    client.post(f"/api/review/{item.id}/correct", json={"value": "₹17,700.00"})
    session.expire_all()
    assert set(session.scalars(select(ReviewItem.status))) == {"corrected"}
    assert session.get(Document, document.id).status == "stored"


def test_failed_check_can_be_fixed_through_any_value_it_compares(client, session, make_document):
    """OCR read a 5 as a 6. The check points at the amount, but the quantity is wrong."""
    document = process(session, make_document)
    line = session.scalars(select(InvoiceLineItem).where(InvoiceLineItem.line_no == 2)).one()
    line.quantity = Decimal(6)
    failed = next(r for r in validate_document(session, document.id) if not r.passed)
    session.add(open_review_for(document.id, failed))
    document.status = "needs_review"
    session.commit()

    item = client.get("/api/review").json()["items"][0]
    assert item["fields"] == [
        {"column": "quantity", "value": 6},
        {"column": "unit_price", "value": 500},
        {"column": "amount", "value": 2500},
    ]
    url = f"/api/review/{item['id']}/correct"
    assert client.post(url, json={"value": "x", "column": "description"}).status_code == 422

    still_wrong = client.post(url, json={"value": "7", "column": "quantity"}).json()
    assert still_wrong["status"] == "open"
    assert still_wrong["details"]["message"].startswith("7 × 500.00 is 3500.00")

    assert (
        client.post(url, json={"value": "5", "column": "quantity"}).json()["status"] == "corrected"
    )
    session.expire_all()
    assert session.get(InvoiceLineItem, line.id).quantity == 5
    assert session.get(Document, document.id).status == "stored"


def test_approve_keeps_the_value(client, session, make_document):
    document = process(
        session, make_document, extract=extract_invoice(total_amount=field("18700.00", "17,700.00"))
    )
    first, second = session.scalars(select(ReviewItem.id).order_by(ReviewItem.id)).all()
    client.post(f"/api/review/{first}/approve")
    session.expire_all()
    assert session.get(Document, document.id).status == "needs_review"
    client.post(f"/api/review/{second}/approve")
    session.expire_all()
    assert session.get(Document, document.id).status == "stored"
    assert session.scalars(select(Invoice.total_amount)).one() == 18700


def test_reject_clears_optional_values_only(client, session, make_document):
    process(
        session,
        make_document,
        extract=extract_invoice(
            due_date=field("2026-12-05", "05 Dec 2026", 0.5),
            invoice_number=field("ST/2026/0042", confidence=0.5),
        ),
    )
    due = review_item(session, column_name="due_date")
    number = review_item(session, column_name="invoice_number")
    assert client.post(f"/api/review/{due.id}/reject").status_code == 200
    refused = client.post(f"/api/review/{number.id}/reject")
    assert refused.status_code == 422 and "required" in refused.json()["detail"]
    session.expire_all()
    invoice = session.scalars(select(Invoice)).one()
    assert invoice.due_date is None and invoice.invoice_number == "ST/2026/0042"


def test_rejecting_a_duplicate_discards_the_record(client, session, make_document):
    kept = process(session, make_document)
    copy = process(
        session,
        make_document,
        samples.invoice_pdf(pages=2),
        extract=extract_invoice(
            invoice_number=field("ST-2026-0042", "ST/2026/0042"),
            due_date=field("2026-12-05", "05 Dec 2026", 0.5),
        ),
    )
    item = review_item(session, reason="possible_duplicate")
    assert client.post(f"/api/review/{item.id}/reject").status_code == 200
    session.expire_all()
    assert session.scalars(select(Invoice.document_id)).all() == [kept.id]
    assert session.scalar(select(func.count()).select_from(InvoiceLineItem)) == 2
    assert set(
        session.scalars(
            select(FieldProvenance.table_name).where(FieldProvenance.document_id == copy.id)
        )
    ) <= {"vendors"}
    assert session.get(Document, copy.id).status == "stored"


def test_choosing_a_type_processes_the_document_again(client, session, make_document):
    document = process(session, make_document, intake=classify_as("unknown"))
    item = review_item(session, reason="unknown_doc_type")
    assert client.post(f"/api/review/{item.id}/correct", json={"value": "memo"}).status_code == 422
    assert (
        client.post(f"/api/review/{item.id}/correct", json={"value": "invoice"}).status_code == 200
    )
    session.expire_all()
    assert session.get(Document, document.id).status == "queued"
    job = session.scalars(select(Job).order_by(Job.id.desc())).first()
    assert job.payload == {"doc_type": "invoice"}


# --- issues and safety ------------------------------------------------------------------


def test_issue_log(client, session):
    log_issue("error", "worker", "BOOM", "=HYPERLINK(1)", details={"stderr": "x"})
    log_issue("info", "mcp-db", "NOTE", "Just a note")
    body = client.get("/api/issues").json()
    assert [i["code"] for i in body["items"]] == ["NOTE", "BOOM"]
    assert body["unresolved"] == 1
    assert client.get("/api/issues", params={"severity": "error"}).json()["total"] == 1

    boom = body["items"][1]["id"]
    assert client.patch(f"/api/issues/{boom}", json={"resolved": True}).json()["resolved"]
    assert client.get("/api/issues", params={"resolved": False}).json()["total"] == 1

    export = client.get("/api/issues/export", params={"component": "worker"})
    rows = list(csv.DictReader(io.StringIO(export.text.lstrip("﻿"))))
    assert len(rows) == 1
    assert rows[0]["message"] == "'=HYPERLINK(1)"


def test_browser_errors_are_logged(client, session):
    client.post(
        "/api/issues", json={"message": "x is undefined", "stack": "at App", "url": "/data"}
    )
    issue = session.scalars(select(Issue)).one()
    assert (issue.component, issue.code) == ("web", "FRONTEND_ERROR")


def test_crash_becomes_an_issue_without_leaking_details(client, session, monkeypatch):
    def broken(*args):
        raise RuntimeError("secret path")

    monkeypatch.setattr("api.routes.data.DESCRIPTIONS", None)
    response = client.get("/api/tables")
    assert response.status_code == 500
    assert "NoneType" not in response.text
    assert session.scalars(select(Issue.code)).one() == "API_ERROR"


def test_other_sites_cannot_write(client):
    evil = {"Origin": "https://evil.example"}
    assert client.post("/api/issues", json={"message": "x"}, headers=evil).status_code == 403
    own = {"Origin": "http://127.0.0.1:5173"}
    assert client.post("/api/issues", json={"message": "x"}, headers=own).status_code == 201
    assert client.get("/api/health", headers={"Host": "evil.example"}).status_code == 400


def test_events_reach_the_browser(committed_db):
    """The real thing: a server, a NOTIFY from another connection, and a streaming client."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8917, log_level="error"))
    thread = threading.Thread(target=server.run)
    thread.start()
    received: list[dict] = []
    try:
        while not server.started:
            time.sleep(0.05)
        with httpx.stream("GET", "http://127.0.0.1:8917/api/events", timeout=20) as response:
            lines = response.iter_lines()
            assert next(lines).startswith("retry")
            time.sleep(1)  # let the LISTEN connection come up
            with db.session_scope() as session:
                session.add(
                    Document(
                        original_filename="a.pdf", storage_path="x", sha256="0" * 64, mime_type="x"
                    )
                )
            log_issue("warning", "worker", "PING", "Hello")
            for line in lines:
                if line.startswith("data: "):
                    received.append(json.loads(line[6:]))
                    break
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    assert received[0]["type"] == "issue.created"
    assert received[0]["data"]["message"] == "Hello"


def test_export_all_data(client, session, make_document):
    from io import BytesIO

    from openpyxl import load_workbook

    process(session, make_document)
    session.execute(Vendor.__table__.update().values(name="=HYPERLINK(1)"))
    session.commit()
    response = client.get("/api/export/xlsx")
    assert response.status_code == 200
    assert "papertrail-data-" in response.headers["content-disposition"]
    book = load_workbook(BytesIO(response.content))
    assert book.sheetnames[:3] == ["vendors", "invoices", "invoice_line_items"]
    assert "documents" in book.sheetnames
    vendors = book["vendors"]
    name = vendors.cell(2, [c.value for c in vendors[1]].index("name") + 1)
    assert name.value == "=HYPERLINK(1)" and name.data_type == "s"
    assert book["invoice_line_items"].max_row == 3
    invoices = book["invoices"]
    header = [c.value for c in invoices[1]]
    assert invoices.cell(2, header.index("total_amount") + 1).value == 17700
