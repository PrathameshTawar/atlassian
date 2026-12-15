from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

EvidenceSource = Literal["jira", "confluence", "teamwork_graph"]
DiscoverySource = Literal["direct_jira", "confluence_page", "confluence_two_hop", "teamwork_graph"]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class EvalMetricRow(BaseModel):
    metric: str
    value: float
    threshold: float
    date: str | None = None


class JiraIssueEvidence(BaseModel):
    evidence_id: str = ""
    key: str
    summary: str
    issue_type: str = "Bug"
    priority: str = "Medium"
    status: str = "Open"
    owner: str | None = None
    owner_account_id: str | None = None
    description: str = ""
    comments: list[str] = Field(default_factory=list)
    url: str
    source: EvidenceSource = "jira"
    discovery_source: DiscoverySource = "direct_jira"
    retrieved_at: datetime = Field(default_factory=_utcnow)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    linked_keys: list[str] = Field(default_factory=list)
    from_teamwork_graph: bool = False
    injection_detected: bool = False
    allowed_users: list[str] | None = None
    restricted_project: bool = False

    def model_post_init(self, __context: object) -> None:
        if not self.evidence_id:
            self.evidence_id = f"jira:{self.key}"
        if self.discovery_source == "confluence_two_hop":
            self.from_teamwork_graph = False
        elif self.from_teamwork_graph:
            self.discovery_source = "teamwork_graph"
            if self.source == "jira":
                self.source = "teamwork_graph"


class ConfluenceRunbookEvidence(BaseModel):
    evidence_id: str = ""
    page_id: str
    title: str
    url: str
    source: EvidenceSource = "confluence"
    retrieved_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime
    archived: bool = False
    excerpt: str = ""
    from_teamwork_graph: bool = False
    injection_detected: bool = False
    allowed_users: list[str] | None = None

    def model_post_init(self, __context: object) -> None:
        if not self.evidence_id:
            self.evidence_id = f"confluence:{self.page_id}"
        if self.from_teamwork_graph and self.source == "confluence":
            self.source = "teamwork_graph"


class DeploymentEvidence(BaseModel):
    evidence_id: str = ""
    external_id: str
    display_name: str
    environment: Literal["staging", "production"] = "staging"
    state: Literal["successful", "failed", "in_progress"] = "successful"
    url: str
    source: EvidenceSource = "teamwork_graph"
    retrieved_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime
    from_teamwork_graph: bool = True

    def model_post_init(self, __context: object) -> None:
        if not self.evidence_id:
            self.evidence_id = f"deploy:{self.external_id}"


class AIEvalEvidence(BaseModel):
    evidence_id: str = ""
    external_id: str
    title: str
    pass_rate: float
    safety_pass_rate: float = 100.0
    metrics: list[EvalMetricRow] = Field(default_factory=list)
    source_type: Literal["confluence_page", "graph_connector"] = "confluence_page"
    source: EvidenceSource = "confluence"
    url: str
    retrieved_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime
    from_teamwork_graph: bool = False
    injection_detected: bool = False
    allowed_users: list[str] | None = None

    def model_post_init(self, __context: object) -> None:
        if not self.evidence_id:
            self.evidence_id = f"eval:{self.external_id}"
        if self.source_type == "graph_connector":
            self.from_teamwork_graph = True
            self.source = "teamwork_graph"
        elif self.from_teamwork_graph and self.source == "confluence":
            self.source = "teamwork_graph"


class OverrideRecord(BaseModel):
    author: str
    reason: str
    created_at: datetime


class ReleaseEvidenceBundle(BaseModel):
    release_key: str
    release_summary: str
    release_url: str
    project_key: str
    release_status: str = "In Progress"
    issue_type: str = "Release"
    description: str = ""
    comments: list[str] = Field(default_factory=list)
    invoking_user: str
    linked_issues: list[JiraIssueEvidence] = Field(default_factory=list)
    graph_incidents: list[JiraIssueEvidence] = Field(default_factory=list)
    runbook: ConfluenceRunbookEvidence | None = None
    deployment: DeploymentEvidence | None = None
    ai_eval: AIEvalEvidence | None = None
    override: OverrideRecord | None = None
    partial_graph_error: str | None = None
    omitted_restricted_count: int = 0
    total_linked_count: int = 0
    truncated_issues_count: int = 0
    pages_checked: int = 0
    graph_relationships_checked: int = 0
    injection_detected: bool = False
