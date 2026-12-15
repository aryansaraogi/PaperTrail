"""Run an agent stage. `ClaudeCodeRuntime` shells out to headless Claude Code."""

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from core.config import REPO_ROOT, get_settings
from worker.stages import RUNTIME_DIR

ErrorCode = Literal[
    "CLAUDE_NOT_INSTALLED",
    "CLAUDE_AUTH",
    "RATE_LIMITED",
    "CLAUDE_TIMEOUT",
    "CLAUDE_EXIT_NONZERO",
    "NO_STRUCTURED_OUTPUT",
]

_AUTH = re.compile(r"not logged in|/login\b|invalid api key|oauth token|authentication", re.I)
_LIMIT = re.compile(
    r"rate.?limit|usage limit|limit reached|hit your\b.*\blimit|out of (extra )?usage|overloaded",
    re.I,
)

# Set by a surrounding Claude Code session. Inherited, they tie the child to that session.
_SESSION_VARS = (
    "CLAUDECODE",
    "CLAUDE_PID",
    "CLAUDE_EFFORT",
    "CLAUDE_CODE_CHILD_NOTES_DIR",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_MESSAGING_SOCKET",
    "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_SESSION_ID",
)


@dataclass
class StageResult:
    """Outcome of one agent run. `output` is set exactly when `error_code` is not."""

    output: dict[str, Any] | None = None
    error_code: ErrorCode | None = None
    error_message: str = ""
    session_id: str | None = None
    cost_usd: float | None = None
    duration_ms: int = 0
    exit_code: int | None = None
    model: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    stderr_tail: str = ""


class AgentRuntime(Protocol):
    name: str

    def run_stage(
        self,
        stage: str,
        prompt: str,
        schema_path: Path,
        allowed_tools: list[str],
        timeout_s: int,
        env: dict[str, str],
    ) -> StageResult: ...


def write_mcp_config(path: Path) -> None:
    """Generate the MCP server list, so paths and database URLs always match this machine.

    The ${...} entries are filled in by Claude Code from the environment of each run.
    """
    settings = get_settings()
    env = {
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONUTF8": "1",
        "DATABASE_URL": settings.database_url,
        "DATABASE_URL_READONLY": settings.database_url_readonly,
        "STORAGE_DIR": str(settings.storage_dir),
        "PAPERTRAIL_DOCUMENT_ID": "${PAPERTRAIL_DOCUMENT_ID:-}",
        "PAPERTRAIL_RUN_ID": "${PAPERTRAIL_RUN_ID:-}",
        "PAPERTRAIL_TOOLS": "${PAPERTRAIL_TOOLS:-}",
    }
    servers = {
        f"papertrail-{name}": {
            "command": sys.executable,
            "args": ["-m", f"mcp_servers.{name}_server"],
            "env": env,
        }
        for name in ("docs", "db", "reports")
    }
    path.write_text(json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8")


class ClaudeCodeRuntime:
    name = "claude_code"

    def __init__(self, command: list[str] | None = None, mcp_config: Path | None = None) -> None:
        self._command = command
        self._mcp_config = mcp_config or RUNTIME_DIR / "mcp-servers.json"

    def prepare(self) -> None:
        write_mcp_config(self._mcp_config)

    def command(self) -> list[str] | None:
        if self._command:
            return self._command
        path = get_settings().resolve_claude()
        return [path] if path else None

    def run_stage(
        self,
        stage: str,
        prompt: str,
        schema_path: Path,
        allowed_tools: list[str],
        timeout_s: int,
        env: dict[str, str],
    ) -> StageResult:
        tool_names = ",".join(tool.rsplit("__", 1)[-1] for tool in allowed_tools)
        result = self._run(
            [
                "--mcp-config",
                self._stage_config(allowed_tools),
                "--append-system-prompt-file",
                str(RUNTIME_DIR / "prompts" / f"{stage}.md"),
                "--allowedTools",
                ",".join(allowed_tools),
                "--json-schema",
                json.dumps(json.loads(schema_path.read_text(encoding="utf-8"))),
            ],
            prompt,
            timeout_s,
            env | {"PAPERTRAIL_TOOLS": tool_names},
        )
        if result.error_code is None and result.output is None:
            result.error_code = "NO_STRUCTURED_OUTPUT"
            result.error_message = "Claude finished without returning the required result"
        return result

    def _stage_config(self, allowed_tools: list[str]) -> str:
        """A config with only the servers this stage needs, written once per combination."""
        names = sorted({tool.split("__")[1] for tool in allowed_tools})
        servers = json.loads(self._mcp_config.read_text(encoding="utf-8"))["mcpServers"]
        content = json.dumps({"mcpServers": {name: servers[name] for name in names}})
        suffix = "-".join(name.removeprefix("papertrail-") for name in names)
        path = self._mcp_config.with_name(f"{self._mcp_config.stem}.{suffix}.json")
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            path.write_text(content, encoding="utf-8")
        return str(path)

    def ping(self) -> StageResult:
        """Smallest possible run, to check that Claude answers at all."""
        return self._run([], "Reply with OK", 120, {})

    def version(self) -> str | None:
        """The CLI version, or None if it is not installed or does not start."""
        done = self._simple(["--version"])
        return done.stdout.strip() if done and done.returncode == 0 else None

    def logged_in(self) -> bool:
        """Ask the CLI about its login. Makes no model call."""
        done = self._simple(["auth", "status"])
        return done is not None and done.returncode == 0

    def _simple(self, args: list[str]) -> subprocess.CompletedProcess[str] | None:
        command = self.command()
        if command is None:
            return None
        try:
            return subprocess.run(
                [*command, *args],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                timeout=60,
                env=_environment({}),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None

    def _run(
        self, args: list[str], prompt: str, timeout_s: int, env: dict[str, str]
    ) -> StageResult:
        command = self.command()
        if command is None:
            return _not_installed()
        model = get_settings().claude_model
        full = [
            *command,
            "-p",
            "--output-format",
            "json",
            "--permission-prompts",
            "none",
            # Nothing from the user's own setup may reach the agent: no built-in tools, no
            # settings, hooks or plugins, and no MCP servers other than ours.
            "--tools",
            "",
            "--setting-sources",
            "",
            "--strict-mcp-config",
            "--no-session-persistence",
            *(["--model", model] if model else []),
            *args,
        ]
        started = time.monotonic()
        try:
            process = subprocess.Popen(
                full,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=RUNTIME_DIR,
                env=_environment(env),
                encoding="utf-8",
                errors="replace",
                start_new_session=os.name != "nt",
            )
        except FileNotFoundError:
            return _not_installed()
        try:
            # The prompt goes through stdin: no length limit and no quoting issues.
            stdout, stderr = process.communicate(prompt, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_tree(process)
            return StageResult(
                error_code="CLAUDE_TIMEOUT",
                error_message=f"Claude did not finish within {timeout_s} seconds",
                duration_ms=_elapsed_ms(started),
            )
        except BaseException:
            _kill_tree(process)
            raise
        result = interpret(process.returncode, stdout, stderr)
        result.duration_ms = _elapsed_ms(started)
        return result


def interpret(exit_code: int, stdout: str, stderr: str) -> StageResult:
    """Turn the CLI's JSON result into a StageResult, naming the kind of failure."""
    try:
        payload = json.loads(stdout)
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    result = StageResult(
        session_id=payload.get("session_id"),
        cost_usd=payload.get("total_cost_usd"),
        exit_code=exit_code,
        model=_main_model(payload.get("modelUsage") or {}),
        raw=payload or {"stdout": stdout[-4000:]},
        stderr_tail=stderr[-4000:],
    )
    if exit_code == 0 and not payload.get("is_error"):
        output = payload.get("structured_output")
        result.output = output if isinstance(output, dict) else None
        return result

    status = payload.get("api_error_status")
    text = str(payload.get("result") or "") or stderr.strip() or stdout.strip()
    result.error_message = text[:500] or f"Claude exited with code {exit_code}"
    if status in (429, 529) or (status is None and _LIMIT.search(text)):
        result.error_code = "RATE_LIMITED"
    elif status in (401, 403) or (status is None and _AUTH.search(text)):
        result.error_code = "CLAUDE_AUTH"
    else:
        result.error_code = "CLAUDE_EXIT_NONZERO"
    return result


def _main_model(usage: dict[str, dict[str, Any]]) -> str | None:
    """The model that did the work. Claude Code also lists small helper calls to others."""
    return max(usage, key=lambda name: usage[name].get("costUSD") or 0, default=None)


def _not_installed() -> StageResult:
    return StageResult(
        error_code="CLAUDE_NOT_INSTALLED",
        error_message="Claude Code was not found. Install it, or set CLAUDE_BIN in .env",
    )


def _environment(extra: dict[str, str]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in _SESSION_VARS}
    return env | {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"} | extra


def _elapsed_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def _kill_tree(process: subprocess.Popen[str]) -> None:
    """Stop Claude together with the MCP servers it started."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, check=False
        )
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.communicate(timeout=10)
