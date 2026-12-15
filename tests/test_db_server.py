import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from core.models import (
    ContractParty,
    Document,
    FieldProvenance,
    Invoice,
    InvoiceLineItem,
    Issue,
    PurchaseOrder,
    Receipt,
    ReviewItem,
    Vendor,
)
from core.schemas import (
    ContractFields,
    InvoiceFields,
    LineItemFields,
    PartyFields,
    PurchaseOrderFields,
    ReceiptFields,
    VendorFields,
)
from core.validation import validate_document
from core.writes import normalize_vendor_name
from mcp_servers import db_server as db
from mcp_servers import docs_server as docs
from tests import samples


def f(value, quote=None, confidence=0.98, page=1) -> dict:
    return {
        "value": value,
        "source_quote": quote or str(value),
        "page_number": page,
        "confidence": confidence,
    }


VENDOR = {"name": f("Sharma Textiles Pvt Ltd"), "gstin": f("27AAPFU0939F1ZV")}
INVOICE = {
    "invoice_number": f("ST/2026/0042"),
    "invoice_date": f("2026-11-05", "05 Nov 2026"),
    "due_date": f("2026-12-05", "05 Dec 2026"),
    "currency": f("INR", "Total INR"),
    "subtotal": f("15000.00", "15,000.00"),
    "tax_amount": f("2700.00", "2,700.00"),
    "total_amount": f("17700.00", "17,700.00"),
}
ITEMS = [
    {
        "description": f("Cotton fabric roll"),
        "quantity": f(10),
        "unit_price": f("1250.00", "1,250.00"),
        "amount": f("12500.00", "12,500.00"),
    },
    {
        "description": f("Polyester thread box"),
        "quantity": f(5),
        "unit_price": f("500.00"),
        "amount": f("2500.00", "2,500.00"),
    },
]


@pytest.fixture
def document(session, make_document) -> Document:
    document = make_document()
    assert docs.parse_document(document.id)["ok"]
    return document


def add_vendor(document, **overrides) -> int:
    result = db.upsert_vendor(document.id, VendorFields.model_validate(VENDOR | overrides))
    assert result["ok"], result
    return result["vendor_id"]


def add_invoice(document, vendor_id, **overrides) -> dict:
    fields = InvoiceFields.model_validate(INVOICE | overrides)
    return db.create_invoice(document.id, vendor_id, fields)


def add_items(invoice_id, items=ITEMS) -> dict:
    return db.add_invoice_line_items(invoice_id, [LineItemFields.model_validate(i) for i in items])


def test_invoice_with_lines_and_provenance(session, document):
    invoice = add_invoice(document, add_vendor(document))
    assert invoice["ok"] and invoice["fields_flagged"] == []
    items = add_items(invoice["row_id"])
    assert items["ok"] and items["fields_flagged"] == {}

    row = session.get(Invoice, invoice["row_id"])
    assert row.invoice_date == date(2026, 11, 5)
    assert row.total_amount == Decimal("17700.00")
    lines = session.scalars(select(InvoiceLineItem).order_by(InvoiceLineItem.line_no)).all()
    assert [(i.line_no, i.amount) for i in lines] == [(1, Decimal("12500")), (2, Decimal("2500"))]

    provenance = session.scalars(select(FieldProvenance)).all()
    assert len(provenance) == len(VENDOR) + len(INVOICE) + sum(len(i) for i in ITEMS)
    assert all(p.bbox for p in provenance)
    quantity = next(
        p for p in provenance if p.row_id == lines[0].id and p.column_name == "quantity"
    )
    assert quantity.bbox["x0"] == pytest.approx(300, abs=1)
    assert session.scalars(select(ReviewItem)).all() == []


def test_failed_write_leaves_nothing_behind(session, document, monkeypatch):
    vendor_id = add_vendor(document)
    before = len(session.scalars(select(FieldProvenance)).all())

    def broken(*args, **kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(db, "_record", broken)
    result = add_invoice(document, vendor_id)
    assert result["error_code"] == "INTERNAL_ERROR"
    assert "disk on fire" not in result["message"]
    assert session.scalars(select(Invoice)).all() == []
    assert len(session.scalars(select(FieldProvenance)).all()) == before
    issue = session.scalars(select(Issue)).one()
    assert "disk on fire" in issue.details["traceback"]


def test_doubtful_fields_go_to_review(session, document):
    result = add_invoice(
        document,
        add_vendor(document),
        due_date=f("2026-12-05", "05 Dec 2026", confidence=0.6),
        subtotal=f("15000.00", "Fifteen thousand rupees only"),
        tax_amount=f("2800.00", "2,700.00"),
    )
    assert sorted(result["fields_flagged"]) == ["due_date", "subtotal", "tax_amount"]
    items = {i.column_name: i for i in session.scalars(select(ReviewItem))}
    assert items["due_date"].reason == "low_confidence"
    assert items["subtotal"].reason == "unmatched_quote"
    assert items["tax_amount"].reason == "unmatched_quote"
    assert "does not contain" in items["tax_amount"].details["message"]
    stored = session.scalars(
        select(FieldProvenance).where(FieldProvenance.column_name == "subtotal")
    ).one()
    assert stored.bbox is None
    assert session.scalars(select(Issue.code)).all() == ["QUOTE_UNMATCHED"] * 2


def test_duplicate_invoice_is_refused_and_flagged(session, document, make_document):
    vendor_id = add_vendor(document)
    first = add_invoice(document, vendor_id)
    other = make_document(samples.invoice_pdf(pages=2))
    docs.parse_document(other.id)
    result = add_invoice(other, vendor_id)
    assert result["error_code"] == "DUPLICATE"
    assert result["existing_row_id"] == first["row_id"]
    assert len(session.scalars(select(Invoice)).all()) == 1
    item = session.scalars(select(ReviewItem)).one()
    assert (item.reason, item.document_id) == ("possible_duplicate", other.id)


def test_repeating_a_call_for_the_same_document_is_not_a_duplicate_to_review(session, document):
    vendor_id = add_vendor(document)
    first = add_invoice(document, vendor_id)
    again = add_invoice(document, vendor_id)
    assert (again["error_code"], again["existing_row_id"]) == ("DUPLICATE", first["row_id"])
    assert session.scalars(select(ReviewItem)).all() == []


def test_vendor_matching(session, document):
    vendor_id = add_vendor(document)
    by_name = db.upsert_vendor(
        document.id,
        VendorFields.model_validate(
            {"name": f("SHARMA TEXTILES"), "address": f("14 MG Road, Pune 411001")}
        ),
    )
    assert (by_name["vendor_id"], by_name["created"]) == (vendor_id, False)
    by_gstin = db.upsert_vendor(
        document.id,
        VendorFields.model_validate({"name": f("STPL"), "gstin": f("27AAPFU0939F1ZV")}),
    )
    assert by_gstin["vendor_id"] == vendor_id
    vendor = session.get(Vendor, vendor_id)
    session.refresh(vendor)
    assert vendor.name == "Sharma Textiles Pvt Ltd"
    assert vendor.address == "14 MG Road, Pune 411001"
    assert vendor.aliases == ["SHARMA TEXTILES", "STPL"]

    matches = db.find_vendor("Sharma Textile Private Limited")["matches"]
    assert matches[0]["vendor_id"] == vendor_id and matches[0]["similarity"] > 0.7
    assert db.find_vendor("Something Else", "27AAPFU0939F1ZV")["matches"][0]["similarity"] == 1.0
    assert db.find_vendor("Zzyzx Mining")["matches"] == []


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("ACME Pvt. Ltd.", "acme"),
        ("Acme Private Limited", "acme"),
        ("Johnson & Sons, Inc.", "johnson and sons"),
        ("Ltd", "ltd"),
        ("  Café   Noir LLC ", "café noir"),
    ],
)
def test_vendor_name_normalization(name, expected):
    assert normalize_vendor_name(name) == expected


def test_receipt(session, document):
    result = db.create_receipt(
        document.id,
        add_vendor(document),
        ReceiptFields.model_validate(
            {"receipt_date": INVOICE["invoice_date"], "total_amount": INVOICE["total_amount"]}
        ),
    )
    assert result["ok"]
    assert session.get(Receipt, result["row_id"]).currency == "INR"


def test_purchase_order_with_items(session, document):
    fields = PurchaseOrderFields.model_validate(
        {
            "po_number": f("ST/2026/0042"),
            "po_date": INVOICE["invoice_date"],
            "total_amount": INVOICE["total_amount"],
        }
    )
    vendor_id = add_vendor(document)
    order = db.create_purchase_order(document.id, vendor_id, fields)
    assert order["ok"]
    items = [LineItemFields.model_validate(i) for i in ITEMS]
    first = db.add_purchase_order_items(order["row_id"], items)
    assert len(first["row_ids"]) == 2
    assert db.create_purchase_order(document.id, vendor_id, fields)["error_code"] == "DUPLICATE"
    assert session.get(PurchaseOrder, order["row_id"]).po_number == "ST/2026/0042"


def test_contract_links_known_parties(session, document):
    vendor_id = add_vendor(document)
    contract = db.create_contract(
        document.id,
        ContractFields.model_validate(
            {"title": f("TAX INVOICE"), "effective_date": INVOICE["invoice_date"]}
        ),
    )
    assert contract["ok"]
    result = db.add_contract_parties(
        contract["row_id"],
        [
            PartyFields.model_validate(
                {"party_name": f("Sharma Textiles Private Limited"), "role": f("vendor", "Sharma")}
            ),
            PartyFields.model_validate(
                {"party_name": f("Nobody Known"), "role": f("client", "Pune")}
            ),
        ],
    )
    assert result["ok"], result
    parties = session.scalars(select(ContractParty).order_by(ContractParty.id)).all()
    assert [p.vendor_id for p in parties] == [vendor_id, None]


def test_flag_for_review(session, document, make_document):
    invoice_id = add_invoice(document, add_vendor(document))["row_id"]
    ok = db.flag_for_review(
        document.id, "validation_failed", "Check", "invoices", invoice_id, "due_date", "2026-12-06"
    )
    assert ok["ok"]
    bad_column = db.flag_for_review(
        document.id, "validation_failed", "Check", "invoices", invoice_id, "nope"
    )
    assert bad_column["error_code"] == "INVALID_INPUT"
    other = make_document(samples.invoice_pdf(pages=2))
    foreign = db.flag_for_review(other.id, "validation_failed", "Check", "invoices", invoice_id)
    assert foreign["error_code"] == "NOT_FOUND"


def test_stored_is_refused_while_review_is_open(session, document):
    db.flag_for_review(document.id, "low_confidence", "Blurry")
    refused = db.mark_document_status(document.id, "stored", "Done")
    assert refused["error_code"] == "OPEN_REVIEW_ITEMS"
    assert db.mark_document_status(document.id, "needs_review", "Blurry")["ok"]
    session.refresh(document)
    assert (document.status, document.error) == ("needs_review", "Blurry")


def test_scope_covers_line_items(session, document, make_document, monkeypatch):
    invoice_id = add_invoice(document, add_vendor(document))["row_id"]
    other = make_document(samples.invoice_pdf(pages=2))
    monkeypatch.setenv("PAPERTRAIL_DOCUMENT_ID", str(other.id))
    assert add_items(invoice_id)["error_code"] == "OUT_OF_SCOPE"
    assert session.scalars(select(InvoiceLineItem)).all() == []


def test_get_record_includes_provenance(session, document):
    invoice_id = add_invoice(document, add_vendor(document))["row_id"]
    result = db.get_record("invoices", invoice_id)
    assert result["record"]["total_amount"] == "17700.00"
    assert result["provenance"]["total_amount"]["quote_found"] is True
    assert db.get_record("invoices", 999)["error_code"] == "NOT_FOUND"


def test_get_schema_lists_only_readable_tables():
    names = {t["name"] for t in db.get_schema()["tables"]}
    assert {"invoices", "vendors", "documents"} <= names
    assert not names & {"pages", "jobs", "issue_log", "system_state", "field_provenance"}


def test_query_database(session):
    assert db.query_database("SELECT 1 AS one")["rows"] == [[1]]
    assert db.query_database("SELECT nope")["error_code"] == "SQL_ERROR"
    assert session.scalars(select(Issue)).one().severity == "info"


def test_rejected_query_is_logged(session):
    result = db.query_database("DROP TABLE invoices")
    assert result["error_code"] == "SQL_REJECTED"
    issue = session.scalars(select(Issue)).one()
    assert issue.code == "SQL_REJECTED"
    assert issue.details["arguments"]["sql"] == "DROP TABLE invoices"


async def test_create_invoice_over_mcp(session, document):
    vendor_id = add_vendor(document)
    arguments = {"document_id": document.id, "vendor_id": vendor_id, "fields": INVOICE}
    result = json.loads((await db.mcp.call_tool("create_invoice", arguments))[0].text)
    assert result["ok"], result
    bad = arguments | {"fields": INVOICE | {"total_amount": f("lots"), "surprise": f("x")}}
    result = json.loads((await db.mcp.call_tool("create_invoice", bad))[0].text)
    assert result["error_code"] == "INVALID_INPUT"
    assert "total_amount" in result["message"] and "surprise" in result["message"]


def failures(session, document) -> set[str]:
    return {
        r.code
        for r in validate_document(session, document.id, today=date(2026, 12, 15))
        if not r.passed
    }


def test_consistent_invoice_passes_every_check(session, document):
    add_items(add_invoice(document, add_vendor(document))["row_id"])
    assert failures(session, document) == set()


def test_inconsistent_invoice_fails_the_right_checks(session, document):
    invoice = add_invoice(
        document,
        add_vendor(document, gstin=f("27AAPFU0939F1XV")),
        invoice_date=f("2027-11-05"),
        subtotal=f("16000.00"),
        currency=f("INR"),
    )
    broken = {**ITEMS[0], "quantity": f(11)}
    add_items(invoice["row_id"], [broken, ITEMS[1]])
    assert failures(session, document) == {
        "INVALID_GSTIN",
        "DATE_IN_FUTURE",
        "DUE_BEFORE_INVOICE",
        "LINE_AMOUNT_MISMATCH",
        "LINE_ITEMS_MISMATCH",
        "TOTAL_MISMATCH",
    }


@pytest.mark.parametrize(
    ("number", "day", "total", "duplicate"),
    [
        ("ST-2026-0042", "2025-01-01", "1.00", True),
        ("ST/2026/0043", "2026-11-08", "17700.00", True),
        ("ST/2026/0043", "2026-11-09", "17700.00", False),
        ("ST/2026/0043", "2026-11-05", "17701.00", False),
    ],
)
def test_near_duplicates(session, document, make_document, number, day, total, duplicate):
    vendor_id = add_vendor(document)
    add_invoice(document, vendor_id)
    other = make_document(samples.invoice_pdf(pages=2))
    fields = InvoiceFields.model_validate(
        {"invoice_number": f(number), "invoice_date": f(day), "total_amount": f(total)}
    )
    assert db.create_invoice(other.id, vendor_id, fields)["ok"]
    assert ("POSSIBLE_DUPLICATE" in failures(session, other)) is duplicate


def test_unreadable_date_still_stores_the_invoice(session, document):
    fields = {k: v for k, v in INVOICE.items() if k not in ("invoice_date", "due_date")}
    result = add_invoice(document, add_vendor(document), **{})  # baseline works
    assert result["ok"]
    other = InvoiceFields.model_validate(
        fields | {"invoice_number": f("ST/2026/0042", "ST/2026/0042")}
    )
    session.execute(Invoice.__table__.delete())
    stored = db.create_invoice(document.id, result and add_vendor(document), other)
    assert stored["ok"], stored
    assert session.get(Invoice, stored["row_id"]).invoice_date is None
    assert "MISSING_VALUE" in failures(session, document)


def test_lines_that_include_tax_may_add_up_to_the_total(session, document):
    """Seen on a real invoice: 211.03 + 354.91 + 177.06 = 743.00 is the total with IGST,
    while the amount before tax is 629.66."""
    invoice = add_invoice(
        document,
        add_vendor(document),
        subtotal=f("12500.00", "12,500.00"),
        tax_amount=f("2250.00", "2,500.00"),
        total_amount=f("15000.00", "15,000.00"),
    )
    add_items(invoice["row_id"])
    assert "LINE_ITEMS_MISMATCH" not in failures(session, document)
    assert "TOTAL_MISMATCH" in failures(session, document)


def test_currency_sign_found_as_printed(session, document):
    """Seen on real invoices: the page says "Rs 1995.00", and the agent quoted "₹"."""
    invoice = add_invoice(document, add_vendor(document), currency=f("INR", "₹"))
    assert invoice["fields_flagged"] == []
    provenance = session.scalars(
        select(FieldProvenance).where(FieldProvenance.column_name == "currency")
    ).one()
    # The sample page prints "Total INR", so that is the quote stored, with its box.
    assert (provenance.source_quote, provenance.bbox is not None) == ("INR", True)


def test_currency_not_printed_at_all_still_goes_to_review(session, document):
    invoice = add_invoice(document, add_vendor(document), currency=f("USD", "$"))
    assert invoice["fields_flagged"] == ["currency"]
