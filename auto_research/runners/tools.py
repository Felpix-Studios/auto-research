"""Workspace-scoped tools for direct API provider runners."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ToolSecurityError(RuntimeError):
    """Raised when a model-requested tool action violates workspace policy."""


PROTECTED_WRITE_PATHS = {
    ".claude/settings.json",
    ".agents/plugins/marketplace.json",
    ".codex/hooks.json",
    "Bibliography_base.bib",
}

PROTECTED_WRITE_PREFIXES = (
    ".auto_research/plugin/",
)

DEFAULT_ALLOWED_EXECUTABLES = {
    "python",
    "python3",
    "Rscript",
    "quarto",
    "latexmk",
    "bibtex",
    "kpsewhich",
}

SECRET_ENV_NAMES = {
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "IPUMS_API_KEY",
}


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    content: str
    data: dict[str, Any] | None = None

    def as_text(self) -> str:
        payload = {
            "ok": self.ok,
            "content": self.content,
        }
        if self.data is not None:
            payload["data"] = self.data
        return json.dumps(payload, sort_keys=True)


class WorkspaceTools:
    def __init__(
        self,
        workspace: Path,
        *,
        allowed_executables: set[str] | None = None,
        python_path: str | None = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.allowed_executables = set(allowed_executables or DEFAULT_ALLOWED_EXECUTABLES)
        self.python_path = python_path
        if python_path:
            self.allowed_executables.add(Path(python_path).name)

    @property
    def definitions(self) -> list[dict[str, Any]]:
        return [
            _function_schema(
                "list_files",
                "List workspace files matching a glob pattern.",
                {
                    "pattern": {"type": "string"},
                    "root": {"type": "string", "default": "workspace"},
                },
                ["pattern"],
            ),
            _function_schema(
                "read_file",
                "Read a UTF-8 text file from the workspace.",
                {
                    "path": {"type": "string"},
                    "max_chars": {"type": "integer", "default": 12000},
                },
                ["path"],
            ),
            _function_schema(
                "write_file",
                "Write a UTF-8 text file under the workspace.",
                {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "overwrite": {"type": "boolean", "default": False},
                },
                ["path", "content"],
            ),
            _function_schema(
                "replace_in_file",
                "Replace exact text in a workspace file.",
                {
                    "path": {"type": "string"},
                    "old": {"type": "string"},
                    "new": {"type": "string"},
                    "expected_replacements": {"type": "integer", "default": 1},
                },
                ["path", "old", "new"],
            ),
            _function_schema(
                "append_file",
                "Append UTF-8 text to a workspace file.",
                {"path": {"type": "string"}, "content": {"type": "string"}},
                ["path", "content"],
            ),
            _function_schema(
                "web_search",
                "Search the public web and return result titles, URLs, and snippets.",
                {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer", "default": 8},
                },
                ["query"],
            ),
            _function_schema(
                "web_fetch",
                "Fetch text from an HTTPS URL.",
                {
                    "url": {"type": "string"},
                    "max_chars": {"type": "integer", "default": 12000},
                },
                ["url"],
            ),
            _function_schema(
                "download_file",
                "Download a URL to a workspace file.",
                {
                    "url": {"type": "string"},
                    "target_path": {"type": "string"},
                    "max_bytes": {"type": "integer", "default": 20000000},
                },
                ["url", "target_path"],
            ),
            _function_schema(
                "run_command",
                "Run a non-interactive allowed command in the workspace.",
                {
                    "argv": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "timeout_s": {"type": "integer", "default": 120},
                },
                ["argv"],
            ),
        ]

    def run(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        try:
            if name == "list_files":
                return self.list_files(
                    str(arguments.get("pattern") or "**/*"),
                    root=str(arguments.get("root") or "workspace"),
                )
            if name == "read_file":
                return self.read_file(
                    str(arguments.get("path") or ""),
                    max_chars=int(arguments.get("max_chars") or 12000),
                )
            if name == "write_file":
                return self.write_file(
                    str(arguments.get("path") or ""),
                    str(arguments.get("content") or ""),
                    overwrite=bool(arguments.get("overwrite") or False),
                )
            if name == "replace_in_file":
                return self.replace_in_file(
                    str(arguments.get("path") or ""),
                    str(arguments.get("old") or ""),
                    str(arguments.get("new") or ""),
                    expected_replacements=int(arguments.get("expected_replacements") or 1),
                )
            if name == "append_file":
                return self.append_file(
                    str(arguments.get("path") or ""),
                    str(arguments.get("content") or ""),
                )
            if name == "web_fetch":
                return self.web_fetch(
                    str(arguments.get("url") or ""),
                    max_chars=int(arguments.get("max_chars") or 12000),
                )
            if name == "web_search":
                return self.web_search(
                    str(arguments.get("query") or ""),
                    max_results=int(arguments.get("max_results") or 8),
                )
            if name == "download_file":
                return self.download_file(
                    str(arguments.get("url") or ""),
                    str(arguments.get("target_path") or ""),
                    max_bytes=int(arguments.get("max_bytes") or 20_000_000),
                )
            if name == "run_command":
                argv = arguments.get("argv")
                if not isinstance(argv, list):
                    raise ToolSecurityError("argv must be a list")
                return self.run_command(
                    [str(item) for item in argv],
                    timeout_s=int(arguments.get("timeout_s") or 120),
                )
            raise ValueError(f"unknown tool: {name}")
        except Exception as e:
            return ToolResult(ok=False, content=str(e), data={"error_class": type(e).__name__})

    def list_files(self, pattern: str, root: str = "workspace") -> ToolResult:
        root_path = self.workspace if root == "workspace" else self._resolve(root)
        matches = []
        for path in root_path.glob(pattern):
            if path.is_file():
                try:
                    matches.append(path.resolve().relative_to(self.workspace).as_posix())
                except ValueError:
                    continue
        matches = sorted(matches)[:500]
        return ToolResult(True, "\n".join(matches), {"count": len(matches)})

    def read_file(self, path: str, max_chars: int = 12000) -> ToolResult:
        target = self._resolve(path)
        if not target.is_file():
            raise FileNotFoundError(path)
        text = target.read_text(errors="replace")
        truncated = len(text) > max_chars
        return ToolResult(
            True,
            text[:max_chars],
            {"path": self._rel(target), "truncated": truncated, "chars": len(text)},
        )

    def write_file(self, path: str, content: str, *, overwrite: bool = False) -> ToolResult:
        target = self._resolve_writable(path)
        if target.exists() and not overwrite:
            raise FileExistsError(f"{self._rel(target)} exists and overwrite=false")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        return ToolResult(True, f"wrote {self._rel(target)}", {"path": self._rel(target)})

    def replace_in_file(
        self,
        path: str,
        old: str,
        new: str,
        *,
        expected_replacements: int = 1,
    ) -> ToolResult:
        target = self._resolve_writable(path)
        text = target.read_text(errors="replace")
        count = text.count(old)
        if count != expected_replacements:
            raise ValueError(f"expected {expected_replacements} replacements, found {count}")
        target.write_text(text.replace(old, new))
        return ToolResult(True, f"replaced {count} occurrence(s) in {self._rel(target)}")

    def append_file(self, path: str, content: str) -> ToolResult:
        target = self._resolve_writable(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a") as f:
            f.write(content)
        return ToolResult(True, f"appended {self._rel(target)}", {"path": self._rel(target)})

    def web_fetch(self, url: str, max_chars: int = 12000) -> ToolResult:
        if not url.startswith(("https://", "http://")):
            raise ToolSecurityError("web_fetch only supports http(s) URLs")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AutoResearch/0.1"})
            with urllib.request.urlopen(req, timeout=30) as response:
                raw = response.read(max_chars * 4)
        except urllib.error.URLError as e:
            raise RuntimeError(f"fetch failed: {e}") from e
        text = raw.decode("utf-8", errors="replace")
        return ToolResult(True, text[:max_chars], {"url": url, "chars": len(text)})

    def web_search(self, query: str, max_results: int = 8) -> ToolResult:
        if not query.strip():
            raise ValueError("query is required")
        url = "https://duckduckgo.com/html/?q=" + urllib.parse.quote(query)
        req = urllib.request.Request(url, headers={"User-Agent": "AutoResearch/0.1"})
        with urllib.request.urlopen(req, timeout=30) as response:
            html = response.read(250_000).decode("utf-8", errors="replace")
        results: list[dict[str, str]] = []
        for match in re.finditer(
            r'<a rel="nofollow" class="result__a" href="(?P<url>[^"]+)".*?>(?P<title>.*?)</a>',
            html,
            re.DOTALL,
        ):
            raw_url = _html_unescape(match.group("url"))
            title = re.sub(r"<.*?>", "", _html_unescape(match.group("title"))).strip()
            if "uddg=" in raw_url:
                try:
                    parsed = urllib.parse.urlparse(raw_url)
                    qs = urllib.parse.parse_qs(parsed.query)
                    raw_url = qs.get("uddg", [raw_url])[0]
                except Exception:
                    pass
            if title and raw_url:
                results.append({"title": title, "url": raw_url})
            if len(results) >= max(1, max_results):
                break
        return ToolResult(True, json.dumps(results, indent=2), {"count": len(results)})

    def download_file(self, url: str, target_path: str, max_bytes: int = 20_000_000) -> ToolResult:
        target = self._resolve_writable(target_path)
        if not url.startswith(("https://", "http://")):
            raise ToolSecurityError("download_file only supports http(s) URLs")
        req = urllib.request.Request(url, headers={"User-Agent": "AutoResearch/0.1"})
        with urllib.request.urlopen(req, timeout=60) as response:
            raw = response.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ToolSecurityError("download exceeded max_bytes")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return ToolResult(True, f"downloaded {self._rel(target)}", {"bytes": len(raw)})

    def run_command(self, argv: list[str], timeout_s: int = 120) -> ToolResult:
        if not argv:
            raise ToolSecurityError("argv is empty")
        executable = Path(argv[0]).name
        if executable not in self.allowed_executables:
            raise ToolSecurityError(f"command not allowed: {executable}")
        resolved_executable = argv[0]
        if self.python_path and executable in {"python", "python3", Path(self.python_path).name}:
            resolved_executable = self.python_path
        elif "/" not in resolved_executable:
            found = shutil.which(resolved_executable)
            if found:
                resolved_executable = found
        env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV_NAMES}
        proc = subprocess.run(
            [resolved_executable, *argv[1:]],
            cwd=self.workspace,
            env=env,
            text=True,
            capture_output=True,
            timeout=max(1, timeout_s),
            check=False,
        )
        return ToolResult(
            proc.returncode == 0,
            (proc.stdout + proc.stderr)[-12000:],
            {"exit_code": proc.returncode},
        )

    def _resolve(self, path: str) -> Path:
        if not path:
            raise ToolSecurityError("path is required")
        target = (self.workspace / path).resolve()
        try:
            target.relative_to(self.workspace)
        except ValueError as e:
            raise ToolSecurityError(f"path escapes workspace: {path}") from e
        return target

    def _resolve_writable(self, path: str) -> Path:
        target = self._resolve(path)
        rel = self._rel(target)
        if rel in PROTECTED_WRITE_PATHS:
            raise ToolSecurityError(f"protected file cannot be edited by model tool: {rel}")
        if any(rel.startswith(prefix) for prefix in PROTECTED_WRITE_PREFIXES):
            raise ToolSecurityError(f"protected plugin copy cannot be edited by model tool: {rel}")
        return target

    def _rel(self, path: Path) -> str:
        return path.resolve().relative_to(self.workspace).as_posix()


def _function_schema(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
) -> dict[str, Any]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    }


def _html_unescape(value: str) -> str:
    return (
        value.replace("&amp;", "&")
        .replace("&quot;", '"')
        .replace("&#x27;", "'")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
    )
