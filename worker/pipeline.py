"""Process one document: intake, extract, validate, finalize."""

from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from core.config import get_settings
from core.db import session_scope
from core.documents import clear_provenance
from core.events import set_document_status
from core.issues import log_issue
from core.logging import get_logger
from core.models import (
    Contract,
    Document,
    ExtractionRun,
    Invoice,
    PurchaseOrder,
    Receipt,
    ReviewItem,
)
from core.review import open_review_count, settle_status
from core.validation import ValidationResult, open_review_for, validate_document
from mcp_servers.docs_server import parse_document
from worker.runtime import AgentRuntime, StageResult
from worker.stages import stage_spec

log = get_logger()

MIN_TYPE_CONFIDENCE = 0.6
RECORD_MODELS: dict[str, type[Invoice | Receipt | PurchaseOrder | Contract]] = {
    "invoice": Invoice,
    "receipt": Receipt,
    "purchase_order": PurchaseOrder,
    "contract": Contract,
}


class StageFailed(Exception):
    """An agent stage could not complete. The worker decides about retrying."""

    def __init__(self, stage: str, result: StageResult) -> None:
        super().__init__(result.error_message)
        self.stage = stage
        self.result = result
        self.code = result.error_code or "CLAUDE_EXIT_NONZERO"


class DocumentUnreadable(Exception):
    """The file itself is the problem, so retrying cannot help."""


class Pipeline:
    def __init__(self, runtime: AgentRuntime) -> None:
        self.runtime = runtime

    def process(self, document_id: int, job_id: int | None, doc_type: str | None = None) -> None:
        """Run the whole pipeline. Starting over is always safe: earlier results of this
        document are cleared first."""
        with session_scope() as session:
            document = session.get(Document, document_id)
            if document is None:
                return
            clear_results(session, document_id)
            document.doc_type, document.doc_type_confidence = doc_type, None
            set_document_status(session, document, "parsing")

        # Parsed here, before any agent runs: a damaged file costs no tokens, and slow OCR
        # does not count against the agent's time limit. The agent's own call is then instant.
        parsed = parse_document(document_id)
        if not parsed["ok"]:
            raise DocumentUnreadable(parsed["message"])

        doc_type = doc_type or self._classify(document_id, job_id)
        if doc_type is None:
            return
        self._extract(document_id, job_id, doc_type)
        self._validate(document_id, job_id, doc_type)
        finalize(document_id)

    def _classify(self, document_id: int, job_id: int | None) -> str | None:
        prompt = f"Classify document {document_id}."
        for attempt in (1, 2):
            output = self._run_agent("intake", document_id, job_id, prompt)
            with session_scope() as session:
                document = session.get_one(Document, document_id)
                if document.doc_type is None:
                    # The agent answered but skipped the tool. Its answer is just as good.
                    document.doc_type = output["doc_type"]
                    document.doc_type_confidence = output["confidence"]
                    session.flush()
                    session.refresh(document)
                confidence = float(document.doc_type_confidence or 0)
                if document.doc_type != "unknown" and confidence >= MIN_TYPE_CONFIDENCE:
                    return document.doc_type
                if attempt == 1:
                    document.doc_type, document.doc_type_confidence = None, None
            if attempt == 1:
                _retrying("intake", document_id, job_id, "The document type was unclear")
        with session_scope() as session:
            document = session.get_one(Document, document_id)
            session.add(
                ReviewItem(
                    document_id=document_id,
                    reason="unknown_doc_type",
                    proposed_value=document.doc_type,
                    details={
                        "message": "Choose what kind of document this is, or dismiss it",
                        "confidence": float(document.doc_type_confidence or 0),
                        "notes": output.get("notes", ""),
                    },
                )
            )
            set_document_status(session, document, "needs_review")
        return None

    def _extract(self, document_id: int, job_id: int | None, doc_type: str) -> None:
        with session_scope() as session:
            document = session.get_one(Document, document_id)
            page_count = document.page_count
            set_document_status(session, document, "extracting")
        kind = doc_type.replace("_", " ")
        prompt = (
            f"Extract the {kind} in document {document_id}. It has {page_count} page(s). "
            f"The default currency is {get_settings().default_currency}."
        )
        model = RECORD_MODELS[doc_type]
        for attempt in (1, 2):
            self._run_agent("extract", document_id, job_id, prompt, doc_type)
            with session_scope() as session:
                stored = session.scalar(
                    select(func.count()).select_from(model).where(model.document_id == document_id)
                )
                if stored or open_review_count(session, document_id):
                    return
            if attempt == 1:
                # Nothing stored and nothing flagged: the agent most likely never got to work,
                # for instance because an MCP server was still starting on a busy machine.
                _retrying("extract", document_id, job_id, "Nothing was stored or flagged")
        with session_scope() as session:
            session.add(
                ReviewItem(
                    document_id=document_id,
                    reason="validation_failed",
                    details={
                        "code": "NOTHING_EXTRACTED",
                        "message": f"No {kind} was stored for this document",
                    },
                )
            )

    def _validate(self, document_id: int, job_id: int | None, doc_type: str) -> None:
        with session_scope() as session:
            set_document_status(session, session.get_one(Document, document_id), "validating")
            failed = [r for r in validate_document(session, document_id) if not r.passed]
            items = [(open_review_for(document_id, result), result) for result in failed]
            session.add_all(item for item, _ in items)
            session.flush()
            problems = [(item.id, result) for item, result in items]
        for result in failed:
            log_issue(
                "warning",
                "worker",
                result.code,
                result.message,
                document_id=document_id,
                job_id=job_id,
                details=result.details,
            )
        if not problems and not get_settings().always_llm_validate:
            return
        prompt = _validation_prompt(document_id, problems)
        _attach_explanations(
            document_id, self._run_agent("validate", document_id, job_id, prompt, doc_type)
        )

    def _run_agent(
        self,
        stage: str,
        document_id: int,
        job_id: int | None,
        prompt: str,
        doc_type: str | None = None,
    ) -> dict[str, Any]:
        """Run a stage, once more if it returns no structured output."""
        result = self._run_once(stage, document_id, job_id, prompt, doc_type)
        if result.error_code == "NO_STRUCTURED_OUTPUT":
            if stage == "extract":
                with session_scope() as session:
                    clear_results(session, document_id)
            result = self._run_once(stage, document_id, job_id, prompt, doc_type)
        if result.output is None:
            raise StageFailed(stage, result)
        return result.output

    def _run_once(
        self, stage: str, document_id: int, job_id: int | None, prompt: str, doc_type: str | None
    ) -> StageResult:
        spec = stage_spec(stage, doc_type)
        with session_scope() as session:
            run = ExtractionRun(document_id=document_id, stage=stage, runtime=self.runtime.name)
            session.add(run)
            session.flush()
            run_id = run.id
        result = StageResult(error_code="CLAUDE_EXIT_NONZERO", error_message="Interrupted")
        try:
            result = self.runtime.run_stage(
                stage,
                prompt,
                spec.schema_path,
                spec.allowed_tools,
                get_settings().claude_timeout_s,
                {"PAPERTRAIL_DOCUMENT_ID": str(document_id), "PAPERTRAIL_RUN_ID": str(run_id)},
            )
        finally:
            with session_scope() as session:
                session.execute(
                    update(ExtractionRun)
                    .where(ExtractionRun.id == run_id)
                    .values(
                        finished_at=func.clock_timestamp(),
                        duration_ms=result.duration_ms,
                        cost_usd=result.cost_usd,
                        session_id=result.session_id,
                        exit_code=result.exit_code,
                        model=result.model,
                        status="succeeded" if result.error_code is None else "failed",
                        raw_output=result.raw or None,
                    )
                )
        log.info(
            "stage_finished",
            stage=stage,
            document_id=document_id,
            job_id=job_id,
            run_id=run_id,
            error=result.error_code,
            duration_ms=result.duration_ms,
        )
        if result.error_code is not None:
            log_issue(
                "warning" if result.error_code == "RATE_LIMITED" else "error",
                "runtime",
                result.error_code,
                f"{stage}: {result.error_message}",
                document_id=document_id,
                job_id=job_id,
                details={
                    "stage": stage,
                    "run_id": run_id,
                    "exit_code": result.exit_code,
                    "result": result.raw.get("result"),
                    "stderr": result.stderr_tail,
                },
            )
        return result


def _retrying(stage: str, document_id: int, job_id: int | None, reason: str) -> None:
    log_issue(
        "info",
        "worker",
        "STAGE_RETRY",
        f"{stage}: {reason}. Trying once more",
        document_id=document_id,
        job_id=job_id,
    )


def clear_results(session: Session, document_id: int) -> None:
    """Remove what earlier runs stored for a document."""
    for model in RECORD_MODELS.values():
        session.execute(delete(model).where(model.document_id == document_id))
    clear_provenance(session, document_id)
    session.execute(delete(ReviewItem).where(ReviewItem.document_id == document_id))


def finalize(document_id: int) -> str:
    with session_scope() as session:
        return settle_status(session, session.get_one(Document, document_id))


def _validation_prompt(document_id: int, problems: list[tuple[int, ValidationResult]]) -> str:
    if problems:
        lines = [f"Document {document_id}. Automatic checks found these problems:"]
        for review_id, result in problems:
            target = result.target
            where = f" ({target.table} row {target.row_id})" if target else ""
            lines.append(f"- review_id {review_id}{where}: {result.code}: {result.message}")
        return "\n".join(lines)

    lines = [
        f"Document {document_id} passed the automatic checks. Compare its stored records with "
        "the pages and flag any value that differs:"
    ]
    with session_scope() as session:
        for model in RECORD_MODELS.values():
            for row_id in session.scalars(select(model.id).where(model.document_id == document_id)):
                lines.append(f"- {model.__tablename__} row {row_id}")
    return "\n".join(lines)


def _attach_explanations(document_id: int, output: dict[str, Any]) -> None:
    """Add the agent's findings to the review items. Only a person closes an item: text in
    the document could otherwise talk the agent into waving a problem through."""
    findings = [("document", f) for f in output.get("confirmed", [])]
    findings += [("extraction", f) for f in output.get("flagged", [])]
    with session_scope() as session:
        for source, finding in findings:
            review_id = finding.get("review_id")
            item = session.get(ReviewItem, review_id) if review_id else None
            if item is not None and item.document_id == document_id:
                item.details = item.details | {
                    "explanation": finding["explanation"],
                    "likely_source": source,
                }
