from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ContextRequestPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    type: Literal["path", "symbol"]
    query: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=500)


class ContextPlanPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requests: list[ContextRequestPayload] = Field(default_factory=list, max_length=20)


class SummaryPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    overview: str = Field(min_length=1, max_length=1000)
    risk_level: Literal["low", "medium", "high", "critical"]
    key_changes: list[str] = Field(max_length=10)
    recommended_action: str = Field(min_length=1, max_length=1000)


class FindingPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    category: Literal["issue", "security", "architecture", "performance"]
    severity: Literal["low", "medium", "high", "critical"]
    file: str = Field(min_length=1, max_length=1000)
    line: int | None = Field(default=None, ge=1)
    title: str = Field(min_length=1, max_length=160)
    evidence: str = Field(min_length=1, max_length=2000)
    impact: str = Field(min_length=1, max_length=1200)
    recommendation: str = Field(min_length=1, max_length=1200)


class ReviewResponsePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: SummaryPayload
    findings: list[FindingPayload] = Field(max_length=100)
