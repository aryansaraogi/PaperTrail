"""The eval scorer, checked against answers stored straight from the ground truth."""

from decimal import Decimal

from core.models import (
    Contract,
    ContractParty,
    Document,
    Invoice,
    InvoiceLineItem,
    ReviewItem,
    Vendor,
)
from eval.generate_synthetic import generate, plan, rupees
from eval.run_eval import same, score


def store(session, item, n):
    document = Document(
        original_filename=item["file"],
        storage_path="x",
        sha256=f"{n:064d}",
        mime_type="application/pdf",
        doc_type=item["doc_type"],
        status="stored",
    )
    session.add(document)
    session.flush()
    truth = item["truth"]
    if item["doc_type"] == "invoice":
        vendor = Vendor(normalized_name=f"v{n}", **truth["vendor"])
        session.add(vendor)
        session.flush()
        invoice = Invoice(document_id=document.id, vendor_id=vendor.id, **truth["invoice"])
        session.add(invoice)
        session.flush()
        for i, line in enumerate(truth["line_items"], 1):
            session.add(InvoiceLineItem(invoice_id=invoice.id, line_no=i, **line))
    if item["doc_type"] == "contract":
        contract = Contract(document_id=document.id, **truth["contract"])
        session.add(contract)
        session.flush()
        session.add_all(ContractParty(contract_id=contract.id, **p) for p in truth["parties"])
    return document


def test_perfect_answers_score_full_marks(session, tmp_path):
    truth = [t.as_json() for t in generate(12, tmp_path, seed=3)]
    for n, item in enumerate(truth):
        if item["doc_type"] in ("invoice", "contract") and not item["duplicate_of"]:
            document = store(session, item, n)
            if item["bad_totals"]:
                session.add(
                    ReviewItem(
                        document_id=document.id,
                        reason="validation_failed",
                        details={"code": "TOTAL_MISMATCH"},
                    )
                )
    session.commit()
    result = score(truth, wall_seconds=60, model="test")
    assert result["field_accuracy_by_doc_type"]["invoice"]["accuracy"] == 1.0
    assert result["field_accuracy_by_doc_type"]["contract"]["accuracy"] == 1.0
    assert result["field_accuracy_by_doc_type"]["receipt"]["accuracy"] == 0.0
    assert result["exception_recall"] == 1.0
    assert result["duplicate_recall"] == 0.0


def test_matching_rules():
    assert same("total_amount", "1250.00", Decimal("1250"))
    assert not same("total_amount", "1250.00", Decimal("1250.01"))
    assert same("invoice_date", "2026-11-05", "2026-11-05")
    assert same("name", "Sharma Textiles Pvt. Ltd.", "SHARMA TEXTILES PVT LTD")
    assert not same("name", "Sharma Textiles", "Verma Textiles")
    assert same("due_date", None, None) and not same("due_date", None, "2026-01-01")
    assert same("governing_law", "India", "Laws of India")


def test_mix_and_number_format():
    assert len(plan(200)) == 200
    assert [plan(200).count(k) for k in ("invoice", "receipt", "purchase_order", "contract")] == [
        120,
        40,
        25,
        15,
    ]
    assert rupees(Decimal("125000.5")) == "1,25,000.50"
    assert rupees(Decimal("999")) == "999.00"


def test_planted_errors_exceed_the_tolerance(tmp_path):
    from core.validation import close_enough

    for item in generate(40, tmp_path, seed=5):
        if item.bad_totals:
            invoice = item.truth["invoice"]
            computed = Decimal(invoice["subtotal"]) + Decimal(invoice["tax_amount"])
            assert not close_enough(computed, Decimal(invoice["total_amount"]))
