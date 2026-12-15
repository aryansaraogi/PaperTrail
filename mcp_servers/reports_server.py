"""papertrail-reports: Excel, Word and PDF reports. `python -m mcp_servers.reports_server`"""

import re
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError
from sqlalchemy.orm import Session

from core.config import get_settings
from core.db import session_scope
from core.events import publish
from core.issues import log_issue
from core.logging import configure_logging
from core.models import Report
from core.render import RENDERERS, Column, Kind, ReportContent, TableBlock
from core.sqlsafe import SqlFailed, SqlRejected, check_select, run_select
from core.types import ReportKind
from mcp_servers.common import PaperTrailMCP, ToolFailure, ToolResult
from mcp_servers.reports_templates import TEMPLATES

mcp = PaperTrailMCP(
    "papertrail-reports",
    "mcp-reports",
    "Create report files from the PaperTrail database.",
)

CUSTOM_TABLE = "custom_table"
MAX_REPORT_ROWS = 5000
TemplateName = Literal[
    "invoice_register",
    "vendor_spend",
    "duplicates_and_exceptions",
    "monthly_summary",
    "contracts_expiring",
]


def _explain(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, e['loc'])) or 'params'}: {e['msg'].removeprefix('Value error, ')}"
        for e in error.errors()
    )


def check_request(template: str, kind: str, params: dict[str, Any]) -> None:
    """Raise ToolFailure if this report cannot be made, before anything is stored."""
    if template == CUSTOM_TABLE:
        try:
            check_select(params.get("sql", ""))
        except SqlRejected as exc:
            raise ToolFailure("SQL_REJECTED", str(exc)) from exc
        return
    definition = TEMPLATES.get(template)
    if definition is None:
        raise ToolFailure("UNKNOWN_TEMPLATE", f"There is no report template called {template}")
    if kind not in definition.kinds:
        raise ToolFailure(
            "UNSUPPORTED_KIND", f"{definition.title} is available as {', '.join(definition.kinds)}"
        )
    try:
        definition.params.model_validate(params)
    except ValidationError as exc:
        raise ToolFailure("INVALID_INPUT", _explain(exc)) from exc


def report_title(report: Report) -> str:
    if report.template == CUSTOM_TABLE:
        return str(report.params.get("title", "Report"))
    template = TEMPLATES.get(report.template)
    return template.title if template else report.template


def build_content(template: str, params: dict[str, Any]) -> ReportContent:
    if template != CUSTOM_TABLE:
        definition = TEMPLATES[template]
        return definition.build(definition.params.model_validate(params))
    try:
        result = run_select(params["sql"], MAX_REPORT_ROWS)
    except SqlRejected as exc:
        raise ToolFailure("SQL_REJECTED", str(exc)) from exc
    except SqlFailed as exc:
        raise ToolFailure("SQL_ERROR", str(exc)) from exc
    note = f", first {MAX_REPORT_ROWS:,} rows" if result["truncated"] else ""
    columns = [
        Column(name.replace("_", " ").capitalize(), _guess_kind(name, i, result["rows"]))
        for i, name in enumerate(result["columns"])
    ]
    return ReportContent(
        params["title"],
        f"{result['row_count']:,} rows{note}",
        tables=[TableBlock(columns, result["rows"], empty="The query returned no rows.")],
    )


def _guess_kind(name: str, index: int, rows: list[list[Any]]) -> Kind:
    values = [row[index] for row in rows if row[index] is not None]
    if not values or not all(
        isinstance(v, int | float) and not isinstance(v, bool) for v in values
    ):
        return "text"
    is_money = re.search(r"amount|total|spend|price|value|subtotal|tax|sum|avg|average", name)
    counted = re.search(r"count|quantity|number|rate|percent|share", name)
    return "money" if is_money and not counted else "number"


def fulfil(report_id: int) -> Report:
    """Create the file for a stored report request and settle its status."""
    with session_scope() as session:
        report = session.get_one(Report, report_id)
        template, kind, params = report.template, report.kind, report.params
    try:
        content = build_content(template, params)
        folder = get_settings().reports_dir
        folder.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "-", content.title.lower()).strip("-")[:60] or "report"
        path = folder / f"{slug}-{datetime.now():%Y%m%d}-{report_id}.{kind}"
        RENDERERS[kind](content, path)
    except Exception as exc:
        with session_scope() as session:
            report = session.get_one(Report, report_id)
            known = isinstance(exc, ToolFailure)
            report.status = "failed"
            report.error = str(exc) if known else "The report could not be created"
            _announce(session, report)
        raise
    with session_scope() as session:
        report = session.get_one(Report, report_id)
        report.status, report.file_path, report.error = "ready", f"reports/{path.name}", None
        _announce(session, report)
        return report


def _announce(session: Session, report: Report) -> None:
    session.flush()
    publish(
        session,
        "report.ready",
        {"report_id": report.id, "status": report.status, "title": report_title(report)[:200]},
    )


def _create(template: str, kind: ReportKind, params: dict[str, Any]) -> ToolResult:
    check_request(template, kind, params)
    with session_scope() as session:
        report = Report(template=template, kind=kind, params=params)
        session.add(report)
        session.flush()
        report_id = report.id
    report = fulfil(report_id)
    return {"report_id": report.id, "path": str(get_settings().storage_dir / str(report.file_path))}


# --- tools ------------------------------------------------------------------------------


@mcp.register
def list_report_templates() -> ToolResult:
    """List the predefined reports with their parameters and available file kinds."""
    return {
        "templates": [
            {
                "name": t.name,
                "title": t.title,
                "description": t.description,
                "kinds": list(t.kinds),
                "params": t.params.model_json_schema().get("properties", {}),
            }
            for t in TEMPLATES.values()
        ]
    }


@mcp.register
def generate_report(
    template: TemplateName,
    kind: ReportKind,
    params: Annotated[
        dict[str, Any], Field(description="Parameters as given by list_report_templates")
    ],
) -> ToolResult:
    """Create a predefined report as an Excel, Word or PDF file. Returns report_id and path."""
    return _create(template, kind, params)


@mcp.register
def generate_custom_table_report(
    title: Annotated[str, Field(min_length=1, max_length=200)],
    sql: Annotated[str, Field(description="One read-only PostgreSQL SELECT statement")],
    kind: ReportKind,
) -> ToolResult:
    """Save the result of a SELECT as a file. The same rules apply as for query_database, with
    up to 5000 rows. Returns report_id and path."""
    return _create(CUSTOM_TABLE, kind, {"title": title, "sql": sql})


def run_report_job(report_id: int, job_id: int) -> None:
    """Entry point for the worker. A failed report is settled here, not retried: the same
    query and layout would fail the same way."""
    try:
        fulfil(report_id)
    except ToolFailure as exc:
        log_issue("warning", "mcp-reports", exc.code, exc.message, job_id=job_id)
    except Exception as exc:  # noqa: BLE001 (logged with its trace)
        log_issue("error", "mcp-reports", "REPORT_FAILED", str(exc), job_id=job_id, exc=exc)


if __name__ == "__main__":
    configure_logging("mcp-reports")
    mcp.run("stdio")
