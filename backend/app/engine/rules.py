from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from app.config import Settings
from app.models.evidence import JiraIssueEvidence, ReleaseEvidenceBundle
from app.models.verdict import (
    CitedReason,
    ConfidenceLevel,
    EvidenceCheckRow,
    FollowUpAction,
    VerdictBadge,
)

RESOLVED_STATUSES = {"done", "closed", "resolved", "completed", "mitigated"}
BLOCKER_PRIORITIES = {"blocker", "p0", "highest", "critical"}
SEV1_PRIORITIES = {"sev1", "p0", "p1", "highest", "critical"}
SEV2_PRIORITIES = {"sev2", "p2", "high"}
HIGH_PRIORITIES = {"high", "p1"}


@dataclass
class PolicyEvaluation:
    verdict: VerdictBadge
    confidence: ConfidenceLevel
    waived_no_go: bool
    waiver_reason: str | None
    waiver_author: str | None
    reasons: list[CitedReason]
    what_would_change: list[str]
    checks: list[EvidenceCheckRow]
    proposed_actions: list[FollowUpAction]
    open_blocker_keys: list[str]
    active_finding_keys: list[str]
    warnings: list[str]
    checked_counts: dict[str, int]
    retrieved_evidence: dict[str, str]
    allowed_urls: set[str]
    allowed_keys: set[str]


def _is_resolved(issue: JiraIssueEvidence) -> bool:
    return issue.status.strip().lower() in RESOLVED_STATUSES


def _age_hours(dt: datetime | None, current_time: datetime) -> float | None:
    if dt is None:
        return None
    ts = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return max(0.0, (current_time - ts).total_seconds() / 3600.0)


def _is_open_blocker(issue: JiraIssueEvidence) -> bool:
    if _is_resolved(issue):
        return False
    return issue.priority.strip().lower() in BLOCKER_PRIORITIES


def _is_recent_sev1_incident(
    issue: JiraIssueEvidence, current_time: datetime, window_hours: int
) -> bool:
    if issue.issue_type.strip().lower() != "incident":
        return False
    if issue.priority.strip().lower() not in SEV1_PRIORITIES:
        return False
    age_h = _age_hours(issue.created_at or issue.updated_at, current_time)
    if age_h is not None:
        return age_h <= window_hours
    # If no timestamp was provided on an open Sev1/P1 incident, treat as active Sev1.
    return not _is_resolved(issue)


def _is_recent_sev2_incident(
    issue: JiraIssueEvidence, current_time: datetime, window_hours: int
) -> bool:
    if issue.issue_type.strip().lower() != "incident":
        return False
    if issue.priority.strip().lower() not in SEV2_PRIORITIES:
        return False
    age_h = _age_hours(issue.created_at or issue.updated_at, current_time)
    if age_h is not None:
        return age_h <= window_hours
    return not _is_resolved(issue)


def _is_open_high_bug(issue: JiraIssueEvidence) -> bool:
    if _is_resolved(issue) or _is_open_blocker(issue):
        return False
    if issue.issue_type.strip().lower() == "incident":
        return False
    return issue.priority.strip().lower() in HIGH_PRIORITIES


def evaluate_release_policy(
    bundle: ReleaseEvidenceBundle,
    settings: Settings,
    now: datetime | None = None,
) -> PolicyEvaluation:
    """Apply deterministic Verdict Rules v1 strictly in order (1: NO-GO -> 2: INSUFFICIENT -> 3: RISKY -> 4: GO)."""
    current_time = now or datetime.now(timezone.utc)
    checks: list[EvidenceCheckRow] = []
    reasons: list[CitedReason] = []
    what_would_change: list[str] = []
    proposed_actions: list[FollowUpAction] = []
    warnings: list[str] = []
    open_blocker_keys: list[str] = []
    active_finding_keys: list[str] = []

    release_ev_id = f"jira:{bundle.release_key}"
    retrieved_evidence: dict[str, str] = {release_ev_id: bundle.release_url}
    allowed_urls: set[str] = {bundle.release_url}
    allowed_keys: set[str] = {bundle.release_key}

    open_blockers: list[JiraIssueEvidence] = []
    recent_sev1_incidents: list[JiraIssueEvidence] = []
    recent_sev2_incidents: list[JiraIssueEvidence] = []
    open_high_bugs: list[JiraIssueEvidence] = []
    context_incidents: list[tuple[JiraIssueEvidence, int]] = []

    all_issues = list(bundle.linked_issues) + list(bundle.graph_incidents)
    for issue in all_issues:
        retrieved_evidence[issue.evidence_id] = issue.url
        allowed_urls.add(issue.url)
        allowed_keys.add(issue.key)

        if _is_open_blocker(issue):
            open_blockers.append(issue)
            open_blocker_keys.append(issue.key)
        elif _is_recent_sev1_incident(issue, current_time, settings.incident_window_hours):
            recent_sev1_incidents.append(issue)
            open_blocker_keys.append(issue.key)
        elif _is_recent_sev2_incident(issue, current_time, settings.incident_window_hours):
            recent_sev2_incidents.append(issue)
        elif _is_open_high_bug(issue):
            open_high_bugs.append(issue)
        elif issue.issue_type.strip().lower() == "incident":
            # Older than 72h: context-only item (never changes verdict class!)
            ref_dt = issue.updated_at or issue.created_at
            days_ago = max(0, int((_age_hours(ref_dt, current_time) or 0) // 24)) if ref_dt else 0
            context_incidents.append((issue, days_ago))

    rule1_nogo = False
    rule2_insufficient = False
    rule3_risky = False

    # --- 1. Jira Blockers, High Bugs & Incidents ---
    hard_jira_items = open_blockers + recent_sev1_incidents
    if hard_jira_items:
        rule1_nogo = True
        lead = hard_jira_items[0]
        checks.append(
            EvidenceCheckRow(
                check="Jira Blockers & Incidents",
                status="FAIL",
                detail=f"{len(hard_jira_items)} NO-GO blocker/Sev1 item(s) (e.g., {lead.key}: {lead.priority} {lead.issue_type})",
                cited_label=f"{lead.key} ({lead.status})",
                cited_url=lead.url,
                found_via_graph=lead.from_teamwork_graph,
                discovery_source=lead.discovery_source,
            )
        )
        for blocker in hard_jira_items:
            reasons.append(
                CitedReason(
                    evidence_id=blocker.evidence_id,
                    summary=f"{blocker.priority} {blocker.issue_type.lower()} {blocker.key} ({blocker.status}): {blocker.summary}",
                    cited_label=blocker.key,
                    cited_url=blocker.url,
                    found_via_graph=blocker.from_teamwork_graph,
                    discovery_source=blocker.discovery_source,
                )
            )
            proposed_actions.append(
                FollowUpAction(
                    blocker_id=f"jira:{blocker.key}",
                    title=f"Resolve {blocker.key}: {blocker.summary[:80]}",
                    owner=blocker.owner or "Unassigned Release Owner",
                    owner_account_id=blocker.owner_account_id,
                    priority="Highest",
                )
            )
        what_would_change.append(
            f"Close {', '.join(b.key for b in hard_jira_items[:3])} and re-assign to @ReleaseGate"
        )
    elif len(open_high_bugs) >= settings.high_bug_risky_threshold or recent_sev2_incidents:
        rule3_risky = True
        for hb in open_high_bugs:
            active_finding_keys.append(hb.key)
        for s2 in recent_sev2_incidents:
            active_finding_keys.append(s2.key)
        if len(open_high_bugs) >= settings.high_bug_risky_threshold:
            lead = open_high_bugs[0]
            keys_str = ", ".join(b.key for b in open_high_bugs[:3])
            checks.append(
                EvidenceCheckRow(
                    check="Jira Blockers & Incidents",
                    status="WARN",
                    detail=f"{len(open_high_bugs)} open High bugs ({keys_str})",
                    cited_label=f"{lead.key} (High)",
                    cited_url=lead.url,
                    found_via_graph=lead.from_teamwork_graph,
                    discovery_source=lead.discovery_source,
                )
            )
            for hb in open_high_bugs[:2]:
                reasons.append(
                    CitedReason(
                        evidence_id=hb.evidence_id,
                        summary=f"Open High bug {hb.key}: {hb.summary}",
                        cited_label=hb.key,
                        cited_url=hb.url,
                        found_via_graph=hb.from_teamwork_graph,
                        discovery_source=hb.discovery_source,
                    )
                )
            what_would_change.append(f"Close High bugs ({keys_str}) -> GO")
        if recent_sev2_incidents:
            s2 = recent_sev2_incidents[0]
            if len(open_high_bugs) < settings.high_bug_risky_threshold:
                checks.append(
                    EvidenceCheckRow(
                        check="Jira Blockers & Incidents",
                        status="WARN",
                        detail=f"Sev2 incident {s2.key} within last {settings.incident_window_hours}h",
                        cited_label=f"{s2.key} ({s2.status})",
                        cited_url=s2.url,
                        found_via_graph=s2.from_teamwork_graph,
                        discovery_source=s2.discovery_source,
                    )
                )
            reasons.append(
                CitedReason(
                    evidence_id=s2.evidence_id,
                    summary=f"Recent Sev2 incident {s2.key} (within {settings.incident_window_hours}h): {s2.summary}",
                    cited_label=s2.key,
                    cited_url=s2.url,
                    found_via_graph=s2.from_teamwork_graph,
                    discovery_source=s2.discovery_source,
                )
            )
            what_would_change.append(f"Verify mitigation on Sev2 incident {s2.key}")
    elif bundle.total_linked_count == 0:
        rule2_insufficient = True
        active_finding_keys.append("missing-linked-issues")
        checks.append(
            EvidenceCheckRow(
                check="Jira Blockers & Incidents",
                status="MISSING",
                detail="No linked Jira work items found on release",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            )
        )
        reasons.append(
            CitedReason(
                evidence_id=release_ev_id,
                summary=f"No linked Jira issues found on {bundle.release_key}",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            )
        )
        what_would_change.append(f"Link scope issues to {bundle.release_key} and re-run")
    else:
        checks.append(
            EvidenceCheckRow(
                check="Jira Blockers & Incidents",
                status="PASS",
                detail=f"{bundle.total_linked_count} visible linked items checked (0 blockers, {len(open_high_bugs)} High)",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            )
        )

    # Context-only incidents (>72h) can be cited as reasons without changing verdict class
    for inc, days_ago in context_incidents[:2]:
        reasons.append(
            CitedReason(
                evidence_id=inc.evidence_id,
                summary=f"Incident {inc.key} ({inc.status.lower()} {days_ago}d ago) touched the same service",
                cited_label=inc.key,
                cited_url=inc.url,
                found_via_graph=inc.from_teamwork_graph,
                discovery_source=inc.discovery_source,
                is_context_only=True,
            )
        )

    # --- 2. Eval Report Check (Confluence table or Graph connector) ---
    if bundle.ai_eval is None:
        rule2_insufficient = True
        active_finding_keys.append("missing-eval-report")
        checks.append(
            EvidenceCheckRow(
                check="Eval Report",
                status="MISSING",
                detail="No linked Confluence eval report or graph eval found",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            )
        )
        reasons.append(
            CitedReason(
                evidence_id=release_ev_id,
                summary=f"No evaluation report linked to {bundle.release_key}",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            )
        )
        what_would_change.append("Link a Confluence eval table page (metric, value, threshold, date) and re-run")
    else:
        retrieved_evidence[bundle.ai_eval.evidence_id] = bundle.ai_eval.url
        allowed_urls.add(bundle.ai_eval.url)
        eval_updated = bundle.ai_eval.updated_at
        if eval_updated.tzinfo is None:
            eval_updated = eval_updated.replace(tzinfo=timezone.utc)
        eval_age_days = max(0, (current_time - eval_updated).days)

        failing_rows = [m for m in bundle.ai_eval.metrics if m.value < m.threshold]
        eval_ok = (
            not failing_rows
            and bundle.ai_eval.pass_rate >= settings.min_eval_pass_rate
            and bundle.ai_eval.safety_pass_rate >= settings.min_safety_pass_rate
        )
        source_tag = "Confluence eval page" if bundle.ai_eval.source_type == "confluence_page" else "Teamwork Graph eval"

        if not eval_ok:
            rule1_nogo = True
            open_blocker_keys.append(bundle.ai_eval.external_id)
            fail_detail = (
                f"Metric '{failing_rows[0].metric}'={failing_rows[0].value} < {failing_rows[0].threshold}"
                if failing_rows
                else f"Pass rate {bundle.ai_eval.pass_rate:.0f}% (min {settings.min_eval_pass_rate:.0f}%), Safety {bundle.ai_eval.safety_pass_rate:.0f}%"
            )
            checks.append(
                EvidenceCheckRow(
                    check="Eval Report",
                    status="FAIL",
                    detail=f"{fail_detail} [{source_tag}]",
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                    found_via_graph=bundle.ai_eval.from_teamwork_graph,
                )
            )
            reasons.append(
                CitedReason(
                    evidence_id=bundle.ai_eval.evidence_id,
                    summary=f"Eval metric failure on '{bundle.ai_eval.title}': {fail_detail}",
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                    found_via_graph=bundle.ai_eval.from_teamwork_graph,
                )
            )
            proposed_actions.append(
                FollowUpAction(
                    blocker_id=f"eval:{bundle.ai_eval.external_id}",
                    title=f"Fix failing eval metrics on {bundle.release_key}",
                    owner="AI Quality Owner",
                    priority="Highest",
                )
            )
            what_would_change.append(f"Re-run eval to pass all metric thresholds on {bundle.ai_eval.title}")
        elif eval_age_days > settings.eval_stale_days:
            rule3_risky = True
            active_finding_keys.append(bundle.ai_eval.external_id)
            checks.append(
                EvidenceCheckRow(
                    check="Eval Report",
                    status="WARN",
                    detail=f"Eval report is {eval_age_days} days old (limit {settings.eval_stale_days}d) [{source_tag}]",
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                    found_via_graph=bundle.ai_eval.from_teamwork_graph,
                )
            )
            reasons.append(
                CitedReason(
                    evidence_id=bundle.ai_eval.evidence_id,
                    summary=f"Eval report '{bundle.ai_eval.title}' is {eval_age_days} days old (stale > {settings.eval_stale_days}d)",
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                    found_via_graph=bundle.ai_eval.from_teamwork_graph,
                )
            )
            what_would_change.append(f"Re-run eval on the latest candidate build -> GO")
        else:
            checks.append(
                EvidenceCheckRow(
                    check="Eval Report",
                    status="PASS",
                    detail=f"{bundle.ai_eval.pass_rate:.0f}% pass, {bundle.ai_eval.safety_pass_rate:.0f}% safety ({eval_age_days}d old) [{source_tag}]",
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                    found_via_graph=bundle.ai_eval.from_teamwork_graph,
                )
            )

    # --- 3. Confluence Runbook (optional context / soft warning if stale or archived) ---
    if bundle.runbook is not None:
        retrieved_evidence[bundle.runbook.evidence_id] = bundle.runbook.url
        allowed_urls.add(bundle.runbook.url)
        rb_updated = bundle.runbook.updated_at
        if rb_updated.tzinfo is None:
            rb_updated = rb_updated.replace(tzinfo=timezone.utc)
        rb_age = max(0, (current_time - rb_updated).days)
        if bundle.runbook.archived or rb_age > settings.runbook_stale_days:
            rule3_risky = True
            active_finding_keys.append(f"runbook:{bundle.runbook.page_id}")
            detail = "Archived runbook" if bundle.runbook.archived else f"Stale runbook ({rb_age}d old)"
            checks.append(
                EvidenceCheckRow(
                    check="Confluence Runbook",
                    status="WARN",
                    detail=detail,
                    cited_label=bundle.runbook.title,
                    cited_url=bundle.runbook.url,
                    found_via_graph=bundle.runbook.from_teamwork_graph,
                )
            )
            reasons.append(
                CitedReason(
                    evidence_id=bundle.runbook.evidence_id,
                    summary=f"Runbook '{bundle.runbook.title}': {detail}",
                    cited_label=bundle.runbook.title,
                    cited_url=bundle.runbook.url,
                    found_via_graph=bundle.runbook.from_teamwork_graph,
                )
            )
            what_would_change.append(f"Refresh '{bundle.runbook.title}'")
        else:
            checks.append(
                EvidenceCheckRow(
                    check="Confluence Runbook",
                    status="PASS",
                    detail=f"Fresh runbook (updated {rb_age}d ago)",
                    cited_label=bundle.runbook.title,
                    cited_url=bundle.runbook.url,
                    found_via_graph=bundle.runbook.from_teamwork_graph,
                )
            )

    # --- 4. Staging Deployment Signal (when present) ---
    if bundle.deployment is not None:
        retrieved_evidence[bundle.deployment.evidence_id] = bundle.deployment.url
        allowed_urls.add(bundle.deployment.url)
        if bundle.deployment.state == "failed":
            rule1_nogo = True
            open_blocker_keys.append(bundle.deployment.external_id)
            checks.append(
                EvidenceCheckRow(
                    check="Staging Deployment (Graph)",
                    status="FAIL",
                    detail=f"{bundle.deployment.environment} deployment failed",
                    cited_label=bundle.deployment.display_name,
                    cited_url=bundle.deployment.url,
                    found_via_graph=bundle.deployment.from_teamwork_graph,
                )
            )
            reasons.append(
                CitedReason(
                    evidence_id=bundle.deployment.evidence_id,
                    summary=f"Staging deployment '{bundle.deployment.display_name}' failed",
                    cited_label=bundle.deployment.display_name,
                    cited_url=bundle.deployment.url,
                    found_via_graph=bundle.deployment.from_teamwork_graph,
                )
            )
            proposed_actions.append(
                FollowUpAction(
                    blocker_id=f"deploy:{bundle.deployment.external_id}",
                    title=f"Fix failed staging deployment ({bundle.deployment.display_name})",
                    owner="Release Manager",
                    priority="Highest",
                )
            )
            what_would_change.append(f"Fix failed deployment {bundle.deployment.display_name}")
        elif bundle.deployment.state == "in_progress":
            rule3_risky = True
            active_finding_keys.append(bundle.deployment.external_id)
            checks.append(
                EvidenceCheckRow(
                    check="Staging Deployment (Graph)",
                    status="WARN",
                    detail="Staging deployment still in progress",
                    cited_label=bundle.deployment.display_name,
                    cited_url=bundle.deployment.url,
                    found_via_graph=bundle.deployment.from_teamwork_graph,
                )
            )
            reasons.append(
                CitedReason(
                    evidence_id=bundle.deployment.evidence_id,
                    summary=f"Staging deployment '{bundle.deployment.display_name}' is still in progress",
                    cited_label=bundle.deployment.display_name,
                    cited_url=bundle.deployment.url,
                    found_via_graph=bundle.deployment.from_teamwork_graph,
                )
            )
        else:
            checks.append(
                EvidenceCheckRow(
                    check="Staging Deployment (Graph)",
                    status="PASS",
                    detail="Staging deployment succeeded",
                    cited_label=bundle.deployment.display_name,
                    cited_url=bundle.deployment.url,
                    found_via_graph=bundle.deployment.from_teamwork_graph,
                )
            )

    # --- 5. Teamwork Graph Completion & Permissions ---
    if bundle.partial_graph_error:
        rule2_insufficient = True
        warnings.append(f"Teamwork Graph query incomplete: {bundle.partial_graph_error}")
        reasons.append(
            CitedReason(
                evidence_id=release_ev_id,
                summary=f"Teamwork Graph query incomplete ({bundle.partial_graph_error})",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            )
        )
        what_would_change.append("Retry once Teamwork Graph connectivity recovers")

    if bundle.truncated_issues_count > 0:
        warnings.append(
            f"Summarized top {len(bundle.linked_issues)} of {bundle.total_linked_count} visible linked issues to stay within context budget."
        )
    if bundle.omitted_restricted_count > 0:
        rule3_risky = True
        warnings.append(
            f"{bundle.omitted_restricted_count} linked resource(s) omitted due to invoking user's permission scope."
        )
    if bundle.injection_detected:
        warnings.append("Untrusted prompt-injection directives detected in ticket text and neutralized.")

    # --- First-Match-Wins Verdict Selection ---
    if rule1_nogo:
        verdict: VerdictBadge = "NO-GO"
        confidence: ConfidenceLevel = "medium" if (bundle.omitted_restricted_count > 0 or bundle.partial_graph_error) else "high"
    elif rule2_insufficient:
        verdict = "INSUFFICIENT EVIDENCE"
        confidence = "low"
    elif rule3_risky:
        verdict = "RISKY"
        confidence = "low" if bundle.omitted_restricted_count > 0 else "medium"
    else:
        verdict = "GO"
        confidence = "high"

    waived_no_go = False
    waiver_reason = None
    waiver_author = None
    if verdict == "NO-GO" and bundle.override is not None:
        waived_no_go = True
        waiver_reason = bundle.override.reason
        waiver_author = bundle.override.author

    if verdict == "GO" and not [r for r in reasons if not r.is_context_only]:
        reasons.insert(
            0,
            CitedReason(
                evidence_id=release_ev_id,
                summary=f"All {bundle.total_linked_count} linked Jira item(s) clear with 0 blockers",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            ),
        )
        if bundle.ai_eval is not None:
            reasons.insert(
                1,
                CitedReason(
                    evidence_id=bundle.ai_eval.evidence_id,
                    summary=f"Eval passed ({bundle.ai_eval.pass_rate:.0f}% pass, {bundle.ai_eval.safety_pass_rate:.0f}% safety)",
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                    found_via_graph=bundle.ai_eval.from_teamwork_graph,
                ),
            )
        if not what_would_change:
            what_would_change.append("A newly opened Blocker, Sev1/Sev2 incident, or failing eval would downgrade GO")

    # Prioritize Teamwork Graph and linked Confluence context items under the 5-reason cap
    reasons_sorted = sorted(
        reasons,
        key=lambda r: (
            0 if r.found_via_graph else (1 if r.discovery_source == "confluence_two_hop" else 2),
            1 if r.is_context_only else 0,
        ),
    )
    capped_reasons = reasons_sorted[: settings.max_reasons]

    pages_checked = bundle.pages_checked or (
        (1 if bundle.runbook is not None else 0)
        + (1 if bundle.ai_eval is not None and bundle.ai_eval.source_type == "confluence_page" else 0)
    )
    graph_rels = bundle.graph_relationships_checked or (
        len(bundle.graph_incidents)
        + (1 if bundle.deployment is not None else 0)
        + (1 if bundle.ai_eval is not None and bundle.ai_eval.from_teamwork_graph else 0)
    )

    return PolicyEvaluation(
        verdict=verdict,
        confidence=confidence,
        waived_no_go=waived_no_go,
        waiver_reason=waiver_reason,
        waiver_author=waiver_author,
        reasons=capped_reasons,
        what_would_change=list(dict.fromkeys(what_would_change))[:4],
        checks=checks,
        proposed_actions=proposed_actions,
        open_blocker_keys=sorted(set(open_blocker_keys)),
        active_finding_keys=sorted(set(open_blocker_keys) | set(active_finding_keys)),
        warnings=warnings,
        checked_counts={
            "issues": bundle.total_linked_count + len(bundle.graph_incidents),
            "pages": pages_checked,
            "graph_relationships": graph_rels,
        },
        retrieved_evidence=retrieved_evidence,
        allowed_urls=allowed_urls,
        allowed_keys=allowed_keys,
    )
