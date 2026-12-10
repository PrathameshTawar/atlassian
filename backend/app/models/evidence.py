from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class JiraIssueEvidence(BaseModel):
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
    updated_at: datetime | None = None
    linked_keys: list[str] = Field(default_factory=list)
    from_teamwork_graph: bool = False
    allowed_users: list[str] | None = None
    restricted_project: bool = False


class ConfluenceRunbookEvidence(BaseModel):
    page_id: str
    title: str
    url: str
    updated_at: datetime
    archived: bool = False
    excerpt: str = ""
    from_teamwork_graph: bool = False
    allowed_users: list[str] | None = None


class DeploymentEvidence(BaseModel):
    external_id: str
    display_name: str
    environment: Literal["staging", "production"] = "staging"
    state: Literal["successful", "failed", "in_progress"] = "successful"
    url: str
    updated_at: datetime
    from_teamwork_graph: bool = True


class AIEvalEvidence(BaseModel):
    external_id: str
    title: str
    pass_rate: float
    safety_pass_rate: float = 100.0
    source_type: Literal["confluence_page", "graph_connector"] = "confluence_page"
    url: str
    updated_at: datetime
    from_teamwork_graph: bool = True
    allowed_users: list[str] | None = None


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
