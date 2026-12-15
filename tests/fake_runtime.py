"""An AgentRuntime that needs no Claude. It calls the same MCP tool functions an agent
would call, with scripted arguments, so the whole pipeline runs in CI."""

from collections.abc import Callable
from typing import Any

from sqlalchemy import select

from core.db import session_scope
from core.models import ReviewItem
from core.schemas import InvoiceFields, LineItemFields, VendorFields
from mcp_servers import db_server as db
from mcp_servers import docs_server as docs
from worker.runtime import StageResult

Script = Callable[[int], dict[str, Any]]


class FakeRuntime:
    name = "fake"

    def __init__(self, **overrides: Script | StageResult | list[StageResult | Script]) -> None:
        self.scripts: dict[str, Any] = {
            "intake": classify_as("invoice"),
            "extract": extract_invoice(),
            "validate": explain,
        } | overrides
        self.calls: list[str] = []
        self.prompts: list[str] = []
        self.allowed: list[list[str]] = []

    def run_stage(self, stage, prompt, schema_path, allowed_tools, timeout_s, env) -> StageResult:
        assert schema_path.exists()
        self.calls.append(stage)
        self.prompts.append(prompt)
        self.allowed.append(allowed_tools)
        script = self.scripts[stage]
        if isinstance(script, list):
            script = script.pop(0)
        if isinstance(script, StageResult):
            return script
        output = script(int(env["PAPERTRAIL_DOCUMENT_ID"]))
        return StageResult(output=output, session_id="fake", cost_usd=0.01, exit_code=0)


def field(value: Any, quote: str | None = None, confidence: float = 0.98) -> dict[str, Any]:
    return {
        "value": value,
        "source_quote": quote or str(value),
        "page_number": 1,
        "confidence": confidence,
    }


def classify_as(doc_type: str, confidence: float = 0.97) -> Script:
    def script(document_id: int) -> dict[str, Any]:
        assert docs.parse_document(document_id)["ok"]
        assert docs.get_page_text(document_id, 1)["ok"]
        docs.set_document_type(document_id, doc_type, confidence, "Scripted")
        return {"doc_type": doc_type, "confidence": confidence, "notes": ""}

    return script


def extract_invoice(**overrides: dict[str, Any]) -> Script:
    """Extract the invoice from tests/samples.py, with some fields replaced."""

    def script(document_id: int) -> dict[str, Any]:
        vendor = db.upsert_vendor(
            document_id,
            VendorFields.model_validate(
                {"name": field("Sharma Textiles Pvt Ltd"), "gstin": field("27AAPFU0939F1ZV")}
            ),
        )
        fields = {
            "invoice_number": field("ST/2026/0042"),
            "invoice_date": field("2026-11-05", "05 Nov 2026"),
            "due_date": field("2026-12-05", "05 Dec 2026"),
            "subtotal": field("15000.00", "15,000.00"),
            "tax_amount": field("2700.00", "2,700.00"),
            "total_amount": field("17700.00", "17,700.00"),
        } | overrides
        invoice = db.create_invoice(
            document_id, vendor["vendor_id"], InvoiceFields.model_validate(fields)
        )
        if not invoice["ok"]:
            return {"records_created": [], "fields_flagged": 0, "notes": invoice["message"]}
        rows = [
            ("Cotton fabric roll", 10, "1,250.00", "12,500.00"),
            ("Polyester thread box", 5, "500.00", "2,500.00"),
        ]
        db.add_invoice_line_items(
            invoice["row_id"],
            [
                LineItemFields.model_validate(
                    {
                        "description": field(name),
                        "quantity": field(quantity),
                        "unit_price": field(price),
                        "amount": field(amount),
                    }
                )
                for name, quantity, price, amount in rows
            ],
        )
        return {
            "records_created": [{"table": "invoices", "row_id": invoice["row_id"]}],
            "fields_flagged": len(invoice["fields_flagged"]),
            "notes": "",
        }

    return script


def explain(document_id: int) -> dict[str, Any]:
    with session_scope() as session:
        ids = session.scalars(
            select(ReviewItem.id).where(
                ReviewItem.document_id == document_id, ReviewItem.reason != "low_confidence"
            )
        ).all()
    return {
        "confirmed": [{"review_id": i, "explanation": "Printed like this"} for i in ids],
        "flagged": [],
        "final_status": "needs_review",
    }
