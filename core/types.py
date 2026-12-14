"""Closed value sets. The database CHECK constraints are generated from these."""

from typing import Literal

DocType = Literal["invoice", "receipt", "purchase_order", "contract", "unknown"]
DocStatus = Literal[
    "queued",
    "parsing",
    "classifying",
    "extracting",
    "validating",
    "stored",
    "needs_review",
    "failed",
]
DocSource = Literal["upload", "inbox"]
JobKind = Literal["process_document", "generate_report"]
JobStatus = Literal["pending", "running", "done", "failed", "retry_wait"]
Stage = Literal["intake", "extract", "validate"]
RunStatus = Literal["running", "succeeded", "failed"]
ProvenanceSource = Literal["agent", "human"]
ReviewReason = Literal[
    "low_confidence",
    "validation_failed",
    "unmatched_quote",
    "possible_duplicate",
    "unknown_doc_type",
]
ReviewStatus = Literal["open", "approved", "corrected", "rejected"]
Severity = Literal["info", "warning", "error"]
Component = Literal[
    "worker", "mcp-docs", "mcp-db", "mcp-reports", "api", "scheduler", "runtime", "web"
]
ReportKind = Literal["xlsx", "docx", "pdf"]
ReportStatus = Literal["pending", "ready", "failed"]
PartyRole = Literal["client", "vendor", "other"]
