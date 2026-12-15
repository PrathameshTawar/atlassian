from __future__ import annotations

import json
import logging
import re
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import HTTPException, status
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.clients.confluence_parser import (
    extract_jira_keys_from_confluence_storage,
    parse_confluence_eval_table,
)
from app.config import Settings
from app.models.evidence import (
    AIEvalEvidence,
    ConfluenceRunbookEvidence,
    DeploymentEvidence,
    JiraIssueEvidence,
    OverrideRecord,
    ReleaseEvidenceBundle,
)
from app.models.verdict import FollowUpAction
from app.security.fit_auth import FITContext
from app.security.sanitizer import sanitize_external_url, sanitize_untrusted_text

logger = logging.getLogger("release_gate.atlassian")

ProgressCallback = Callable[[str], Awaitable[None]]

RESOLVED_STATUSES = {"done", "closed", "resolved", "completed", "mitigated"}
CONFLUENCE_PAGE_ID_RE = re.compile(r"/pages/(\d+)")


class TransientUpstreamError(Exception):
    """Raised on 429/5xx upstream errors eligible for exponential backoff."""


def _user_has_access(allowed_users: list[str] | None, invoking_user: str) -> bool:
    if allowed_users is None:
        return True
    return invoking_user in allowed_users


class AtlassianProvider(ABC):
    """Abstraction over Jira, Confluence, and Teamwork Graph access."""

    @abstractmethod
    async def fetch_release_bundle(
        self,
        issue_key: str,
        invoking_user: str,
        fit_ctx: FITContext | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> ReleaseEvidenceBundle:
        ...

    @abstractmethod
    async def post_verdict_comment(
        self,
        issue_key: str,
        adf_doc: dict[str, Any],
        fit_ctx: FITContext | None = None,
    ) -> str:
        ...

    @abstractmethod
    async def create_follow_up_issue(
        self,
        release_key: str,
        project_key: str,
        action: FollowUpAction,
        fit_ctx: FITContext | None = None,
    ) -> tuple[str, str]:
        ...


class FixtureAtlassianProvider(AtlassianProvider):
    """Local fixture-backed provider supporting Confluence eval tables, graph incidents, and strict ACL checks."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._scenarios: dict[str, dict[str, Any]] = {}
        self._posted_comments: dict[str, list[dict[str, Any]]] = {}
        self._created_issues: dict[str, dict[str, Any]] = {}
        self._issue_counter = 900
        self.reload_fixtures()

    def reload_fixtures(self) -> None:
        path = Path(self._settings.fixtures_path)
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[2] / path
        if not path.exists():
            self._scenarios = {}
            return
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        self._scenarios = dict(data.get("releases", {}))

    def seed_demo_data(self) -> list[str]:
        self.reload_fixtures()
        self._posted_comments.clear()
        self._created_issues.clear()
        return list(self._scenarios.keys())

    def resolve_blocker(self, release_key: str, blocker_key: str) -> bool:
        scenario = self._scenarios.get(release_key)
        if not scenario:
            return False
        changed = False
        for collection in ("linked_issues", "graph_incidents"):
            for issue in scenario.get(collection, []):
                if issue.get("key") == blocker_key:
                    issue["status"] = "Done"
                    changed = True
        return changed

    def update_ai_eval(self, release_key: str, pass_rate: float, safety_pass_rate: float = 100.0) -> bool:
        scenario = self._scenarios.get(release_key)
        if not scenario or not scenario.get("ai_eval"):
            return False
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        now_iso = datetime.now(timezone.utc).isoformat()
        scenario["ai_eval"]["pass_rate"] = pass_rate
        scenario["ai_eval"]["safety_pass_rate"] = safety_pass_rate
        scenario["ai_eval"]["updated_at"] = now_iso
        if "table_html" in scenario["ai_eval"]:
            scenario["ai_eval"]["table_html"] = (
                "<table><tr><th>metric</th><th>value</th><th>threshold</th><th>date</th></tr>"
                f"<tr><td>eval_pass_rate</td><td>{pass_rate}</td><td>85</td><td>{today_str}</td></tr>"
                f"<tr><td>safety_pass_rate</td><td>{safety_pass_rate}</td><td>100</td><td>{today_str}</td></tr></table>"
            )
        return True

    def get_posted_comments(self, issue_key: str) -> list[dict[str, Any]]:
        return list(self._posted_comments.get(issue_key, []))

    def _parse_issues(
        self,
        raw_items: list[dict[str, Any]],
        invoking_user: str,
        visited_keys: set[str],
        *,
        from_graph: bool = False,
    ) -> tuple[list[JiraIssueEvidence], int, bool]:
        visible: list[JiraIssueEvidence] = []
        omitted = 0
        injection = False

        for raw_issue in raw_items:
            child_key = str(raw_issue.get("key", ""))
            if not child_key or child_key in visited_keys:
                continue
            visited_keys.add(child_key)

            if raw_issue.get("deleted"):
                continue

            if not _user_has_access(raw_issue.get("allowed_users"), invoking_user) or (
                raw_issue.get("restricted_project")
                and invoking_user not in (raw_issue.get("allowed_users") or [])
            ):
                omitted += 1
                continue

            summary_san = sanitize_untrusted_text(raw_issue.get("summary", ""), max_chars=240)
            body_san = sanitize_untrusted_text(
                raw_issue.get("description", ""), max_chars=self._settings.max_description_chars
            )
            injection = injection or summary_san.injection_detected or body_san.injection_detected

            child_comments: list[str] = []
            for rc in raw_issue.get("comments", []):
                rc_san = sanitize_untrusted_text(rc, max_chars=400)
                injection = injection or rc_san.injection_detected
                child_comments.append(rc_san.text)

            safe_url = (
                sanitize_external_url(raw_issue.get("url"))
                or f"https://demo.atlassian.net/browse/{child_key}"
            )
            filtered_links = [lk for lk in raw_issue.get("linked_keys", []) if lk not in visited_keys]

            created_at = (
                datetime.fromisoformat(raw_issue["created_at"])
                if raw_issue.get("created_at")
                else None
            )
            updated_at = (
                datetime.fromisoformat(raw_issue["updated_at"])
                if raw_issue.get("updated_at")
                else None
            )

            visible.append(
                JiraIssueEvidence(
                    key=child_key,
                    summary=summary_san.text,
                    issue_type=str(raw_issue.get("issue_type", "Bug")),
                    priority=str(raw_issue.get("priority", "Medium")),
                    status=str(raw_issue.get("status", "Open")),
                    owner=raw_issue.get("owner"),
                    owner_account_id=raw_issue.get("owner_account_id"),
                    description=body_san.text,
                    comments=child_comments,
                    url=safe_url,
                    created_at=created_at,
                    updated_at=updated_at,
                    linked_keys=filtered_links,
                    discovery_source=str(
                        raw_issue.get(
                            "discovery_source",
                            "teamwork_graph"
                            if raw_issue.get("from_teamwork_graph", from_graph)
                            else "direct_jira",
                        )
                    ),  # type: ignore[arg-type]
                    from_teamwork_graph=bool(raw_issue.get("from_teamwork_graph", from_graph)),
                    allowed_users=raw_issue.get("allowed_users"),
                    restricted_project=bool(raw_issue.get("restricted_project", False)),
                )
            )
        return visible, omitted, injection

    async def fetch_release_bundle(
        self,
        issue_key: str,
        invoking_user: str,
        fit_ctx: FITContext | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> ReleaseEvidenceBundle:
        if on_progress is not None:
            await on_progress(f"Reading release & linked Jira work items for {issue_key}...")
        scenario = self._scenarios.get(issue_key)
        if not scenario or not _user_has_access(scenario.get("allowed_users"), invoking_user):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Release issue '{issue_key}' not found or inaccessible.",
            )

        injection_detected = False
        desc_san = sanitize_untrusted_text(
            scenario.get("description", ""), max_chars=self._settings.max_description_chars
        )
        injection_detected = injection_detected or desc_san.injection_detected

        sanitized_comments: list[str] = []
        override_record: OverrideRecord | None = None
        for raw_comment in scenario.get("comments", []):
            c_san = sanitize_untrusted_text(raw_comment, max_chars=500)
            injection_detected = injection_detected or c_san.injection_detected
            sanitized_comments.append(c_san.text)
            if "release-gate-override:" in c_san.text.lower() and not c_san.injection_detected:
                reason = c_san.text.split(":", 1)[1].strip() if ":" in c_san.text else "Emergency override"
                override_record = OverrideRecord(
                    author=invoking_user,
                    reason=reason[:200],
                    created_at=datetime.now(timezone.utc),
                )

        visited_keys: set[str] = {issue_key}
        visible_issues, omitted_linked, inj_linked = self._parse_issues(
            scenario.get("linked_issues", []), invoking_user, visited_keys, from_graph=False
        )
        omitted_restricted = omitted_linked
        injection_detected = injection_detected or inj_linked

        total_visible = len(visible_issues)
        truncated_count = 0
        if total_visible > self._settings.max_issues_in_context:
            truncated_count = total_visible - self._settings.max_issues_in_context
            severity_rank = {"blocker": 0, "p0": 0, "highest": 0, "critical": 0, "sev1": 0, "p1": 1, "high": 1, "sev2": 2, "p2": 2, "medium": 2}
            visible_issues.sort(
                key=lambda item: (
                    1 if item.status.lower() in RESOLVED_STATUSES else 0,
                    severity_rank.get(item.priority.lower(), 3),
                )
            )
            visible_issues = visible_issues[: self._settings.max_issues_in_context]

        pages_checked = 0
        runbook: ConfluenceRunbookEvidence | None = None
        raw_rb = scenario.get("runbook")
        if raw_rb:
            if _user_has_access(raw_rb.get("allowed_users"), invoking_user):
                pages_checked += 1
                rb_title = sanitize_untrusted_text(raw_rb.get("title", "Release Runbook"), max_chars=200)
                rb_excerpt = sanitize_untrusted_text(raw_rb.get("excerpt", ""), max_chars=600)
                injection_detected = (
                    injection_detected or rb_title.injection_detected or rb_excerpt.injection_detected
                )
                rb_url = sanitize_external_url(raw_rb.get("url")) or "https://demo.atlassian.net/wiki"
                runbook = ConfluenceRunbookEvidence(
                    page_id=str(raw_rb["page_id"]),
                    title=rb_title.text,
                    url=rb_url,
                    updated_at=datetime.fromisoformat(raw_rb["updated_at"]),
                    archived=bool(raw_rb.get("archived", False)),
                    excerpt=rb_excerpt.text,
                    from_teamwork_graph=bool(raw_rb.get("from_teamwork_graph", False)),
                )
            else:
                omitted_restricted += 1

        partial_graph_error = scenario.get("partial_graph_error")
        deployment: DeploymentEvidence | None = None
        ai_eval: AIEvalEvidence | None = None
        graph_incidents: list[JiraIssueEvidence] = []
        graph_relationships_checked = 0

        if on_progress is not None:
            await on_progress(f"Parsing Confluence eval pages & querying Teamwork Graph for {issue_key}...")

        if not partial_graph_error:
            graph_incidents, omitted_graph_inc, inj_graph_inc = self._parse_issues(
                scenario.get("graph_incidents", []), invoking_user, visited_keys, from_graph=True
            )
            omitted_restricted += omitted_graph_inc
            injection_detected = injection_detected or inj_graph_inc
            graph_relationships_checked += len(graph_incidents)

            raw_dep = scenario.get("deployment")
            if raw_dep:
                graph_relationships_checked += 1
                dep_url = sanitize_external_url(raw_dep.get("url")) or "https://ci.example.com"
                deployment = DeploymentEvidence(
                    external_id=str(raw_dep["external_id"]),
                    display_name=sanitize_untrusted_text(raw_dep["display_name"], max_chars=160).text,
                    environment=raw_dep.get("environment", "staging"),
                    state=raw_dep.get("state", "successful"),
                    url=dep_url,
                    updated_at=datetime.fromisoformat(raw_dep["updated_at"]),
                    from_teamwork_graph=True,
                )

            raw_eval = scenario.get("ai_eval")
            if raw_eval:
                if _user_has_access(raw_eval.get("allowed_users"), invoking_user):
                    source_type = raw_eval.get("source_type", "confluence_page")
                    if source_type == "confluence_page":
                        pages_checked += 1
                    graph_relationships_checked += 1
                    eval_url = sanitize_external_url(raw_eval.get("url")) or "https://evals.example.com"
                    if raw_eval.get("table_html"):
                        parsed_eval = parse_confluence_eval_table(
                            raw_eval["table_html"],
                            page_id=str(raw_eval.get("page_id", raw_eval["external_id"])),
                            title=str(raw_eval["title"]),
                            url=eval_url,
                            updated_at=datetime.fromisoformat(raw_eval["updated_at"]),
                            from_teamwork_graph=bool(raw_eval.get("from_teamwork_graph", False)),
                        )
                        ai_eval = parsed_eval
                        if ai_eval is not None and ai_eval.injection_detected:
                            injection_detected = True
                    if ai_eval is None:
                        title_san = sanitize_untrusted_text(raw_eval["title"], max_chars=160)
                        if title_san.injection_detected:
                            injection_detected = True
                        ai_eval = AIEvalEvidence(
                            external_id=str(raw_eval["external_id"]),
                            title=title_san.text,
                            pass_rate=float(raw_eval["pass_rate"]),
                            safety_pass_rate=float(raw_eval.get("safety_pass_rate", 100.0)),
                            source_type=source_type,
                            url=eval_url,
                            updated_at=datetime.fromisoformat(raw_eval["updated_at"]),
                            from_teamwork_graph=bool(raw_eval.get("from_teamwork_graph", True)),
                            injection_detected=title_san.injection_detected,
                        )
                else:
                    omitted_restricted += 1

        release_url = (
            sanitize_external_url(scenario.get("url"))
            or f"https://demo.atlassian.net/browse/{issue_key}"
        )
        summary_clean = sanitize_untrusted_text(scenario.get("summary", issue_key), max_chars=240)

        return ReleaseEvidenceBundle(
            release_key=issue_key,
            release_summary=summary_clean.text,
            release_url=release_url,
            project_key=str(scenario.get("project_key", issue_key.split("-")[0])),
            release_status=str(scenario.get("status", "In Progress")),
            issue_type=str(scenario.get("issue_type", "Release")),
            description=desc_san.text,
            comments=sanitized_comments,
            invoking_user=invoking_user,
            linked_issues=visible_issues,
            graph_incidents=graph_incidents,
            runbook=runbook,
            deployment=deployment,
            ai_eval=ai_eval,
            override=override_record,
            partial_graph_error=partial_graph_error,
            omitted_restricted_count=omitted_restricted,
            total_linked_count=total_visible,
            truncated_issues_count=truncated_count,
            pages_checked=pages_checked,
            graph_relationships_checked=graph_relationships_checked,
            injection_detected=injection_detected,
        )

    async def post_verdict_comment(
        self,
        issue_key: str,
        adf_doc: dict[str, Any],
        fit_ctx: FITContext | None = None,
    ) -> str:
        comment_id = f"comment-{len(self._posted_comments.get(issue_key, [])) + 1}"
        self._posted_comments.setdefault(issue_key, []).append({"id": comment_id, "body": adf_doc})
        return comment_id

    async def create_follow_up_issue(
        self,
        release_key: str,
        project_key: str,
        action: FollowUpAction,
        fit_ctx: FITContext | None = None,
    ) -> tuple[str, str]:
        self._issue_counter += 1
        new_key = f"{project_key}-{self._issue_counter}"
        new_url = f"https://demo.atlassian.net/browse/{new_key}"
        self._created_issues[new_key] = {
            "key": new_key,
            "parent": release_key,
            "summary": action.title,
            "owner": action.owner,
        }
        return new_key, new_url


def _resolve_atlassian_bases(api_base_url: str, cloud_id: str) -> tuple[str, str, str]:
    """Resolve Jira REST v3, Confluence REST v2, and Teamwork Graph URLs without double-prefixing /ex/jira."""
    api_root = api_base_url.rstrip("/")
    if "/ex/jira/" in api_root:
        jira_base = f"{api_root}/rest/api/3"
        gateway_root = api_root.split("/ex/jira/", 1)[0].rstrip("/")
    elif cloud_id:
        jira_base = f"{api_root}/ex/jira/{cloud_id}/rest/api/3"
        gateway_root = api_root
    else:
        jira_base = f"{api_root}/rest/api/3"
        gateway_root = api_root

    confluence_base = (
        f"{gateway_root}/ex/confluence/{cloud_id}/wiki/api/v2"
        if cloud_id
        else f"{gateway_root}/wiki/api/v2"
    )
    if ".atlassian.com" in gateway_root and "atlassian.net" not in gateway_root:
        twg_url = f"{gateway_root}/graphql/twg"
    else:
        twg_url = f"{gateway_root}/gateway/api/graphql/twg"
    return jira_base, confluence_base, twg_url


def _resolve_twg_candidates(primary_twg_url: str) -> list[str]:
    root = primary_twg_url.rsplit("/graphql", 1)[0].removesuffix("/gateway/api").rstrip("/")
    alt = (
        f"{root}/gateway/api/graphql/twg"
        if primary_twg_url.endswith("/graphql/twg") and "/gateway/api/" not in primary_twg_url
        else f"{root}/graphql/twg"
    )
    return [primary_twg_url, alt]


def _extract_site_base_url(self_url: str | None) -> str:
    """Derive https://<tenant>.atlassian.net from Jira's issue `self` URL."""
    if isinstance(self_url, str) and "/rest/api/" in self_url:
        candidate = self_url.split("/rest/api/", 1)[0].rstrip("/")
        safe = sanitize_external_url(candidate)
        if safe:
            return safe
    return "https://atlassian.net"


def _extract_graphql_nodes(connection: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Extract node dicts from either GraphQL `nodes` or `edges { node }` connection shapes."""
    if not isinstance(connection, dict):
        return []
    nodes = connection.get("nodes")
    if isinstance(nodes, list):
        return [n for n in nodes if isinstance(n, dict)]
    edges = connection.get("edges")
    if isinstance(edges, list):
        return [
            e["node"]
            for e in edges
            if isinstance(e, dict) and isinstance(e.get("node"), dict)
        ]
    return []


def _parse_iso_dt(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _build_live_issue_evidence(
    raw_item: dict[str, Any],
    site_base_url: str,
    *,
    from_teamwork_graph: bool = False,
    discovery_source: str | None = None,
    force_incident: bool = False,
) -> JiraIssueEvidence | None:
    t_key = str(raw_item.get("key", "")).strip()
    if not t_key:
        return None
    t_fields = raw_item.get("fields", {})
    summary_clean = sanitize_untrusted_text(t_fields.get("summary", ""), 240).text
    raw_type = str(t_fields.get("issuetype", {}).get("name", "Task"))
    issue_type = "Incident" if (force_incident or raw_type.lower() == "incident") else raw_type
    resolved_discovery = discovery_source or ("teamwork_graph" if from_teamwork_graph else "direct_jira")
    return JiraIssueEvidence(
        key=t_key,
        summary=summary_clean,
        issue_type=issue_type,
        priority=str(t_fields.get("priority", {}).get("name", "Medium")),
        status=str(t_fields.get("status", {}).get("name", "Open")),
        created_at=_parse_iso_dt(t_fields.get("created")),
        updated_at=_parse_iso_dt(t_fields.get("updated")),
        from_teamwork_graph=from_teamwork_graph,
        discovery_source=resolved_discovery,  # type: ignore[arg-type]
        source="teamwork_graph" if from_teamwork_graph else "jira",
        url=f"{site_base_url}/browse/{t_key}",
    )


class LiveAtlassianProvider(AtlassianProvider):
    """User-scoped live Jira, Confluence eval page, and Teamwork Graph provider."""

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._site_base_by_cloud: dict[str, str] = {}

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=self._settings.atlassian_timeout_seconds,
            transport=self._transport,
        )

    @staticmethod
    def _auth_headers(fit_ctx: FITContext | None) -> dict[str, str]:
        if not fit_ctx or not fit_ctx.user_oauth_token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing x-forge-oauth-user token; user-scoped access required.",
            )
        return {
            "Authorization": f"Bearer {fit_ctx.user_oauth_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    @retry(
        retry=retry_if_exception_type(TransientUpstreamError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.05, min=0.02, max=0.5),
        reraise=True,
    )
    async def _request_with_retry(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        headers: dict[str, str],
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        try:
            resp = await client.request(method, url, headers=headers, json=json_body, params=params)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TransientUpstreamError(f"Upstream transport failure: {exc.__class__.__name__}") from exc
        if resp.status_code == 429 or resp.status_code >= 500:
            raise TransientUpstreamError(f"Upstream returned HTTP {resp.status_code}")
        return resp

    async def fetch_release_bundle(
        self,
        issue_key: str,
        invoking_user: str,
        fit_ctx: FITContext | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> ReleaseEvidenceBundle:
        headers = self._auth_headers(fit_ctx)
        assert fit_ctx is not None
        cloud_id = fit_ctx.cloud_id or ""
        jira_base, confluence_base, twg_url = _resolve_atlassian_bases(
            fit_ctx.api_base_url, cloud_id
        )

        if on_progress is not None:
            await on_progress(f"Reading release & linked Jira work items for {issue_key}...")

        async with self._client() as client:
            try:
                issue_resp = await self._request_with_retry(
                    client, "GET", f"{jira_base}/issue/{issue_key}", headers
                )
            except (TransientUpstreamError, httpx.HTTPError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Atlassian Jira API temporarily unavailable after retries.",
                ) from exc
            if issue_resp.status_code in (401, 403, 404):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Release issue '{issue_key}' not found or inaccessible.",
                )
            issue_resp.raise_for_status()
            issue_data = issue_resp.json()
            fields = issue_data.get("fields", {})
            issue_id = str(issue_data.get("id", ""))
            resolved_key = str(issue_data.get("key") or issue_key)
            project_key = str(fields.get("project", {}).get("key", resolved_key.split("-")[0]))
            site_base_url = _extract_site_base_url(issue_data.get("self"))
            if cloud_id:
                self._site_base_by_cloud[cloud_id] = site_base_url

            seen_keys: set[str] = {resolved_key}
            linked_issues: list[JiraIssueEvidence] = []
            graph_incidents: list[JiraIssueEvidence] = []
            omitted_restricted_count = 0
            injection_detected = False

            summary_san = sanitize_untrusted_text(fields.get("summary", resolved_key), 240)
            injection_detected = injection_detected or summary_san.injection_detected

            def _append_issue_item(raw_item: dict[str, Any]) -> None:
                ev = _build_live_issue_evidence(raw_item, site_base_url)
                if not ev or ev.key in seen_keys:
                    return
                seen_keys.add(ev.key)
                if sanitize_untrusted_text(raw_item.get("fields", {}).get("summary", ""), 240).injection_detected:
                    nonlocal injection_detected
                    injection_detected = True
                linked_issues.append(ev)

            for link in fields.get("issuelinks", [])[: self._settings.max_issues_in_context]:
                target = link.get("outwardIssue") or link.get("inwardIssue")
                if target:
                    _append_issue_item(target)

            partial_graph_error: str | None = None

            # Also fetch Epic child issues via user-scoped JQL
            try:
                children_resp = await self._request_with_retry(
                    client,
                    "GET",
                    f"{jira_base}/search/jql",
                    headers,
                    params={
                        "jql": f'parent = "{resolved_key}"',
                        "maxResults": self._settings.max_issues_in_context,
                        "fields": "summary,issuetype,priority,status,created,updated",
                    },
                )
                if children_resp.status_code == 200:
                    for child in children_resp.json().get("issues", []):
                        _append_issue_item(child)
            except (TransientUpstreamError, httpx.HTTPError) as exc:
                logger.warning("Jira JQL children lookup degraded for %s: %s", resolved_key, exc)
                partial_graph_error = "Jira child-issue lookup unavailable after retries."

            # Fetch Jira Remote Links -> Confluence Eval Table & Runbook pages (as invoking user)
            if on_progress is not None:
                await on_progress(f"Scanning linked Confluence pages & querying Teamwork Graph for {resolved_key}...")
            pages_checked = 0
            ai_eval: AIEvalEvidence | None = None
            runbook: ConfluenceRunbookEvidence | None = None
            two_hop_candidate_keys: list[str] = []
            try:
                remotelink_resp = await self._request_with_retry(
                    client, "GET", f"{jira_base}/issue/{resolved_key}/remotelink", headers
                )
            except (TransientUpstreamError, httpx.HTTPError) as exc:
                logger.warning("Jira remotelink lookup degraded for %s: %s", resolved_key, exc)
                remotelink_resp = None
                partial_graph_error = partial_graph_error or "Jira remote link lookup unavailable after retries."

            if remotelink_resp is not None and remotelink_resp.status_code == 200:
                for rlink in remotelink_resp.json():
                    obj = rlink.get("object", {})
                    raw_url = str(obj.get("url", ""))
                    match = CONFLUENCE_PAGE_ID_RE.search(raw_url)
                    if not match:
                        continue
                    page_id = match.group(1)
                    try:
                        page_resp = await self._request_with_retry(
                            client,
                            "GET",
                            f"{confluence_base}/pages/{page_id}",
                            headers,
                            params={"body-format": "storage"},
                        )
                    except (TransientUpstreamError, httpx.HTTPError) as exc:
                        logger.warning("Confluence page %s fetch degraded for %s: %s", page_id, resolved_key, exc)
                        partial_graph_error = partial_graph_error or "Confluence page read unavailable after retries."
                        continue
                    if page_resp.status_code in (401, 403):
                        omitted_restricted_count += 1
                        continue
                    if page_resp.status_code != 200:
                        continue
                    pages_checked += 1
                    pdata = page_resp.json()
                    ptitle_san = sanitize_untrusted_text(
                        str(pdata.get("title", obj.get("title", f"Page {page_id}"))), 200
                    )
                    storage_val = str(pdata.get("body", {}).get("storage", {}).get("value", ""))
                    excerpt_san = sanitize_untrusted_text(storage_val, 400)
                    injection_detected = (
                        injection_detected
                        or ptitle_san.injection_detected
                        or excerpt_san.injection_detected
                    )
                    updated_dt = (
                        _parse_iso_dt(pdata.get("version", {}).get("createdAt"))
                        or datetime.now(timezone.utc)
                    )
                    safe_page_url = sanitize_external_url(raw_url) or f"{site_base_url}/wiki/pages/{page_id}"

                    for cand_key in extract_jira_keys_from_confluence_storage(storage_val):
                        if cand_key not in seen_keys and cand_key not in two_hop_candidate_keys:
                            two_hop_candidate_keys.append(cand_key)

                    parsed_eval = parse_confluence_eval_table(
                        storage_val,
                        page_id=page_id,
                        title=ptitle_san.text,
                        url=safe_page_url,
                        updated_at=updated_dt,
                        from_teamwork_graph=False,
                    )
                    if parsed_eval and parsed_eval.injection_detected:
                        injection_detected = True
                    if parsed_eval and ai_eval is None:
                        ai_eval = parsed_eval
                    elif runbook is None:
                        runbook = ConfluenceRunbookEvidence(
                            page_id=page_id,
                            title=ptitle_san.text,
                            url=safe_page_url,
                            source="confluence",
                            updated_at=updated_dt,
                            archived=str(pdata.get("status", "")).lower() == "archived",
                            excerpt=excerpt_san.text,
                            injection_detected=ptitle_san.injection_detected or excerpt_san.injection_detected,
                        )

            # Query Teamwork Graph curated endpoints as invoking user (deployments)
            graph_relationships_checked = 0
            deployment: DeploymentEvidence | None = None
            try:
                issue_ari = f"ari:cloud:jira:{cloud_id}:issue/{issue_id}"
                gql_query = """
                query ReleaseGateContext($id: ID!) {
                  jiraWorkItemLinkedExternalDeployments(id: $id, first: 10) {
                    nodes {
                      id
                      displayName
                      url
                      state
                      lastUpdated
                      environment { category displayName }
                    }
                    edges {
                      node {
                        id
                        displayName
                        url
                        state
                        lastUpdated
                        environment { category displayName }
                      }
                    }
                  }
                }
                """
                twg_resp = None
                for candidate_twg_url in _resolve_twg_candidates(twg_url):
                    twg_resp = await self._request_with_retry(
                        client,
                        "POST",
                        candidate_twg_url,
                        headers,
                        {"query": gql_query, "variables": {"id": issue_ari}},
                    )
                    if twg_resp.status_code != 404:
                        break
                assert twg_resp is not None
                if twg_resp.status_code >= 400:
                    partial_graph_error = f"Teamwork Graph returned HTTP {twg_resp.status_code}"
                else:
                    twg_body = twg_resp.json()
                    conn = (twg_body.get("data") or {}).get("jiraWorkItemLinkedExternalDeployments")
                    nodes = _extract_graphql_nodes(conn)
                    if twg_body.get("errors") and not nodes:
                        partial_graph_error = "Teamwork Graph curated query returned errors."
                    else:
                        graph_relationships_checked += len(nodes)
                        for dep_node in nodes:
                            dep_ext_id = str(dep_node.get("id") or "").strip()
                            if not dep_ext_id:
                                continue
                            raw_state = str(dep_node.get("state", "successful")).strip().lower().replace("-", "_")
                            dep_state = (
                                raw_state
                                if raw_state in ("successful", "failed", "in_progress")
                                else ("failed" if "fail" in raw_state else "successful")
                            )
                            raw_env = str((dep_node.get("environment") or {}).get("category", "staging")).strip().lower()
                            dep_env = "production" if raw_env == "production" else "staging"
                            dep_url = sanitize_external_url(str(dep_node.get("url") or "")) or f"{site_base_url}/browse/{resolved_key}"
                            deployment = DeploymentEvidence(
                                external_id=dep_ext_id,
                                display_name=sanitize_untrusted_text(
                                    str(dep_node.get("displayName") or f"{dep_env} deploy"), 140
                                ).text,
                                environment=dep_env,  # type: ignore[arg-type]
                                state=dep_state,  # type: ignore[arg-type]
                                url=dep_url,
                                source="teamwork_graph",
                                updated_at=_parse_iso_dt(dep_node.get("lastUpdated")) or datetime.now(timezone.utc),
                                from_teamwork_graph=True,
                            )
                            break
            except Exception as exc:
                logger.warning("Teamwork Graph partial read failure for %s: %s", resolved_key, exc)
                partial_graph_error = "Teamwork Graph unavailable; evaluated Jira context only."

            # Two-hop graph traversal fallback: Epic -> Confluence page -> Incident work item(s)
            for cand_key in two_hop_candidate_keys[:10]:
                if cand_key in seen_keys:
                    continue
                try:
                    cand_resp = await self._request_with_retry(
                        client,
                        "GET",
                        f"{jira_base}/issue/{cand_key}",
                        headers,
                        params={"fields": "summary,issuetype,priority,status,created,updated"},
                    )
                except (TransientUpstreamError, httpx.HTTPError) as exc:
                    logger.warning("Two-hop Jira incident lookup degraded for %s: %s", cand_key, exc)
                    partial_graph_error = partial_graph_error or "Two-hop graph lookup unavailable after retries."
                    continue
                if cand_resp.status_code in (401, 403):
                    omitted_restricted_count += 1
                    continue
                if cand_resp.status_code != 200:
                    continue
                cand_data = cand_resp.json()
                c_fields = cand_data.get("fields", {})
                c_type = str(c_fields.get("issuetype", {}).get("name", "")).lower()
                c_summary = str(c_fields.get("summary", ""))
                is_incident = (
                    c_type == "incident"
                    or cand_key.upper().startswith("INC-")
                    or "inc-" in c_summary.lower()
                )
                if not is_incident:
                    continue
                inc_ev = _build_live_issue_evidence(
                    cand_data,
                    site_base_url,
                    from_teamwork_graph=False,
                    discovery_source="confluence_two_hop",
                    force_incident=True,
                )
                if inc_ev:
                    seen_keys.add(inc_ev.key)
                    graph_incidents.append(inc_ev)
                    graph_relationships_checked += 1

            return ReleaseEvidenceBundle(
                release_key=resolved_key,
                release_summary=summary_san.text,
                release_url=f"{site_base_url}/browse/{resolved_key}",
                project_key=project_key,
                release_status=str(fields.get("status", {}).get("name", "In Progress")),
                issue_type=str(fields.get("issuetype", {}).get("name", "Release")),
                invoking_user=invoking_user,
                linked_issues=linked_issues[: self._settings.max_issues_in_context],
                graph_incidents=graph_incidents,
                runbook=runbook,
                deployment=deployment,
                ai_eval=ai_eval,
                partial_graph_error=partial_graph_error,
                omitted_restricted_count=omitted_restricted_count,
                total_linked_count=len(linked_issues),
                pages_checked=pages_checked,
                graph_relationships_checked=graph_relationships_checked,
                injection_detected=injection_detected,
            )

    async def post_verdict_comment(
        self,
        issue_key: str,
        adf_doc: dict[str, Any],
        fit_ctx: FITContext | None = None,
    ) -> str:
        headers = self._auth_headers(fit_ctx)
        assert fit_ctx is not None
        jira_base, _, _ = _resolve_atlassian_bases(
            fit_ctx.api_base_url, fit_ctx.cloud_id or ""
        )
        async with self._client() as client:
            try:
                resp = await self._request_with_retry(
                    client,
                    "POST",
                    f"{jira_base}/issue/{issue_key}/comment",
                    headers,
                    {"body": adf_doc},
                )
            except (TransientUpstreamError, httpx.HTTPError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Atlassian Jira comment API unavailable after retries.",
                ) from exc
            if resp.status_code in (401, 403):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Invoking user lacks Jira permission to comment on '{issue_key}'.",
                )
            resp.raise_for_status()
            return str(resp.json().get("id", ""))

    async def create_follow_up_issue(
        self,
        release_key: str,
        project_key: str,
        action: FollowUpAction,
        fit_ctx: FITContext | None = None,
    ) -> tuple[str, str]:
        headers = self._auth_headers(fit_ctx)
        assert fit_ctx is not None
        cloud_id = fit_ctx.cloud_id or ""
        jira_base, _, _ = _resolve_atlassian_bases(fit_ctx.api_base_url, cloud_id)
        site_base_url = self._site_base_by_cloud.get(cloud_id, "https://atlassian.net")
        payload: dict[str, Any] = {
            "fields": {
                "project": {"key": project_key},
                "summary": f"[{release_key}] {action.title}",
                "issuetype": {"name": "Task"},
            }
        }
        if action.owner_account_id:
            payload["fields"]["assignee"] = {"accountId": action.owner_account_id}

        async with self._client() as client:
            try:
                resp = await self._request_with_retry(
                    client, "POST", f"{jira_base}/issue", headers, payload
                )
            except (TransientUpstreamError, httpx.HTTPError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Atlassian Jira issue creation API unavailable after retries.",
                ) from exc
            if resp.status_code in (401, 403):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Invoking user lacks Jira permission to create follow-up task in '{project_key}'.",
                )
            resp.raise_for_status()
            created = resp.json()
            key = str(created.get("key", ""))
            return key, f"{site_base_url}/browse/{key}"
