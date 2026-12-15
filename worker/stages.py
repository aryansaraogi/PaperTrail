"""What each agent stage may do: its prompt, output schema and tools (least privilege)."""

from dataclasses import dataclass
from pathlib import Path

from core.config import REPO_ROOT

RUNTIME_DIR = REPO_ROOT / "runtime"

_READ_PAGES = ("docs.get_page_text", "docs.search_document")
_VENDOR = ("db.find_vendor", "db.upsert_vendor", "db.flag_for_review")

_EXTRACT_WRITES = {
    "invoice": ("db.create_invoice", "db.add_invoice_line_items"),
    "receipt": ("db.create_receipt",),
    "purchase_order": ("db.create_purchase_order", "db.add_purchase_order_items"),
    "contract": ("db.create_contract", "db.add_contract_parties"),
}

_TOOLS = {
    "intake": (
        "docs.get_document_info",
        "docs.parse_document",
        "docs.get_page_text",
        "docs.set_document_type",
    ),
    "validate": (
        "db.get_record",
        "db.query_database",
        "db.flag_for_review",
        *_READ_PAGES,
    ),
    "ask": ("db.get_schema", "db.query_database"),
}


@dataclass(frozen=True)
class StageSpec:
    name: str
    tools: tuple[str, ...]

    @property
    def schema_path(self) -> Path:
        return RUNTIME_DIR / "schemas" / f"{self.name}.json"

    @property
    def allowed_tools(self) -> list[str]:
        """Names as Claude Code knows them, e.g. mcp__papertrail-db__get_schema."""
        return ["mcp__papertrail-{}__{}".format(*tool.split(".")) for tool in self.tools]


def stage_spec(stage: str, doc_type: str | None = None) -> StageSpec:
    if stage == "extract":
        # Narrower than the stage as a whole: a receipt run cannot create invoices.
        assert doc_type is not None
        return StageSpec(stage, (*_READ_PAGES, *_VENDOR, *_EXTRACT_WRITES[doc_type]))
    return StageSpec(stage, _TOOLS[stage])
