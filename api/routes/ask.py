"""Answer questions in plain English through the `ask` agent stage."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.deps import DbSession
from api.scheduler import queue_report
from core.issues import log_issue
from core.sqlsafe import SqlFailed, SqlRejected, run_select
from core.types import ReportKind
from mcp_servers.common import ToolFailure
from mcp_servers.reports_server import CUSTOM_TABLE
from worker.runtime import AgentRuntime, ClaudeCodeRuntime
from worker.stages import stage_spec

router = APIRouter(prefix="/ask", tags=["ask"])

ASK_TIMEOUT_S = 180

_FAILURES = {
    "CLAUDE_NOT_INSTALLED": (503, "Claude Code was not found. Install it, or set CLAUDE_BIN"),
    "CLAUDE_AUTH": (
        503,
        "Claude Code is not logged in. Run `claude` once in a terminal and sign in",
    ),
    "RATE_LIMITED": (429, "Claude is at its usage limit. Try again later"),
    "CLAUDE_TIMEOUT": (504, "This took too long. Try a simpler question"),
}


class Question(BaseModel):
    question: Annotated[str, Field(min_length=3, max_length=1000)]


class Export(BaseModel):
    title: Annotated[str, Field(min_length=1, max_length=200)]
    sql: str
    kind: ReportKind


def get_runtime() -> AgentRuntime:
    runtime = ClaudeCodeRuntime()
    runtime.prepare()
    return runtime


@router.post("")
def ask(body: Question, runtime: Annotated[AgentRuntime, Depends(get_runtime)]) -> dict[str, Any]:
    spec = stage_spec("ask")
    result = runtime.run_stage(
        "ask", body.question, spec.schema_path, spec.allowed_tools, ASK_TIMEOUT_S, {}
    )
    if result.output is None:
        code = result.error_code or "CLAUDE_EXIT_NONZERO"
        log_issue(
            "warning" if code == "RATE_LIMITED" else "error",
            "runtime",
            code,
            f"ask: {result.error_message}",
            details={
                "question": body.question,
                "exit_code": result.exit_code,
                "stderr": result.stderr_tail,
            },
        )
        status, message = _FAILURES.get(code, (502, "Claude could not answer this question"))
        raise HTTPException(status, message)

    # The agent reports the query, not the numbers: the rows shown always come straight
    # from the database, through the same checks as the agent's own query.
    sql = result.output["sql"]
    try:
        rows = run_select(sql)
    except (SqlRejected, SqlFailed) as exc:
        problem = "SQL_REJECTED" if isinstance(exc, SqlRejected) else "SQL_ERROR"
        details = {"question": body.question, "sql": sql}
        log_issue("warning", "api", problem, f"ask: {exc}", details=details)
        raise HTTPException(502, "Claude's answer did not contain a usable query") from exc
    return {
        "question": body.question,
        "sql": sql,
        "explanation": result.output["explanation"],
        **rows,
    }


@router.post("/export", status_code=202)
def export(session: DbSession, body: Export) -> dict[str, Any]:
    params = {"title": body.title, "sql": body.sql}
    try:
        report = queue_report(session, CUSTOM_TABLE, body.kind, params)
    except ToolFailure as exc:
        raise HTTPException(422, exc.message) from exc
    return {"report_id": report.id}
