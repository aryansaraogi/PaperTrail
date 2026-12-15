"""Shared behaviour of the three MCP servers: structured errors, issue logging and
per-run document scope."""

import functools
import inspect
import json
import os
from collections.abc import Callable
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ContentBlock, TextContent, Tool
from pydantic import ValidationError
from sqlalchemy.orm import Session

from core.issues import log_issue
from core.models import Document
from core.types import Component, Severity

ToolResult = dict[str, Any]
ToolFn = Callable[..., ToolResult]

SCOPE_ENV = "PAPERTRAIL_DOCUMENT_ID"
RUN_ENV = "PAPERTRAIL_RUN_ID"
TOOLS_ENV = "PAPERTRAIL_TOOLS"


class ToolFailure(Exception):
    """An expected failure, reported to the agent as a structured error."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        severity: Severity = "warning",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.severity: Severity = severity
        self.details = details or {}

    def result(self) -> ToolResult:
        return {"ok": False, "error_code": self.code, "message": self.message, **self.details}


def _env_int(name: str) -> int | None:
    value = os.environ.get(name, "")
    return int(value) if value.isdigit() else None


def _allowed_tools() -> set[str]:
    """Tools of the current stage. Empty means no restriction, as outside the pipeline."""
    return {name for name in os.environ.get(TOOLS_ENV, "").split(",") if name}


def current_run_id() -> int | None:
    """The extraction run this server was started for. None outside the pipeline."""
    return _env_int(RUN_ENV)


def require_document(session: Session, document_id: int) -> Document:
    """Load a document, refusing any other than the one this run is about.

    Documents are untrusted input. Without this check, text planted in one document
    could steer the agent into writing to another.
    """
    scope = _env_int(SCOPE_ENV)
    if scope is not None and scope != document_id:
        raise ToolFailure(
            "OUT_OF_SCOPE",
            f"This run may only use document {scope}, not {document_id}",
            severity="error",
        )
    document = session.get(Document, document_id)
    if document is None:
        raise ToolFailure("NOT_FOUND", f"Document {document_id} does not exist")
    return document


def _without_titles(schema: Any) -> Any:
    """Drop Pydantic's generated titles. They repeat the property names, and every agent run
    pays for the tokens."""
    if isinstance(schema, dict):
        return {
            key: _without_titles(value)
            for key, value in schema.items()
            if not (key == "title" and isinstance(value, str))
        }
    return [_without_titles(v) for v in schema] if isinstance(schema, list) else schema


class PaperTrailMCP(FastMCP[Any]):
    """FastMCP whose tools always answer with JSON, including for bad input."""

    def __init__(self, name: str, component: Component, instructions: str) -> None:
        super().__init__(name, instructions=instructions, log_level="WARNING")
        self.component = component

    def register(self, fn: ToolFn) -> ToolFn:
        """Expose `fn` as a tool. Returns the wrapped function, so tests and the fake
        runtime call exactly what the agent calls."""
        signature = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> ToolResult:
            arguments = signature.bind_partial(*args, **kwargs).arguments
            try:
                return {"ok": True, **fn(*args, **kwargs)}
            except ToolFailure as failure:
                self._log(fn.__name__, arguments, failure.severity, failure.code, failure.message)
                return failure.result()
            except Exception as exc:  # noqa: BLE001 (the agent needs an answer, the log the trace)
                self._log(fn.__name__, arguments, "error", "INTERNAL_ERROR", str(exc), exc)
                return {
                    "ok": False,
                    "error_code": "INTERNAL_ERROR",
                    "message": "The tool failed unexpectedly. The failure has been logged.",
                }

        self.add_tool(wrapper, structured_output=False)
        tool = self._tool_manager.get_tool(fn.__name__)
        assert tool is not None
        tool.parameters = _without_titles(tool.parameters)
        return wrapper

    async def list_tools(self) -> list[Tool]:
        """Only the tools this run may use. Claude Code enforces the same list; offering
        less also keeps the agent's context small."""
        allowed = _allowed_tools()
        return [t for t in await super().list_tools() if not allowed or t.name in allowed]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> list[ContentBlock]:
        allowed = _allowed_tools()
        if allowed and name not in allowed:
            return self._refuse(
                name, arguments, "error", "TOOL_NOT_ALLOWED", f"{name} is not part of this stage"
            )
        try:
            result: Any = await super().call_tool(name, arguments)
            return list(result)
        except ToolError as exc:
            cause = exc.__cause__
            if isinstance(cause, ValidationError):
                code = "INVALID_INPUT"
                message = "; ".join(
                    f"{'.'.join(map(str, e['loc']))}: {e['msg']}"
                    for e in cause.errors(include_url=False)[:10]
                )
            else:
                code, message = "TOOL_ERROR", str(exc)
            return self._refuse(name, arguments, "warning", code, message)

    def _refuse(
        self, tool: str, arguments: dict[str, Any], severity: Severity, code: str, message: str
    ) -> list[ContentBlock]:
        self._log(tool, arguments, severity, code, message)
        failure = {"ok": False, "error_code": code, "message": message}
        return [TextContent(type="text", text=json.dumps(failure))]

    def _log(
        self,
        tool: str,
        arguments: dict[str, Any],
        severity: Severity,
        code: str,
        message: str,
        exc: BaseException | None = None,
    ) -> None:
        document_id = arguments.get("document_id", _env_int(SCOPE_ENV))
        log_issue(
            severity,
            self.component,
            code,
            f"{tool}: {message}",
            document_id=document_id if isinstance(document_id, int) else None,
            details={"tool": tool, "arguments": arguments},
            exc=exc,
        )
