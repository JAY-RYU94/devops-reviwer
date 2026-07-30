from __future__ import annotations

from fnmatch import fnmatch
from hashlib import sha256
import json
import os
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .review import CATEGORIES, ChangedFile, Finding

DEFAULT_CONTEXT_INCLUDE_PATHS = [
    "**/*.py",
    "**/*.js",
    "**/*.jsx",
    "**/*.ts",
    "**/*.tsx",
    "**/*.java",
    "**/*.go",
    "**/*.cs",
    "**/*.rb",
    "**/*.php",
    "**/*.rs",
    "**/*.kt",
    "**/*.kts",
    "**/*.swift",
    "**/*.scala",
    "**/*.sh",
    "**/*.bash",
    "**/*.zsh",
    "**/*.sql",
    "**/*.proto",
    "**/*.graphql",
    "**/*.gql",
    "**/*.xml",
    "**/*.gradle",
    "**/Dockerfile",
    "**/Makefile",
    "**/pyproject.toml",
    "**/package.json",
    "**/Cargo.toml",
    "**/go.mod",
    "**/pom.xml",
    "**/requirements*.txt",
]


class ReviewPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exclude_paths: list[str] = Field(default_factory=list, max_length=200)
    enabled_categories: list[str] = Field(default_factory=lambda: list(CATEGORIES), max_length=len(CATEGORIES))
    blocking_severities: list[str] = Field(default_factory=list, max_length=4)
    coding_rules: list[str] = Field(default_factory=list, max_length=50)
    context_include_paths: list[str] = Field(default_factory=lambda: list(DEFAULT_CONTEXT_INCLUDE_PATHS), max_length=200)

    @field_validator("exclude_paths", "context_include_paths")
    @classmethod
    def bounded_path_patterns(cls, values: list[str]) -> list[str]:
        if any(not value or len(value) > 500 for value in values):
            raise ValueError("path patterns must contain 1-500 characters")
        return values

    @field_validator("coding_rules")
    @classmethod
    def bounded_coding_rules(cls, values: list[str]) -> list[str]:
        if any(not value or len(value) > 1_000 for value in values):
            raise ValueError("coding rules must contain 1-1000 characters")
        if sum(len(value) for value in values) > 10_000:
            raise ValueError("coding rules exceed the 10000 character total limit")
        return values

    @field_validator("enabled_categories")
    @classmethod
    def valid_categories(cls, values: list[str]) -> list[str]:
        invalid = set(values) - set(CATEGORIES)
        if invalid:
            raise ValueError(f"unknown review categories: {sorted(invalid)}")
        return values

    @field_validator("blocking_severities")
    @classmethod
    def valid_severities(cls, values: list[str]) -> list[str]:
        invalid = set(values) - {"low", "medium", "high", "critical"}
        if invalid:
            raise ValueError(f"unknown severities: {sorted(invalid)}")
        return values

    @classmethod
    def load(cls, path: str) -> "ReviewPolicy":
        file = Path(path)
        if not file.exists():
            return cls()
        with file.open(encoding="utf-8") as stream:
            return cls.from_yaml(stream.read())

    @classmethod
    def from_yaml(cls, content: str | None) -> "ReviewPolicy":
        return cls.model_validate(yaml.safe_load(content) or {})

    @staticmethod
    def repository_path(path: str, repository_root: str) -> str:
        root = Path(os.path.abspath(repository_root))
        file = Path(path)
        resolved = Path(os.path.abspath(file if file.is_absolute() else root / file))
        try:
            relative = resolved.relative_to(root)
        except ValueError as error:
            raise ValueError("REVIEW_POLICY_PATH must be inside REPOSITORY_ROOT") from error
        return f"/{relative.as_posix()}"

    def fingerprint(self) -> str:
        serialized = json.dumps(self.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return sha256(serialized.encode()).hexdigest()[:20]

    def accepts_file(self, path: str) -> bool:
        normalized = path.lstrip("/")

        def matches(pattern: str) -> bool:
            candidates = (pattern, pattern.removeprefix("**/"))
            return any(fnmatch(normalized, candidate) or fnmatch(path, candidate) for candidate in candidates)

        return not any(matches(pattern) for pattern in self.exclude_paths)

    def accepts_context_file(self, path: str) -> bool:
        normalized = path.lstrip("/")

        def matches(pattern: str) -> bool:
            candidates = (pattern, pattern.removeprefix("**/"))
            return any(fnmatch(normalized, candidate) or fnmatch(path, candidate) for candidate in candidates)

        return self.accepts_file(path) and any(matches(pattern) for pattern in self.context_include_paths)

    def filter_files(self, files: list[ChangedFile]) -> list[ChangedFile]:
        return [file for file in files if self.accepts_file(file.path)]

    def filter_findings(self, findings: list[Finding]) -> list[Finding]:
        return [finding for finding in findings if finding.category in self.enabled_categories]
