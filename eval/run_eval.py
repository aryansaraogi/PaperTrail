"""Measure extraction accuracy on synthetic documents with known answers.

    uv run python -m eval.run_eval --n 50

Runs the real pipeline, headless Claude Code included, against a separate database
(`papertrail_eval`) and storage folder, so the app's own data is never touched. Writes
`eval/results/<timestamp>.json` and a Markdown summary next to it.
"""

import argparse
import json
import os
import re
import shutil
import sys
import threading
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "eval" / "results"
EVAL_STORAGE = ROOT / "eval" / "storage"
TERMINAL = ("stored", "needs_review", "failed")


def isolate(model: str, concurrency: int) -> None:
    """Point every setting at the eval database and folders. Must run before anything
    connects to a database."""
    from core.config import Settings, get_settings

    base = Settings()
    for name in ("database_url", "database_url_readonly"):
        url = getattr(base, name)
        os.environ[name.upper()] = re.sub(r"/[^/?]+(\?|$)", r"/papertrail_eval\1", url, count=1)
    os.environ |= {
        "STORAGE_DIR": str(EVAL_STORAGE),
        "INBOX_DIR": str(EVAL_STORAGE / "inbox"),
        "CLAUDE_MODEL": model,
        "WORKER_CONCURRENCY": str(concurrency),
    }
    get_settings.cache_clear()
    assert get_settings().database_url.endswith("/papertrail_eval")


def reset_database() -> None:
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text

    from core.config import get_settings
    from core.db import get_engine
    from core.models import Base

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", get_settings().database_url)
    command.upgrade(config, "head")
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with get_engine().begin() as connection:
        connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    shutil.rmtree(EVAL_STORAGE, ignore_errors=True)
    get_settings().ensure_dirs()


def ingest_all(folder: Path, truth: list[dict[str, Any]]) -> None:
    from core.db import session_scope
    from core.documents import ingest

    # Originals first: a duplicate can only be noticed once its original is stored.
    for item in sorted(truth, key=lambda t: t["duplicate_of"] is not None):
        with session_scope() as session:
            ingest(session, item["file"], (folder / item["file"]).read_bytes(), "upload")


def process(total: int, max_hours: float) -> float:
    """Run the worker until every document is settled. Returns the wall-clock seconds."""
    from sqlalchemy import func, select

    from core.db import session_scope
    from core.models import Document
    from worker.main import Worker
    from worker.runtime import ClaudeCodeRuntime
    from worker.stages import RUNTIME_DIR

    # Its own MCP config, so the app's worker keeps pointing at the app's database.
    worker = Worker(ClaudeCodeRuntime(mcp_config=RUNTIME_DIR / "mcp-servers.eval.json"))
    thread = threading.Thread(target=worker.run, daemon=True)
    started = time.monotonic()
    thread.start()
    try:
        while time.monotonic() - started < max_hours * 3600:
            time.sleep(15)
            with session_scope() as session:
                counts = dict(
                    session.execute(
                        select(Document.status, func.count()).group_by(Document.status)
                    ).all()
                )
            done = sum(counts.get(status, 0) for status in TERMINAL)
            elapsed = round(time.monotonic() - started)
            print(f"  {elapsed // 60:3d} min  {done}/{total} done  {counts}", flush=True)
            if done == total:
                break
        else:
            print(f"Stopped after {max_hours} hours; scoring what is there.", flush=True)
    finally:
        worker.stop.set()
        thread.join(timeout=120)
    return time.monotonic() - started


def elapsed_in_database() -> float:
    """Seconds from the first upload to the last finished agent run."""
    from sqlalchemy import func, select

    from core.db import session_scope
    from core.models import Document, ExtractionRun

    with session_scope() as session:
        start = session.scalar(select(func.min(Document.created_at)))
        end = session.scalar(select(func.max(ExtractionRun.finished_at)))
    return (end - start).total_seconds() if start and end else 0.0


# --- scoring ----------------------------------------------------------------------------


def _text(value: Any) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(value).casefold()).split())


def same(field: str, expected: Any, actual: Any) -> bool:
    """SPEC §12: numbers exact to two decimals, dates exact, text normalized with a fuzzy
    ratio of at least 95."""
    if expected is None or actual is None:
        return expected is None and (actual is None or actual == "")
    if field.endswith(("date",)):
        return str(expected) == str(actual)
    try:
        return round(Decimal(str(expected)), 2) == round(Decimal(str(actual)), 2)
    except InvalidOperation:
        pass
    a, b = _text(expected), _text(actual)
    if field == "governing_law":
        # "India" is right whether stored alone or as "Laws of India".
        return a in b
    return a == b or fuzz.ratio(a, b) >= 95


def _row(session: Any, model: Any, document_id: int) -> Any:
    from sqlalchemy import select

    return session.scalars(
        select(model).where(model.document_id == document_id).order_by(model.id)
    ).first()


def _lines(session: Any, model: Any, parent: str, parent_id: int) -> list[Any]:
    from sqlalchemy import select

    return list(
        session.scalars(
            select(model).where(getattr(model, parent) == parent_id).order_by(model.line_no)
        )
    )


def score_document(session: Any, item: dict[str, Any], document: Any) -> list[tuple[str, bool]]:
    """(field, correct) for every value the document should have produced."""
    from core.models import (
        Contract,
        ContractParty,
        Invoice,
        InvoiceLineItem,
        PurchaseOrder,
        PurchaseOrderItem,
        Receipt,
        Vendor,
    )

    truth, kind = item["truth"], item["doc_type"]
    header_model, header_key = {
        "invoice": (Invoice, "invoice"),
        "receipt": (Receipt, "receipt"),
        "purchase_order": (PurchaseOrder, "purchase_order"),
        "contract": (Contract, "contract"),
    }[kind]
    row = _row(session, header_model, document.id) if document else None
    results = [
        (f"{header_key}.{name}", row is not None and same(name, value, getattr(row, name)))
        for name, value in truth[header_key].items()
    ]

    if "vendor" in truth:
        vendor = session.get(Vendor, row.vendor_id) if row else None
        for name, value in truth["vendor"].items():
            stored = getattr(vendor, name) if vendor else None
            # A vendor matched to an existing one keeps its first spelling; aliases count.
            names = [stored, *(vendor.aliases if vendor and name == "name" else [])]
            results.append((f"vendor.{name}", any(same(name, value, n) for n in names if n)))

    if "line_items" in truth:
        model, parent = (
            (InvoiceLineItem, "invoice_id")
            if kind == "invoice"
            else (PurchaseOrderItem, "purchase_order_id")
        )
        stored_lines = _lines(session, model, parent, row.id) if row else []
        for i, expected in enumerate(truth["line_items"]):
            line = stored_lines[i] if i < len(stored_lines) else None
            for name, value in expected.items():
                results.append(
                    (f"line.{name}", line is not None and same(name, value, getattr(line, name)))
                )

    if "parties" in truth:
        from sqlalchemy import select

        parties = (
            list(session.scalars(select(ContractParty).where(ContractParty.contract_id == row.id)))
            if row
            else []
        )
        for expected in truth["parties"]:
            match = max(
                parties,
                key=lambda p: fuzz.ratio(_text(p.party_name), _text(expected["party_name"])),
                default=None,
            )
            results.append(
                (
                    "party.party_name",
                    bool(match) and same("party_name", expected["party_name"], match.party_name),
                )
            )
            results.append(("party.role", bool(match) and match.role == expected["role"]))
    return results


def score(truth: list[dict[str, Any]], wall_seconds: float, model: str) -> dict[str, Any]:
    from sqlalchemy import func, select

    from core.db import session_scope
    from core.models import Document, ExtractionRun, FieldProvenance, ReviewItem

    fields: list[tuple[str, str, bool, bool]] = []  # (doc type, field, scanned, correct)
    types_right = 0
    duplicates_found = exceptions_found = 0
    per_document = []
    with session_scope() as session:
        documents = {d.original_filename: d for d in session.scalars(select(Document))}
        reviews: dict[int, list[ReviewItem]] = defaultdict(list)
        for review in session.scalars(select(ReviewItem)):
            reviews[review.document_id].append(review)

        for item in truth:
            document = documents.get(item["file"])
            types_right += bool(document and document.doc_type == item["doc_type"])
            entry = {
                "file": item["file"],
                "status": document.status if document else "missing",
                "doc_type": document.doc_type if document else None,
            }
            if item["duplicate_of"]:
                original = documents.get(item["duplicate_of"])
                ids = {d.id for d in (document, original) if d}
                found = any(
                    r.reason == "possible_duplicate" for i in ids for r in reviews.get(i, [])
                )
                duplicates_found += found
                entry["duplicate_flagged"] = found
                per_document.append(entry)
                continue
            if item["bad_totals"] and document:
                found = any(
                    r.details.get("code") in ("TOTAL_MISMATCH", "LINE_ITEMS_MISMATCH")
                    for r in reviews.get(document.id, [])
                )
                exceptions_found += found
                entry["exception_flagged"] = found
            results = (
                score_document(session, item, document)
                if document and document.doc_type == item["doc_type"]
                else score_document(session, item, None)
            )
            fields += [(item["doc_type"], name, item["scanned"], ok) for name, ok in results]
            entry["fields_correct"] = sum(ok for _, ok in results)
            entry["fields_total"] = len(results)
            entry["wrong"] = [name for name, ok in results if not ok]
            per_document.append(entry)

        runs = session.execute(
            select(
                func.count(func.distinct(ExtractionRun.document_id)),
                func.sum(ExtractionRun.duration_ms),
                func.sum(ExtractionRun.cost_usd),
            )
        ).one()
        provenance = session.scalar(select(func.count()).select_from(FieldProvenance)) or 0
        reviewed_fields = session.scalar(
            select(func.count()).select_from(ReviewItem).where(ReviewItem.column_name.is_not(None))
        )
        statuses = Counter(d.status for d in documents.values())
        models = Counter(
            session.scalars(select(ExtractionRun.model).where(ExtractionRun.model.is_not(None)))
        )

    def accuracy(selected: list[bool]) -> dict[str, Any]:
        return {
            "accuracy": round(sum(selected) / len(selected), 4) if selected else None,
            "correct": sum(selected),
            "total": len(selected),
        }

    n = len(truth)
    duplicates = sum(1 for t in truth if t["duplicate_of"])
    exceptions = sum(1 for t in truth if t["bad_totals"])
    return {
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "documents": n,
        "model": models.most_common(1)[0][0] if models else model,
        "field_accuracy": accuracy([ok for *_, ok in fields]),
        "field_accuracy_by_doc_type": {
            kind: accuracy([ok for k, _, _, ok in fields if k == kind])
            for kind in ("invoice", "receipt", "purchase_order", "contract")
        },
        "field_accuracy_by_source": {
            "digital": accuracy([ok for _, _, scan, ok in fields if not scan]),
            "scanned": accuracy([ok for _, _, scan, ok in fields if scan]),
        },
        "field_accuracy_by_field": {
            name: accuracy([ok for _, f, _, ok in fields if f == name])
            for name in sorted({f for _, f, _, _ in fields})
        },
        "doc_type_accuracy": round(types_right / n, 4),
        "duplicate_recall": round(duplicates_found / duplicates, 4) if duplicates else None,
        "duplicates": duplicates,
        "exception_recall": round(exceptions_found / exceptions, 4) if exceptions else None,
        "exceptions": exceptions,
        "review_rate": round(reviewed_fields / provenance, 4) if provenance else None,
        "status": dict(statuses),
        "agent_seconds_per_document": round(float(runs[1] or 0) / 1000 / max(runs[0], 1), 1),
        "wall_seconds_per_document": round(wall_seconds / n, 1),
        "cost_usd_per_document": round(float(runs[2] or 0) / n, 4),
        "cost_usd_total": round(float(runs[2] or 0), 2),
        "per_document": per_document,
    }


def markdown(result: dict[str, Any]) -> str:
    def pct(value: float | None) -> str:
        return "–" if value is None else f"{value:.1%}"

    by_type = result["field_accuracy_by_doc_type"]
    by_source = result["field_accuracy_by_source"]
    rows = [
        ("Field-level accuracy, all fields", pct(result["field_accuracy"]["accuracy"])),
        *(
            (f"… {kind.replace('_', ' ')}s", pct(value["accuracy"]))
            for kind, value in by_type.items()
            if value["total"]
        ),
        ("… digital PDFs", pct(by_source["digital"]["accuracy"])),
        ("… scans (OCR)", pct(by_source["scanned"]["accuracy"])),
        ("Document type accuracy", pct(result["doc_type_accuracy"])),
        (
            f"Duplicate detection recall ({result['duplicates']} planted)",
            pct(result["duplicate_recall"]),
        ),
        (
            f"Bad-total detection recall ({result['exceptions']} planted)",
            pct(result["exception_recall"]),
        ),
        ("Fields sent to review", pct(result["review_rate"])),
        ("Agent time per document", f"{result['agent_seconds_per_document']} s"),
        ("Cost per document (API list price)", f"${result['cost_usd_per_document']:.3f}"),
    ]
    weakest = sorted(
        result["field_accuracy_by_field"].items(), key=lambda item: item[1]["accuracy"]
    )[:5]
    lines = [
        f"Evaluation on {result['documents']} synthetic documents, model `{result['model']}`, "
        f"{result['run_at'][:10]}.",
        "",
        "| Metric | Result |",
        "|---|---|",
        *(f"| {name} | {value} |" for name, value in rows),
        "",
        "Weakest fields: "
        + ", ".join(
            f"`{name}` {pct(value['accuracy'])} ({value['correct']}/{value['total']})"
            for name, value in weakest
        ),
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--n", type=int, default=200)
    parser.add_argument("--model", default="sonnet", help="Claude model alias for the agents")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--max-hours", type=float, default=8)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument(
        "--score-only", action="store_true", help="Score the last run again without reprocessing"
    )
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    isolate(args.model, args.concurrency)
    from core.logging import configure_logging
    from eval.generate_synthetic import generate

    configure_logging("worker")
    folder = ROOT / "eval" / "data" / f"synthetic-{args.n}-{args.seed}"
    if not (folder / "truth.json").exists():
        print(f"Generating {args.n} documents in {folder}", flush=True)
        generate(args.n, folder, args.seed)
    truth = json.loads((folder / "truth.json").read_text(encoding="utf-8"))

    if args.score_only:
        wall = elapsed_in_database()
    else:
        print("Preparing the papertrail_eval database", flush=True)
        reset_database()
        ingest_all(folder, truth)
        print(f"Processing {len(truth)} documents with {args.model}", flush=True)
        wall = process(len(truth), args.max_hours)

    result = score(truth, wall, args.model)
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    (RESULTS / f"{stamp}.json").write_text(
        json.dumps(result, indent=2, default=str), encoding="utf-8"
    )
    summary = markdown(result)
    (RESULTS / f"{stamp}.md").write_text(summary, encoding="utf-8")
    print("\n" + summary)
    print(f"Saved eval/results/{stamp}.json and .md")


if __name__ == "__main__":
    main()
