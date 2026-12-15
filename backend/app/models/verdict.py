from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.models.evidence import DiscoverySource

VerdictBadge = Literal["GO", "RISKY", "NO-GO", "INSUFFICIENT EVIDENCE"]
ConfidenceLevel = Literal["high", "medium", "low"]


class CitedReason(BaseModel):
    evidence_id: str
    summary: str
    cited_label: str
    cited_url: str
    found_via_graph: bool = False
    discovery_source: DiscoverySource = "direct_jira"
    is_context_only: bool = False


class EvidenceCheckRow(BaseModel):
    check: str
    status: Literal["PASS", "WARN", "FAIL", "MISSING"]
    detail: str
    cited_label: str
    cited_url: str | None = None
    found_via_graph: bool = False
    discovery_source: DiscoverySource = "direct_jira"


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
    """Schema requested from Gemini structured output (explains retrieved evidence only)."""

    executive_summary: str = Field(max_length=280)
    what_would_change: list[str] = Field(default_factory=list)


class ReleaseGateVerdict(BaseModel):
    audit_id: str
    release_key: str
    verdict: VerdictBadge
    confidence: ConfidenceLevel
    waived_no_go: bool = False
    waiver_reason: str | None = None
    waiver_author: str | None = None
    previous_verdict: VerdictBadge | None = None
    change_note: str | None = None
    headline: str
    executive_summary: str
    reasons: list[CitedReason] = Field(default_factory=list, max_length=5)
    what_would_change: list[str] = Field(default_factory=list)
    checks: list[EvidenceCheckRow] = Field(default_factory=list)
    follow_up_actions: list[FollowUpAction] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    retrieved_evidence_ids: list[str] = Field(default_factory=list)
    checked_counts: dict[str, int] = Field(default_factory=dict)
    trust_note: str = ""
    slack_copy_line: str = ""
    rules_version: str = "rules v1.0"
    model_name: str = "deterministic-policy-v1"
    evaluated_at: str = ""
    latency_ms: int = 0
    markdown_summary: str = ""
    adf_comment: dict = Field(default_factory=dict)
