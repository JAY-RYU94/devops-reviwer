from __future__ import annotations

import re
from dataclasses import replace

from .review import CommitContext, Finding, ReviewInput, ReviewResult, ReviewSummary


class SecretMasker:
    """Redacts common credentials before any PR content is sent to the model."""

    patterns = (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
        re.compile(r"\b(?:(?:sk|rk|pk)[-_]|ghp_|github_pat_)[A-Za-z0-9_-]{16,}\b", re.IGNORECASE),
        re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
        re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b", re.IGNORECASE),
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b", re.IGNORECASE),
        re.compile(r"\bAIza[A-Za-z0-9_-]{30,}\b"),
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
        re.compile(r"(?i)\b(?:authorization|proxy-authorization)\s*:\s*(?:bearer|basic)\s+[^\s,'\";]+"),
        re.compile(
            r"""(?ix)
            ["']?
            (?:password|passwd|pwd|api[_-]?key|client[_-]?secret|access[_-]?key|
               account[_-]?key|storage[_-]?key|credential|secret(?:[_-]?key)?|
               access[_-]?token|refresh[_-]?token|token)
            ["']?\s*[:=]\s*["']?[^\s,'";}]+
            """
        ),
        re.compile(r"(?i)\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)s?://[^:\s/@]+:[^@\s/]+@[^\s]+"),
        re.compile(r"(?i)\bhttps?://[^:\s/@]+:[^@\s/]+@[^\s]+"),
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
            ai_user=review_input.ai_user,
        )

    def sanitize_result(self, result: ReviewResult) -> ReviewResult:
        summary = ReviewSummary(
            overview=self.redact(result.summary.overview),
            risk_level=result.summary.risk_level,
            key_changes=[self.redact(change) for change in result.summary.key_changes],
            recommended_action=self.redact(result.summary.recommended_action),
        )
        findings = [
            Finding(
                category=finding.category,
                severity=finding.severity,
                file=finding.file,
                line=finding.line,
                title=self.redact(finding.title),
                evidence=self.redact(finding.evidence),
                impact=self.redact(finding.impact),
                recommendation=self.redact(finding.recommendation),
            )
            for finding in result.findings
        ]
        return ReviewResult(summary, findings)
