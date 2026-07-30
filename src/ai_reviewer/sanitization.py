from __future__ import annotations

import re
from dataclasses import replace

from .review import CommitContext, ReviewInput


class SecretMasker:
    """Redacts common credentials before any PR content is sent to the model."""

    patterns = (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
        re.compile(r"\b(?:(?:sk|rk|pk)[-_]|ghp_|github_pat_)[A-Za-z0-9_-]{16,}\b", re.IGNORECASE),
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
        re.compile(r"(?i)\b(?:authorization|proxy-authorization)\s*:\s*(?:bearer|basic)\s+[^\s,'\";]+"),
        re.compile(r"(?i)(password|passwd|api[_-]?key|secret|token)\s*([:=])\s*['\"]?[^\s,'\";]+"),
        re.compile(r"(?i)(?:server|host)=[^;\s]+;(?:[^\n]*?)(?:password|pwd)=[^;\s]+"),
    )

    def redact(self, value: str) -> str:
        result = value
        for pattern in self.patterns:
            result = pattern.sub("[REDACTED]", result)
        return result

    def sanitize(self, review_input: ReviewInput) -> ReviewInput:
        pr = review_input.pull_request
        sanitized_pr = replace(
            pr,
            title=self.redact(pr.title),
            description=self.redact(pr.description),
            commits=[CommitContext(commit.commit_id, self.redact(commit.message), commit.author) for commit in pr.commits],
        )
        files = [replace(file, before=self.redact(file.before), after=self.redact(file.after)) for file in review_input.files]
        return ReviewInput(
            sanitized_pr,
            files,
            coding_rules=[self.redact(rule) for rule in review_input.coding_rules],
        )
