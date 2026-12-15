import json
import sys
import time
from pathlib import Path

import pytest

from core.config import Settings, get_settings
from mcp_servers import db_server, docs_server
from worker.runtime import ClaudeCodeRuntime
from worker.stages import RUNTIME_DIR, stage_spec

FAKE = [sys.executable, str(Path(__file__).parent / "fake_claude.py")]


@pytest.fixture
def runtime(tmp_path) -> ClaudeCodeRuntime:
    runtime = ClaudeCodeRuntime(FAKE, tmp_path / "mcp-servers.json")
    runtime.prepare()
    return runtime


def run(runtime, stage="intake", timeout_s=60):
    spec = stage_spec(stage, "invoice")
    return runtime.run_stage(
        stage,
        "Read document 7 – ₹",
        spec.schema_path,
        spec.allowed_tools,
        timeout_s,
        {"PAPERTRAIL_DOCUMENT_ID": "7", "PAPERTRAIL_RUN_ID": "3"},
    )


def test_successful_run(runtime, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    result = run(runtime)
    assert result.error_code is None
    assert result.output["prompt"] == "Read document 7 – ₹"
    assert (result.session_id, result.cost_usd, result.model) == (
        "session-1",
        0.0125,
        "claude-test-1",
    )
    assert result.output["document"] == "7"
    assert result.output["nested"] is False
    assert Path(result.output["cwd"]) == RUNTIME_DIR


def test_agent_gets_only_its_own_tools_and_servers(runtime):
    args = run(runtime).output["args"]
    option = lambda name: args[args.index(name) + 1]  # noqa: E731
    assert option("--tools") == ""
    assert option("--setting-sources") == ""
    assert "--strict-mcp-config" in args
    assert option("--allowedTools").split(",") == [
        "mcp__papertrail-docs__get_document_info",
        "mcp__papertrail-docs__parse_document",
        "mcp__papertrail-docs__get_page_text",
        "mcp__papertrail-docs__set_document_type",
    ]
    servers = json.loads(Path(option("--mcp-config")).read_text())["mcpServers"]
    assert list(servers) == ["papertrail-docs"]
    assert json.loads(option("--json-schema"))["required"]


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("auth", "CLAUDE_AUTH"),
        ("rate_status", "RATE_LIMITED"),
        ("rate_text", "RATE_LIMITED"),
        ("bad_model", "CLAUDE_EXIT_NONZERO"),
        ("crash", "CLAUDE_EXIT_NONZERO"),
        # Mentions a rate limit and a login, but the run itself succeeded.
        ("no_output", "NO_STRUCTURED_OUTPUT"),
    ],
)
def test_failures_are_told_apart(runtime, monkeypatch, mode, code):
    monkeypatch.setenv("FAKE_CLAUDE", mode)
    result = run(runtime)
    assert result.error_code == code
    assert result.output is None
    assert result.error_message


def test_timeout_kills_the_process(runtime, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE", "hang")
    started = time.monotonic()
    assert run(runtime, timeout_s=2).error_code == "CLAUDE_TIMEOUT"
    assert time.monotonic() - started < 20


def test_missing_binary(tmp_path, monkeypatch):
    monkeypatch.setattr(Settings, "resolve_claude", lambda self: None)
    runtime = ClaudeCodeRuntime(mcp_config=tmp_path / "mcp-servers.json")
    runtime.prepare()
    assert run(runtime).error_code == "CLAUDE_NOT_INSTALLED"
    assert runtime.version() is None


def test_login_check(runtime, monkeypatch):
    assert runtime.version() == "2.1.346 (Claude Code)"
    assert runtime.logged_in()
    monkeypatch.setenv("FAKE_CLAUDE", "auth")
    assert not runtime.logged_in()


def test_generated_config_points_at_this_database(runtime, tmp_path):
    servers = json.loads((tmp_path / "mcp-servers.json").read_text())["mcpServers"]
    assert set(servers) == {"papertrail-docs", "papertrail-db", "papertrail-reports"}
    env = servers["papertrail-db"]["env"]
    assert env["DATABASE_URL"] == get_settings().database_url
    assert env["PAPERTRAIL_DOCUMENT_ID"] == "${PAPERTRAIL_DOCUMENT_ID:-}"


@pytest.mark.parametrize("doc_type", ["invoice", "receipt", "purchase_order", "contract"])
async def test_every_allowed_tool_exists(doc_type):
    existing = {
        f"mcp__papertrail-{name}__{tool.name}"
        for name, server in (("docs", docs_server), ("db", db_server))
        for tool in await server.mcp.list_tools()
    }
    for stage in ("intake", "extract", "validate", "ask"):
        assert set(stage_spec(stage, doc_type).allowed_tools) <= existing


async def test_server_offers_and_runs_only_stage_tools(session, monkeypatch):
    monkeypatch.setenv("PAPERTRAIL_TOOLS", "get_schema,query_database")
    assert {t.name for t in await db_server.mcp.list_tools()} == {"get_schema", "query_database"}
    content = await db_server.mcp.call_tool(
        "mark_document_status", {"document_id": 1, "status": "stored", "note": ""}
    )
    assert json.loads(content[0].text)["error_code"] == "TOOL_NOT_ALLOWED"
