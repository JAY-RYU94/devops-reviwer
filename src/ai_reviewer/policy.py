from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .review import CATEGORIES, ChangedFile, Finding


class ReviewPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exclude_paths: list[str] = Field(default_factory=list)
    enabled_categories: list[str] = Field(default_factory=lambda: list(CATEGORIES))
    blocking_severities: list[str] = Field(default_factory=list)
    coding_rules: list[str] = Field(default_factory=list)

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
            return cls.model_validate(yaml.safe_load(stream) or {})

    def accepts_file(self, path: str) -> bool:
        normalized = path.lstrip("/")
        def matches(pattern: str) -> bool:
            candidates = (pattern, pattern.removeprefix("**/"))
            return any(fnmatch(normalized, candidate) or fnmatch(path, candidate) for candidate in candidates)

        return not any(matches(pattern) for pattern in self.exclude_paths)

    def filter_files(self, files: list[ChangedFile]) -> list[ChangedFile]:
        return [file for file in files if self.accepts_file(file.path)]

    def filter_findings(self, findings: list[Finding]) -> list[Finding]:
        return [finding for finding in findings if finding.category in self.enabled_categories]
