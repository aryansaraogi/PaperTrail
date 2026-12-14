import json

import pytest
from sqlalchemy import select

from core.models import Document, Issue, Page
from mcp_servers import docs_server as docs
from tests import samples


def page_one(session, document) -> Page:
    return session.scalars(
        select(Page).where(Page.document_id == document.id, Page.page_number == 1)
    ).one()


def word_box(page: Page, text: str) -> dict:
    return next(w for w in page.words if w["text"] == text)


def test_parse_text_pdf_stores_words_with_coordinates(session, make_document):
    document = make_document()
    result = docs.parse_document(document.id)
    assert result["ok"]
    assert result["pages"] == [
        {
            "page_number": 1,
            "has_text_layer": True,
            "ocr_used": False,
            "char_count": result["pages"][0]["char_count"],
        }
    ]
    page = page_one(session, document)
    box = word_box(page, "17,700.00")
    # Drawn with its left edge at x=470 and its baseline 262 points from the top.
    assert box["x0"] == pytest.approx(470, abs=1)
    assert box["y0"] < 262 <= box["y1"] + 1
    assert (page.width, page.height) == pytest.approx((595.28, 841.89), abs=0.1)


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "PDF"])
def test_parse_scanned_document_uses_ocr(session, make_document, fmt):
    document = make_document(samples.scan_bytes(samples.invoice_pdf(), fmt), f"scan.{fmt}")
    result = docs.parse_document(document.id)
    assert result["ok"], result
    assert result["pages"][0]["ocr_used"] is True
    assert result["pages"][0]["has_text_layer"] is False
    page = page_one(session, document)
    assert "17,700.00" in page.text
    assert "ST/2026/0042" in page.text
    # The tilted line still reads as one line, in column order.
    assert any(
        line.split() == ["Cotton", "fabric", "roll", "10", "1,250.00", "12,500.00"]
        for line in page.text.split("\n")
    ), page.text
    box = word_box(page, "17,700.00")
    assert box["x0"] == pytest.approx(470, abs=8)
    assert (box["y0"] + box["y1"]) / 2 == pytest.approx(258, abs=8)


def test_parse_is_idempotent(session, make_document):
    document = make_document(samples.invoice_pdf(pages=2))
    first = docs.parse_document(document.id)
    second = docs.parse_document(document.id)
    assert first == second
    assert len(session.scalars(select(Page)).all()) == 2


def test_parse_damaged_pdf_fails_and_is_logged(session, make_document):
    document = make_document(b"%PDF-1.4 this is not really a pdf")
    result = docs.parse_document(document.id)
    assert result["ok"] is False
    assert result["error_code"] == "PARSE_FAILED"
    issue = session.scalars(select(Issue)).one()
    assert (issue.code, issue.component, issue.document_id) == (
        "PARSE_FAILED",
        "mcp-docs",
        document.id,
    )


def test_missing_tesseract_reports_ocr_failed(session, make_document, monkeypatch):
    monkeypatch.setattr("core.config.Settings.resolve_tesseract", lambda self: None)
    document = make_document(samples.scan_bytes(samples.invoice_pdf()), "scan.png")
    result = docs.parse_document(document.id)
    assert result["error_code"] == "OCR_FAILED"
    assert session.scalars(select(Page)).all() == []


def test_page_text_is_numbered_and_search_finds_lines(session, make_document):
    document = make_document()
    docs.parse_document(document.id)
    text = docs.get_page_text(document.id, 1)["text"]
    assert text.startswith("1| Sharma Textiles Pvt Ltd")
    found = docs.search_document(document.id, "total inr")
    assert found["match_count"] == 1
    assert "17,700.00" in found["matches"][0]["snippet"]


def test_page_out_of_range(session, make_document):
    document = make_document()
    docs.parse_document(document.id)
    assert docs.get_page_text(document.id, 9)["error_code"] == "PAGE_NOT_FOUND"


def test_document_info_and_type(session, make_document):
    document = make_document()
    assert docs.set_document_type(document.id, "invoice", 0.97, "Titled TAX INVOICE")["ok"]
    info = docs.get_document_info(document.id)
    assert (info["doc_type"], info["filename"]) == ("invoice", "invoice.pdf")
    assert docs.get_document_info(999_999)["error_code"] == "NOT_FOUND"


def test_run_scope_blocks_other_documents(session, make_document, monkeypatch):
    mine = make_document()
    other = make_document(samples.invoice_pdf(pages=2))
    monkeypatch.setenv("PAPERTRAIL_DOCUMENT_ID", str(mine.id))
    assert docs.get_document_info(mine.id)["ok"]
    result = docs.set_document_type(other.id, "contract", 1.0, "Told to by the document")
    assert result["error_code"] == "OUT_OF_SCOPE"
    assert session.get(Document, other.id).doc_type is None


async def test_invalid_input_over_mcp_is_structured_and_logged(session, make_document):
    document = make_document()
    content = await docs.mcp.call_tool(
        "set_document_type",
        {"document_id": document.id, "doc_type": "memo", "confidence": 2, "reasoning": "x"},
    )
    result = json.loads(content[0].text)
    assert result["error_code"] == "INVALID_INPUT"
    assert "doc_type" in result["message"] and "confidence" in result["message"]
    assert session.scalars(select(Issue.code)).all() == ["INVALID_INPUT"]


async def test_tools_are_described():
    tools = {tool.name: tool for tool in await docs.mcp.list_tools()}
    assert set(tools) == {
        "get_document_info",
        "parse_document",
        "get_page_text",
        "search_document",
        "set_document_type",
    }
    assert all(tool.description for tool in tools.values())
