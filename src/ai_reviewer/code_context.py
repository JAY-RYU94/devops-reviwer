from __future__ import annotations

from dataclasses import replace
from fnmatch import fnmatch
from pathlib import Path
import re
import subprocess
import tempfile
import time

from .policy import ReviewPolicy
from .review import CodeContext, ContextRequest
from .sanitization import SecretMasker


class RepositoryContextError(RuntimeError):
    pass


class RepositoryContextCollector:
    """Collects bounded, read-only snippets from files tracked at one Git revision."""

    max_tracked_files = 100_000
    max_scan_bytes = 512_000
    max_git_output_bytes = 16_000_000
    sensitive_path_patterns = (
        ".env",
        ".env.*",
        "**/.env",
        "**/.env.*",
        "*credential*",
        "**/*credential*",
        "*secret*",
        "**/*secret*",
        "*.pem",
        "**/*.pem",
        "*.key",
        "**/*.key",
        "*.p12",
        "**/*.p12",
        "*.pfx",
        "**/*.pfx",
        "*.jks",
        "**/*.jks",
        "*.tfstate",
        "**/*.tfstate",
        "*.tfstate.*",
        "**/*.tfstate.*",
        ".npmrc",
        "**/.npmrc",
        ".pypirc",
        "**/.pypirc",
        ".netrc",
        "**/.netrc",
        "kubeconfig",
        "**/kubeconfig",
    )

    def __init__(
        self,
        repository_root: str,
        revision: str,
        policy: ReviewPolicy,
        *,
        max_files: int,
        max_file_chars: int,
        git_timeout_seconds: int = 10,
    ):
        self.root = Path(repository_root).resolve()
        if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", revision):
            raise RepositoryContextError("source revision must be a full Git object id")
        self.revision = revision
        self.policy = policy
        self.max_files = max(0, max_files)
        self.max_file_chars = max(0, max_file_chars)
        self.git_timeout_seconds = min(max(git_timeout_seconds, 1), 30)
        self.masker = SecretMasker()
        self._paths: list[str] | None = None
        self._emitted: set[tuple[str, int, int]] = set()
        self._emitted_paths: set[str] = set()

    def _git(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        if not self.root.is_dir():
            raise RepositoryContextError(f"repository root does not exist: {self.root}")
        command = ["git", *args]
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(
                command,
                cwd=self.root,
                stdout=output,
                stderr=errors,
            )
            deadline = time.monotonic() + self.git_timeout_seconds
            while process.poll() is None:
                if output.tell() + errors.tell() > self.max_git_output_bytes:
                    process.kill()
                    process.wait()
                    raise RepositoryContextError("Git context command exceeded the output limit")
                if time.monotonic() >= deadline:
                    process.kill()
                    process.wait()
                    raise RepositoryContextError(
                        f"Git context command exceeded {self.git_timeout_seconds}s"
                    )
                time.sleep(0.02)
            output_size = output.tell()
            error_size = errors.tell()
            output.seek(0)
            stdout = output.read(self.max_git_output_bytes + 1)
            errors.seek(0)
            stderr = errors.read(64_001)
        if output_size + error_size > self.max_git_output_bytes:
            return subprocess.CompletedProcess(
                command,
                1,
                b"",
                b"Git context command exceeded the output limit",
            )
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)

    @staticmethod
    def _safe_tracked_path(path: str) -> bool:
        candidate = Path(path)
        return bool(path) and not candidate.is_absolute() and ".." not in candidate.parts and ".git" not in candidate.parts

    @classmethod
    def _sensitive_tracked_path(cls, path: str) -> bool:
        normalized = path.casefold().lstrip("/")
        return any(fnmatch(normalized, pattern) for pattern in cls.sensitive_path_patterns)

    def _tracked_paths(self) -> list[str]:
        if self._paths is not None:
            return self._paths
        result = self._git("ls-tree", "-rz", "--name-only", self.revision)
        if result.returncode:
            message = result.stderr.decode("utf-8", errors="replace").strip()
            raise RepositoryContextError(message or f"unable to read Git revision {self.revision}")
        paths = result.stdout.decode("utf-8", errors="replace").split("\0")
        self._paths = [
            path
            for path in paths[: self.max_tracked_files]
            if self._safe_tracked_path(path)
            and not self._sensitive_tracked_path(path)
            and self.policy.accepts_context_file(f"/{path}")
        ]
        return self._paths

    def _read_text(self, path: str) -> str | None:
        if path not in self._tracked_paths():
            return None
        object_name = f"{self.revision}:{path}"
        size = self._git("cat-file", "-s", object_name)
        if size.returncode:
            return None
        try:
            if int(size.stdout.strip()) > self.max_scan_bytes:
                return None
        except ValueError:
            return None
        content = self._git("cat-file", "-p", object_name)
        if content.returncode:
            return None
        data = content.stdout
        if b"\0" in data[:8192]:
            return None
        return data.decode("utf-8", errors="replace")

    def _matching_paths(self, query: str) -> list[str]:
        normalized = query.strip().replace("\\", "/").lstrip("/")
        if not normalized or "\0" in normalized or ".." in Path(normalized).parts:
            return []
        wildcard = any(character in normalized for character in "*?[")
        prefix = normalized.rstrip("/") + "/"
        return [
            path
            for path in self._tracked_paths()
            if (fnmatch(path, normalized) if wildcard else path == normalized or path.startswith(prefix))
        ]

    def _symbol_paths(self, query: str) -> list[str]:
        symbol = query.strip()
        if not symbol or len(symbol) > 200 or any(character in symbol for character in "\0\r\n"):
            return []
        result = self._git("grep", "-l", "-I", "-F", "-z", "-e", symbol, self.revision, "--")
        prefix = f"{self.revision}:"
        if result.returncode not in (0, 1):
            return []
        allowed = set(self._tracked_paths())
        paths = []
        for value in result.stdout.decode("utf-8", errors="replace").split("\0"):
            path = value.removeprefix(prefix)
            if path in allowed:
                paths.append(path)
        return paths

    @staticmethod
    def _numbered(lines: list[str], start_line: int) -> str:
        return "\n".join(f"{number:>6} | {line}" for number, line in enumerate(lines, start=start_line))

    def _path_context(self, path: str, reason: str) -> CodeContext | None:
        content = self._read_text(path)
        if content is None:
            return None
        lines = content.splitlines()
        if not lines:
            return None
        numbered = self._numbered(lines, 1)[: self.max_file_chars]
        included_lines = numbered.count("\n") + 1
        return CodeContext(f"/{path}", 1, included_lines, numbered, reason)

    def _symbol_context(self, path: str, query: str, reason: str) -> CodeContext | None:
        content = self._read_text(path)
        if content is None:
            return None
        lines = content.splitlines()
        match = next((index for index, line in enumerate(lines) if query in line), None)
        if match is None:
            return None
        start = max(0, match - 12)
        end = min(len(lines), match + 13)
        snippet = self._numbered(lines[start:end], start + 1)[: self.max_file_chars]
        return CodeContext(f"/{path}", start + 1, end, snippet, reason)

    def collect(self, requests: list[ContextRequest], *, max_chars: int) -> list[CodeContext]:
        if self.max_files == 0 or self.max_file_chars == 0 or max_chars <= 0:
            return []
        collected: list[CodeContext] = []
        used_chars = 0
        for request in requests:
            paths = self._matching_paths(request.query) if request.type == "path" else self._symbol_paths(request.query)
            for path in paths:
                if path not in self._emitted_paths and len(self._emitted_paths) >= self.max_files:
                    break
                item = (
                    self._path_context(path, request.reason)
                    if request.type == "path"
                    else self._symbol_context(path, request.query.strip(), request.reason)
                )
                if item is None:
                    continue
                key = (item.path, item.start_line, item.end_line)
                if key in self._emitted:
                    continue
                remaining = max_chars - used_chars
                overhead = len(item.path) + len(item.reason) + 100
                if remaining <= overhead:
                    return collected
                if len(item.content) + overhead > remaining:
                    item = replace(item, content=item.content[: remaining - overhead])
                item = replace(
                    item,
                    content=self.masker.redact(item.content),
                    reason=self.masker.redact(item.reason),
                )
                collected.append(item)
                self._emitted.add(key)
                self._emitted_paths.add(item.path)
                used_chars += len(item.content) + overhead
                if used_chars >= max_chars:
                    return collected
        return collected
