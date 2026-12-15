"""Queue, pipeline and failure handling, with FakeRuntime in place of Claude."""

import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from core import db
from core.config import get_settings
from core.documents import enqueue_document, ingest
from core.models import (
    Document,
    ExtractionRun,
    FieldProvenance,
    Invoice,
    InvoiceLineItem,
    Issue,
    Job,
    ReviewItem,
    Vendor,
)
from core.state import CLAUDE_STATUS, get_state
from tests import samples
from tests.fake_runtime import FakeRuntime, classify_as, extract_invoice, field
from worker import queue
from worker.inbox_watcher import InboxWatcher
from worker.main import Worker, claude_gate, set_claude_status
from worker.pipeline import Pipeline
from worker.runtime import StageResult


def error(code: str, message: str = "it failed") -> StageResult:
    return StageResult(error_code=code, error_message=message, exit_code=1)


def run_next(session, runtime) -> Job:
    """Claim the next job and run it the way the worker does."""
    worker = Worker(runtime)
    job = queue.claim(session, ["process_document"])
    assert job is not None
    session.commit()
    worker.handle(job)
    session.expire_all()
    return session.get(Job, job.id)


def issue_codes(session) -> list[str]:
    return list(session.scalars(select(Issue.code).order_by(Issue.id)))


# --- pipeline ---------------------------------------------------------------------------


def test_three_documents_end_to_end(session, make_document):
    """A clean invoice, a second copy of the same invoice, and one that does not add up."""
    clean = make_document()
    copy = make_document(samples.invoice_pdf(pages=2), "copy.pdf")
    wrong_lines = [
        (x, y, "18,700.00" if t == "17,700.00" else t.replace("0042", "0043"), s)
        for x, y, t, s in samples.INVOICE_LINES
    ]
    wrong = make_document(samples.invoice_pdf(wrong_lines), "wrong.pdf")

    run_next(session, FakeRuntime())
    run_next(session, FakeRuntime())
    wrong_runtime = FakeRuntime(
        extract=extract_invoice(
            invoice_number=field("ST/2026/0043"), total_amount=field("18700.00", "18,700.00")
        )
    )
    run_next(session, wrong_runtime)

    assert [session.get(Document, d.id).status for d in (clean, copy, wrong)] == [
        "stored",
        "needs_review",
        "needs_review",
    ]
    assert set(session.scalars(select(Job.status))) == {"done"}
    assert session.scalars(select(Invoice.document_id).order_by(Invoice.id)).all() == [
        clean.id,
        wrong.id,
    ]
    assert session.scalar(select(func.count()).select_from(InvoiceLineItem)) == 4
    assert session.scalar(select(func.count()).select_from(Vendor)) == 1

    duplicate, mismatch = session.scalars(select(ReviewItem).order_by(ReviewItem.id))
    assert (duplicate.reason, duplicate.document_id) == ("possible_duplicate", copy.id)
    assert mismatch.details["code"] == "TOTAL_MISMATCH"
    assert mismatch.details["explanation"] == "Printed like this"
    assert mismatch.status == "open"
    # The validation agent only runs when a check failed.
    assert wrong_runtime.calls == ["intake", "extract", "validate"]
    assert f"review_id {mismatch.id}" in wrong_runtime.prompts[-1]

    runs = session.scalars(select(ExtractionRun).where(ExtractionRun.document_id == clean.id)).all()
    assert [(r.stage, r.status) for r in runs] == [
        ("intake", "succeeded"),
        ("extract", "succeeded"),
    ]


def test_extract_stage_gets_only_tools_for_the_type(session, make_document):
    make_document()
    runtime = FakeRuntime()
    run_next(session, runtime)
    tools = {tool.rsplit("__", 1)[1] for tool in runtime.allowed[1]}
    assert "create_invoice" in tools
    assert not tools & {"create_receipt", "create_contract", "query_database", "parse_document"}


@pytest.mark.parametrize(("doc_type", "confidence"), [("unknown", 0.9), ("invoice", 0.4)])
def test_unclear_type_stops_for_review(session, make_document, doc_type, confidence):
    document = make_document()
    runtime = FakeRuntime(intake=classify_as(doc_type, confidence))
    run_next(session, runtime)
    assert runtime.calls == ["intake", "intake"]  # asked twice before giving up
    assert session.get(Document, document.id).status == "needs_review"
    assert session.scalars(select(ReviewItem.reason)).all() == ["unknown_doc_type"]


def test_chosen_type_skips_classification(session, make_document):
    document = make_document()
    session.execute(update(Job).values(payload={"doc_type": "invoice"}))
    runtime = FakeRuntime()
    run_next(session, runtime)
    assert runtime.calls == ["extract"]
    assert session.get(Document, document.id).status == "stored"


def test_reprocessing_replaces_earlier_results(session, make_document):
    document = make_document()
    run_next(session, FakeRuntime())
    before = session.scalar(select(func.count()).select_from(FieldProvenance))
    enqueue_document(session, document)
    session.commit()
    run_next(session, FakeRuntime())
    assert session.scalar(select(func.count()).select_from(Invoice)) == 1
    assert session.scalar(select(func.count()).select_from(Vendor)) == 1
    assert session.scalar(select(func.count()).select_from(FieldProvenance)) == before
    assert session.get(Document, document.id).status == "stored"


def test_nothing_extracted_goes_to_review(session, make_document):
    document = make_document()
    empty = {"records_created": [], "fields_flagged": 0, "notes": "Could not read it"}
    runtime = FakeRuntime(extract=lambda _: empty)
    run_next(session, runtime)
    assert runtime.calls == ["intake", "extract", "extract"]
    assert session.get(Document, document.id).status == "needs_review"
    assert session.scalars(select(ReviewItem)).one().details["code"] == "NOTHING_EXTRACTED"


def test_agent_that_did_nothing_gets_a_second_try(session, make_document):
    """The evaluation lost a purchase order this way: the docs server was still starting
    when the agent looked for its tools, so it stored nothing and said so."""
    document = make_document()
    idle = {"records_created": [], "fields_flagged": 0, "notes": "Tools not available yet"}
    runtime = FakeRuntime(
        extract=[lambda _: idle, extract_invoice()],
        intake=[classify_as("unknown", 0.3), classify_as("invoice")],
    )
    run_next(session, runtime)
    assert runtime.calls == ["intake", "intake", "extract", "extract"]
    assert session.get(Document, document.id).status == "stored"
    assert issue_codes(session) == ["STAGE_RETRY", "STAGE_RETRY"]


def test_damaged_file_fails_without_calling_the_agent(session, make_document):
    document = make_document(b"%PDF-1.7 broken", "broken.pdf")
    runtime = FakeRuntime()
    job = run_next(session, runtime)
    document = session.get(Document, document.id)
    assert runtime.calls == []
    assert (job.status, document.status) == ("failed", "failed")
    assert "could not be opened" in document.error
    assert issue_codes(session) == ["PARSE_FAILED"]


# --- agent failures ---------------------------------------------------------------------


def test_rate_limit_backs_off_without_using_attempts(session, make_document):
    document = make_document()
    waits = []
    for _ in range(4):
        job = run_next(session, FakeRuntime(intake=error("RATE_LIMITED")))
        assert (job.status, job.attempts) == ("retry_wait", 0)
        waits.append(round((job.run_after - datetime.now(UTC)).total_seconds() / 60))
        assert claude_gate() == "closed"
        assert session.get(Document, document.id).status == "queued"
        job.run_after = datetime.now(UTC) - timedelta(minutes=10)
        session.commit()
    assert waits == [2, 8, 30, 30]
    assert issue_codes(session) == ["RATE_LIMITED"] * 4
    status = get_state(session, CLAUDE_STATUS)[0]
    assert status["status"] == "rate_limited" and "retrying at" in status["message"]

    job = run_next(session, FakeRuntime())
    assert job.status == "done"
    assert get_state(session, CLAUDE_STATUS)[0]["status"] == "ready"


def test_lost_login_pauses_the_queue(session, make_document):
    document = make_document()
    job = run_next(session, FakeRuntime(intake=error("CLAUDE_AUTH")))
    assert (job.status, job.attempts) == ("pending", 0)
    assert session.get(Document, document.id).status == "queued"
    assert claude_gate() == "recheck"
    assert issue_codes(session) == ["CLAUDE_AUTH"]


def test_missing_claude_fails_the_job(session, make_document):
    document = make_document()
    job = run_next(session, FakeRuntime(intake=error("CLAUDE_NOT_INSTALLED")))
    assert job.status == "failed"
    assert session.get(Document, document.id).status == "failed"
    assert get_state(session, CLAUDE_STATUS)[0]["status"] == "not_installed"


@pytest.mark.parametrize("code", ["CLAUDE_TIMEOUT", "CLAUDE_EXIT_NONZERO"])
def test_other_failures_retry_three_times(session, make_document, code):
    document = make_document()
    for attempt in (1, 2, 3):
        job = run_next(session, FakeRuntime(extract=error(code)))
        assert job.attempts == attempt
        job.run_after = datetime.now(UTC) - timedelta(minutes=1)
        session.commit()
    assert (job.status, job.last_error) == ("failed", "it failed")
    assert session.get(Document, document.id).status == "failed"
    assert issue_codes(session) == [code] * 3


def test_missing_output_is_retried_once(session, make_document):
    document = make_document()
    runtime = FakeRuntime(intake=[error("NO_STRUCTURED_OUTPUT"), classify_as("invoice")])
    run_next(session, runtime)
    assert runtime.calls == ["intake", "intake", "extract"]
    assert session.get(Document, document.id).status == "stored"


def test_missing_output_twice_goes_to_review(session, make_document):
    document = make_document()
    runtime = FakeRuntime(extract=error("NO_STRUCTURED_OUTPUT"))
    job = run_next(session, runtime)
    assert runtime.calls == ["intake", "extract", "extract"]
    assert job.status == "done"
    assert session.get(Document, document.id).status == "needs_review"


def test_crash_in_the_pipeline_is_logged_and_retried(session, make_document, monkeypatch):
    make_document()

    def broken(*args):
        raise ZeroDivisionError("oops")

    monkeypatch.setattr(Pipeline, "_extract", broken)
    job = run_next(session, FakeRuntime())
    assert job.status == "retry_wait"
    issue = session.scalars(select(Issue)).one()
    assert issue.code == "JOB_CRASHED"
    assert "ZeroDivisionError" in issue.details["traceback"]


# --- queue ------------------------------------------------------------------------------


def test_concurrent_workers_never_share_a_job(committed_db):
    with db.session_scope() as session:
        session.add_all(Job(kind="process_document") for _ in range(12))
    claimed: list[int] = []
    barrier = threading.Barrier(4)

    def work() -> None:
        barrier.wait()
        while True:
            with db.session_scope() as session:
                job = queue.claim(session, ["process_document"])
            if job is None:
                return
            claimed.append(job.id)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(claimed) == len(set(claimed)) == 12


def test_claim_respects_run_after(session):
    session.add(Job(kind="process_document", run_after=datetime.now(UTC) + timedelta(hours=1)))
    session.flush()
    assert queue.claim(session, ["process_document"]) is None


def test_jobs_of_a_dead_worker_are_requeued(session):
    old = datetime.now(UTC) - timedelta(minutes=5)
    fresh = datetime.now(UTC)
    session.add_all(
        Job(kind="process_document", status="running", attempts=1, locked_at=at)
        for at in (old, fresh)
    )
    session.flush()
    assert [job.status for job in queue.requeue_stale(session)] == ["retry_wait"]


# --- health and inbox -------------------------------------------------------------------


class StubClaude:
    def __init__(self, version="2.1", logged_in=True, ping=None) -> None:
        self._version, self._logged_in = version, logged_in
        self._ping = ping or StageResult()

    def version(self):
        return self._version

    def logged_in(self):
        return self._logged_in

    def ping(self):
        return self._ping


@pytest.mark.parametrize(
    ("claude", "status", "codes"),
    [
        (StubClaude(), "ready", []),
        (StubClaude(version=None), "not_installed", ["CLAUDE_NOT_INSTALLED"]),
        (StubClaude(logged_in=False), "not_logged_in", ["CLAUDE_AUTH"]),
        (StubClaude(ping=error("CLAUDE_AUTH")), "not_logged_in", ["CLAUDE_AUTH"]),
        (StubClaude(ping=error("CLAUDE_TIMEOUT")), "error", ["CLAUDE_TIMEOUT"]),
    ],
)
def test_health_check(session, claude, status, codes):
    Worker(claude).check_claude()
    assert get_state(session, CLAUDE_STATUS)[0]["status"] == status
    assert issue_codes(session) == codes


def test_gate_opens_when_the_waiting_time_is_over(session):
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    set_claude_status("rate_limited", "", retry_at=past)
    assert claude_gate() == "open"


def test_inbox_files_are_ingested_once_settled(session, tmp_path):
    watcher = InboxWatcher(tmp_path)
    (tmp_path / "a.pdf").write_bytes(samples.invoice_pdf())
    (tmp_path / "notes.txt").write_text("not a document")
    watcher.scan()
    assert session.scalars(select(Document)).all() == []

    watcher._pending = {path: (size, at - 5) for path, (size, at) in watcher._pending.items()}
    watcher.scan()
    document = session.scalars(select(Document)).one()
    assert (document.source, document.original_filename) == ("inbox", "a.pdf")
    assert (tmp_path / "processed" / "a.pdf").exists()
    assert (tmp_path / "rejected" / "notes.txt").exists()
    assert issue_codes(session) == ["UNSUPPORTED_FILE"]


def test_growing_file_is_left_alone(session, tmp_path):
    watcher = InboxWatcher(tmp_path)
    path = tmp_path / "big.pdf"
    path.write_bytes(b"%PDF-1")
    watcher.scan()
    watcher._pending = {p: (size, at - 5) for p, (size, at) in watcher._pending.items()}
    path.write_bytes(samples.invoice_pdf())
    watcher.scan()
    assert path.exists()
    assert session.scalars(select(Document)).all() == []


def test_upload_limit(session, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_upload_mb", 0)
    with pytest.raises(ValueError, match="larger than"):
        ingest(session, "a.pdf", samples.invoice_pdf(), "upload")


# --- duplicates of documents that stored nothing ------------------------------------------


def unreadable_vendor(document_id: int) -> dict:
    """What the agent did with the scan in the evaluation: no vendor name, so no invoice."""
    from mcp_servers import db_server

    db_server.flag_for_review(
        document_id, "validation_failed", "The vendor's name is not legible", "vendors"
    )
    return {"records_created": [], "fields_flagged": 1, "notes": "Vendor name not legible"}


def duplicate_reasons(session, document) -> list[str]:
    return list(
        session.scalars(
            select(ReviewItem.reason).where(
                ReviewItem.document_id == document.id, ReviewItem.reason == "possible_duplicate"
            )
        )
    )


def test_clean_copy_after_an_unreadable_scan_is_flagged(session, make_document):
    scan = make_document()
    run_next(session, FakeRuntime(extract=unreadable_vendor))
    copy = make_document(samples.invoice_pdf(pages=2), "copy.pdf")
    run_next(session, FakeRuntime())

    item = session.scalars(
        select(ReviewItem).where(ReviewItem.reason == "possible_duplicate")
    ).one()
    assert item.document_id == copy.id and item.table_name == "invoices"
    assert item.details["other_document_id"] == scan.id
    assert "ST/2026/0042" in item.details["message"]


def test_unreadable_scan_after_its_clean_copy_is_flagged(session, make_document):
    original = make_document()
    run_next(session, FakeRuntime())
    scan = make_document(samples.invoice_pdf(pages=2), "scan.pdf")
    run_next(session, FakeRuntime(extract=unreadable_vendor))

    assert duplicate_reasons(session, scan) == ["possible_duplicate"]
    assert duplicate_reasons(session, original) == []


def test_different_invoice_is_not_a_text_duplicate(session, make_document):
    make_document()
    run_next(session, FakeRuntime(extract=unreadable_vendor))
    other = [
        (x, y, t.replace("0042", "0099").replace("17,700.00", "18,000.00"), s)
        for x, y, t, s in samples.INVOICE_LINES
    ]
    make_document(samples.invoice_pdf(other), "other.pdf")
    run_next(
        session,
        FakeRuntime(
            extract=extract_invoice(
                invoice_number=field("ST/2026/0099"), total_amount=field("18000.00", "18,000.00")
            )
        ),
    )
    assert (
        session.scalars(select(ReviewItem).where(ReviewItem.reason == "possible_duplicate")).all()
        == []
    )


def test_same_number_alone_is_not_enough(session, make_document):
    """A number found in another text, with a different total, is not taken as a copy."""
    make_document()
    run_next(session, FakeRuntime(extract=unreadable_vendor))
    make_document(samples.invoice_pdf(pages=2), "copy.pdf")
    run_next(
        session, FakeRuntime(extract=extract_invoice(total_amount=field("17000.00", "17,700.00")))
    )
    assert not any(r.reason == "possible_duplicate" for r in session.scalars(select(ReviewItem)))


def test_copy_refused_at_creation_does_not_flag_its_original(session, make_document):
    """The copy already has its review item from the unique constraint. The original must
    not be sent to review a second time because of the copy's text."""
    original = make_document()
    run_next(session, FakeRuntime())
    copy = make_document(samples.invoice_pdf(pages=2), "copy.pdf")
    run_next(session, FakeRuntime())
    assert duplicate_reasons(session, copy) == ["possible_duplicate"]
    from core.validation import validate_document

    assert all(r.passed for r in validate_document(session, original.id))
