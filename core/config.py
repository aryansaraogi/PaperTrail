"""Application settings, read from the environment and then `.env`."""

import os
import re
import shutil
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    database_url: str = "postgresql+psycopg://papertrail_app:papertrail@127.0.0.1:5432/papertrail"
    database_url_readonly: str = (
        "postgresql+psycopg://papertrail_reader:reader@127.0.0.1:5432/papertrail"
    )
    storage_dir: Path = Path("./storage")
    inbox_dir: Path = Path("./inbox")
    api_port: int = 8010

    agent_runtime: str = "claude_code"
    claude_bin: str = "claude"
    claude_model: str = ""
    claude_timeout_s: int = 600

    worker_concurrency: int = 2
    review_confidence_threshold: float = 0.85
    always_llm_validate: bool = False
    default_currency: str = "INR"
    max_upload_mb: int = 25

    tesseract_cmd: str = ""
    poppler_path: str = ""

    @field_validator("storage_dir", "inbox_dir")
    @classmethod
    def _resolve_against_repo(cls, value: Path) -> Path:
        # MCP servers and `claude -p` run from other directories, so a relative
        # path has to mean "relative to the repo", not to the current directory.
        return value if value.is_absolute() else (REPO_ROOT / value).resolve()

    @property
    def originals_dir(self) -> Path:
        return self.storage_dir / "originals"

    @property
    def page_images_dir(self) -> Path:
        return self.storage_dir / "pages"

    @property
    def reports_dir(self) -> Path:
        return self.storage_dir / "reports"

    def ensure_dirs(self) -> None:
        for path in (self.originals_dir, self.page_images_dir, self.reports_dir, self.inbox_dir):
            path.mkdir(parents=True, exist_ok=True)

    def resolve_claude(self) -> str | None:
        """Path to the Claude Code CLI, or None if it is not installed."""
        found = shutil.which(self.claude_bin)
        if found and found.lower().endswith((".cmd", ".bat", ".ps1")):
            # npm's Windows shim runs through cmd.exe, which mangles JSON arguments.
            native = Path(found).parent / "node_modules/@anthropic-ai/claude-code/bin/claude.exe"
            found = str(native) if native.exists() else None
        if found or self.claude_bin != "claude":
            return found
        # The VS Code extension bundles the same CLI. Take the newest installed version.
        versions = [
            (tuple(int(n) for n in re.findall(r"\d+", path.parents[2].name)[:3]), str(path))
            for path in (Path.home() / ".vscode" / "extensions").glob(
                "anthropic.claude-code-*/resources/native-binary/claude*"
            )
            if path.name in ("claude", "claude.exe")
        ]
        return max(versions)[1] if versions else None

    def resolve_tesseract(self) -> str | None:
        """Path to the tesseract binary, or None if it is not installed."""
        if self.tesseract_cmd:
            return self.tesseract_cmd
        if found := shutil.which("tesseract"):
            return found
        for base in (os.environ.get("PROGRAMFILES"), os.environ.get("LOCALAPPDATA")):
            if base:
                candidate = Path(base) / "Tesseract-OCR" / "tesseract.exe"
                if candidate.exists():
                    return str(candidate)
        return None

    def resolve_poppler(self) -> str:
        """Directory holding pdftoppm, or "" to let pdf2image search PATH."""
        if self.poppler_path:
            return self.poppler_path
        if found := shutil.which("pdftoppm"):
            return str(Path(found).parent)
        local = os.environ.get("LOCALAPPDATA")
        if local:
            packages = Path(local) / "Microsoft" / "WinGet" / "Packages"
            for exe in sorted(packages.glob("*Poppler*/*/Library/bin/pdftoppm.exe"), reverse=True):
                return str(exe.parent)
        return ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
