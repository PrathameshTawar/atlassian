from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

VerdictBadge = Literal["GO", "RISKY", "NO-GO"]


class EvidenceCheckRow(BaseModel):
    check: str
    status: Literal["PASS", "WARN", "FAIL", "MISSING"]
    detail: str
    cited_label: str
    cited_url: str | None = None


class FollowUpAction(BaseModel):
    blocker_id: str
    title: str
    owner: str
    owner_account_id: str | None = None
    priority: str = "High"
    created_issue_key: str | None = None
    created_issue_url: str | None = None
    reused_existing: bool = False


class VerdictNarrative(BaseModel):
    """Schema requested from Gemini structured output."""

    executive_summary: str = Field(max_length=280)
    blocker_reasons: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)


class ReleaseGateVerdict(BaseModel):
    audit_id: str
    release_key: str
    verdict: VerdictBadge
    waived_no_go: bool = False
    waiver_reason: str | None = None
    waiver_author: str | None = None
    headline: str
    executive_summary: str
    checks: list[EvidenceCheckRow] = Field(default_factory=list)
    follow_up_actions: list[FollowUpAction] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    model_name: str
    evaluated_at: str
    latency_ms: int = 0
    adf_comment: dict = Field(default_factory=dict)
