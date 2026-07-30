from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol

from .review import CATEGORY_LABELS, Finding, PullRequestContext, ReviewResult, ReviewSummary, review_marker


class CommentTemplate(Protocol):
    def render(self, source_commit: str, review_id: str) -> str: ...


@dataclass(frozen=True)
class SummaryTemplate:
    pr: PullRequestContext
    summary: ReviewSummary

    def render(self, source_commit: str, review_id: str) -> str:
        changes = "\n".join(f"- {item}" for item in self.summary.key_changes) or "- 변경 요약 없음"
        return f"""## AI 리뷰 요약

### PR 정보
- 제목: {self.pr.title or '(제목 없음)'}
- 대상 브랜치: `{self.pr.target_branch}`
- 소스 커밋: `{source_commit[:12]}`

### 변경 요약
{changes}

### 검토 결론
- 위험도: **{self.summary.risk_level.upper()}**
- 판단: {self.summary.overview}
- 권장 조치: {self.summary.recommended_action}

{review_marker('summary', review_id)}"""


@dataclass(frozen=True)
class CategoryTemplate:
    category: str
    findings: list[Finding]

    def render(self, source_commit: str, review_id: str) -> str:
        criteria = {
            "issue": "정확성, 예외 처리, 신뢰성",
            "security": "인증·인가, 입력 검증, 비밀·개인정보 노출",
            "architecture": "책임 분리, 의존성, 확장성·유지보수성",
            "performance": "알고리즘 복잡도, I/O·DB 호출, 자원 사용량",
        }[self.category]
        rows = [f"## AI {CATEGORY_LABELS[self.category]}", f"**검토 기준:** {criteria}", "### 발견 항목"]
        for number, finding in enumerate(self.findings, start=1):
            location = f"`{finding.file}:{finding.line}`" if finding.line else f"`{finding.file}`"
            rows.append(
                f"""#### {number}. [{finding.severity.upper()}] {finding.title}
- 위치: {location}
- 근거: {finding.evidence}
- 영향: {finding.impact}
- 권장 조치: {finding.recommendation}"""
            )
        rows.append(review_marker(self.category, review_id))
        return "\n\n".join(rows)


def finding_stage(finding: Finding) -> str:
    identifier = f"{finding.category}|{finding.file}|{finding.line}|{finding.title}"
    return f"finding-{sha256(identifier.encode()).hexdigest()[:16]}"


@dataclass(frozen=True)
class InlineFindingTemplate:
    finding: Finding

    def render(self, source_commit: str, review_id: str) -> str:
        finding = self.finding
        location = f"`{finding.file}:{finding.line}`" if finding.line else f"`{finding.file}`"
        return f"""## AI {CATEGORY_LABELS[finding.category]}

### 검토 항목
- 심각도: **{finding.severity.upper()}**
- 위치: {location}
- 제목: {finding.title}
- 근거: {finding.evidence}
- 영향: {finding.impact}
- 권장 조치: {finding.recommendation}

{review_marker(finding_stage(finding), review_id)}"""


@dataclass(frozen=True)
class CompletionTemplate:
    blocked: bool = False

    def render(self, source_commit: str, review_id: str) -> str:
        if self.blocked:
            return f"AI 리뷰에서 병합 차단 항목을 확인했습니다.\n\n{review_marker('review-blocked', review_id)}"
        return f"AI 리뷰를 완료했습니다.\n\n{review_marker('review-complete', review_id)}"


class ReviewCommentTemplateFactory:
    """Selects the fixed markdown template for each review comment kind."""

    def create_summary(self, pr: PullRequestContext, summary: ReviewSummary) -> CommentTemplate:
        return SummaryTemplate(pr, summary)

    def create_category(self, category: str, findings: list[Finding]) -> CommentTemplate:
        if category not in CATEGORY_LABELS:
            raise ValueError(f"Unsupported review category: {category}")
        return CategoryTemplate(category, findings)

    def create_completion(self, blocked: bool = False) -> CommentTemplate:
        return CompletionTemplate(blocked)

    def create_inline_finding(self, finding: Finding) -> CommentTemplate:
        return InlineFindingTemplate(finding)


class ReviewCommentBuilder:
    """Builds ordered, template-conformant PR comments from one review result."""

    def __init__(self, factory: ReviewCommentTemplateFactory | None = None):
        self.factory = factory or ReviewCommentTemplateFactory()

    def summary(self, pr: PullRequestContext, result: ReviewResult, source_commit: str, review_id: str) -> str:
        return self.factory.create_summary(pr, result.summary).render(source_commit, review_id)

    def category(self, category: str, findings: list[Finding], source_commit: str, review_id: str) -> str:
        return self.factory.create_category(category, findings).render(source_commit, review_id)

    def completion(self, source_commit: str, review_id: str, *, blocked: bool = False) -> str:
        return self.factory.create_completion(blocked).render(source_commit, review_id)

    def inline_finding(self, finding: Finding, source_commit: str, review_id: str) -> str:
        return self.factory.create_inline_finding(finding).render(source_commit, review_id)
