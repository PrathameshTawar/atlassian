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
HARD_BLOCKER_PRIORITIES = {"p0", "highest", "critical", "blocker"}
INCIDENT_BLOCKER_PRIORITIES = {"p0", "p1", "highest", "high", "critical"}
SOFT_WARNING_PRIORITIES = {"p1", "high", "p2", "medium"}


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
    warnings: list[str]
    checked_counts: dict[str, int]
    allowed_urls: set[str]
    allowed_keys: set[str]


def _is_resolved(issue: JiraIssueEvidence) -> bool:
    return issue.status.strip().lower() in RESOLVED_STATUSES


def _is_hard_blocker(issue: JiraIssueEvidence) -> bool:
    if _is_resolved(issue):
        return False
    prio = issue.priority.strip().lower()
    itype = issue.issue_type.strip().lower()
    if prio in HARD_BLOCKER_PRIORITIES:
        return True
    if itype == "incident" and prio in INCIDENT_BLOCKER_PRIORITIES:
        return True
    return False


def _is_soft_issue(issue: JiraIssueEvidence) -> bool:
    if _is_resolved(issue) or _is_hard_blocker(issue):
        return False
    prio = issue.priority.strip().lower()
    return prio in SOFT_WARNING_PRIORITIES


def _is_recent_resolved_graph_incident(issue: JiraIssueEvidence, current_time: datetime) -> int | None:
    """Return days since resolution if a graph-linked incident resolved within 14 days."""
    if not issue.from_teamwork_graph or issue.issue_type.strip().lower() != "incident":
        return None
    if not _is_resolved(issue) or issue.updated_at is None:
        return None
    updated = issue.updated_at
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    days_ago = max(0, (current_time - updated).days)
    return days_ago if days_ago <= 14 else None


def evaluate_release_policy(
    bundle: ReleaseEvidenceBundle,
    settings: Settings,
    now: datetime | None = None,
) -> PolicyEvaluation:
    """Apply deterministic, injection-proof 4-class release readiness rules to sanitized evidence."""
    current_time = now or datetime.now(timezone.utc)
    checks: list[EvidenceCheckRow] = []
    reasons: list[CitedReason] = []
    what_would_change: list[str] = []
    proposed_actions: list[FollowUpAction] = []
    warnings: list[str] = []
    open_blocker_keys: list[str] = []

    allowed_urls: set[str] = {bundle.release_url}
    allowed_keys: set[str] = {bundle.release_key}

    hard_blockers: list[JiraIssueEvidence] = []
    soft_issues: list[JiraIssueEvidence] = []
    recent_graph_incidents: list[tuple[JiraIssueEvidence, int]] = []

    all_issues = list(bundle.linked_issues) + list(bundle.graph_incidents)
    for issue in all_issues:
        allowed_urls.add(issue.url)
        allowed_keys.add(issue.key)
        if _is_hard_blocker(issue):
            hard_blockers.append(issue)
            open_blocker_keys.append(issue.key)
        elif _is_soft_issue(issue):
            soft_issues.append(issue)
        else:
            days_ago = _is_recent_resolved_graph_incident(issue, current_time)
            if days_ago is not None:
                recent_graph_incidents.append((issue, days_ago))

    has_hard_failure = False
    has_soft_warning = False
    missing_eval = False
    missing_runbook = False
    missing_deployment = False

    # 1. Jira Blockers & Graph-Linked Incidents
    if hard_blockers:
        has_hard_failure = True
        lead = hard_blockers[0]
        checks.append(
            EvidenceCheckRow(
                check="Jira Blockers & Incidents",
                status="FAIL",
                detail=f"{len(hard_blockers)} open blocker(s) (e.g., {lead.key}: {lead.priority} {lead.issue_type})",
                cited_label=f"{lead.key} ({lead.status})",
                cited_url=lead.url,
                found_via_graph=lead.from_teamwork_graph,
            )
        )
        for blocker in hard_blockers:
            reasons.append(
                CitedReason(
                    summary=f"Open {blocker.priority} {blocker.issue_type.lower()} {blocker.key}: {blocker.summary}",
                    cited_label=blocker.key,
                    cited_url=blocker.url,
                    found_via_graph=blocker.from_teamwork_graph,
                )
            )
            proposed_actions.append(
                FollowUpAction(
                    blocker_id=f"jira:{blocker.key}",
                    title=f"Resolve blocker {blocker.key}: {blocker.summary[:80]}",
                    owner=blocker.owner or "Unassigned Release Owner",
                    owner_account_id=blocker.owner_account_id,
                    priority="Highest",
                )
            )
        keys_joined = ", ".join(b.key for b in hard_blockers[:3])
        what_would_change.append(f"Resolve open blocker(s) {keys_joined} and re-assign to @ReleaseGate")
    elif soft_issues or recent_graph_incidents:
        has_soft_warning = True
        if soft_issues:
            lead = soft_issues[0]
            checks.append(
                EvidenceCheckRow(
                    check="Jira Blockers & Incidents",
                    status="WARN",
                    detail=f"{len(soft_issues)} open high/medium non-P0 issue(s)",
                    cited_label=f"{lead.key} ({lead.priority})",
                    cited_url=lead.url,
                    found_via_graph=lead.from_teamwork_graph,
                )
            )
            for soft in soft_issues[:2]:
                reasons.append(
                    CitedReason(
                        summary=f"Open {soft.priority} {soft.issue_type.lower()} {soft.key}: {soft.summary}",
                        cited_label=soft.key,
                        cited_url=soft.url,
                        found_via_graph=soft.from_teamwork_graph,
                    )
                )
            what_would_change.append(f"Close or defer {', '.join(s.key for s in soft_issues[:3])} -> GO")
        if recent_graph_incidents:
            inc, days_ago = recent_graph_incidents[0]
            if not soft_issues:
                checks.append(
                    EvidenceCheckRow(
                        check="Jira Blockers & Incidents",
                        status="WARN",
                        detail=f"Related incident {inc.key} resolved {days_ago}d ago on same service",
                        cited_label=f"{inc.key} (resolved {days_ago}d ago)",
                        cited_url=inc.url,
                        found_via_graph=True,
                    )
                )
            reasons.append(
                CitedReason(
                    summary=f"Incident {inc.key} (resolved {days_ago} days ago) touched the same service",
                    cited_label=inc.key,
                    cited_url=inc.url,
                    found_via_graph=True,
                )
            )
            what_would_change.append(f"Verify post-incident checks on {inc.key} before rollout")
    elif bundle.total_linked_count == 0:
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
                summary=f"No linked child issues or blockers found on {bundle.release_key}",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            )
        )
        what_would_change.append(f"Link scope work items to {bundle.release_key} and re-run")
    else:
        checks.append(
            EvidenceCheckRow(
                check="Jira Blockers & Incidents",
                status="PASS",
                detail=f"All {bundle.total_linked_count} visible linked items resolved/clear",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            )
        )

    # 2. Confluence Runbook Freshness Check
    if bundle.runbook is None:
        missing_runbook = True
        has_soft_warning = True
        checks.append(
            EvidenceCheckRow(
                check="Confluence Runbook",
                status="MISSING",
                detail="No visible Confluence release runbook linked",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            )
        )
        what_would_change.append("Link a current Confluence release runbook (or verify page permissions)")
    else:
        allowed_urls.add(bundle.runbook.url)
        rb_updated = bundle.runbook.updated_at
        if rb_updated.tzinfo is None:
            rb_updated = rb_updated.replace(tzinfo=timezone.utc)
        age_days = max(0, (current_time - rb_updated).days)
        if bundle.runbook.archived:
            has_soft_warning = True
            checks.append(
                EvidenceCheckRow(
                    check="Confluence Runbook",
                    status="WARN",
                    detail="Linked runbook is archived",
                    cited_label=bundle.runbook.title,
                    cited_url=bundle.runbook.url,
                    found_via_graph=bundle.runbook.from_teamwork_graph,
                )
            )
            reasons.append(
                CitedReason(
                    summary=f"Linked release runbook '{bundle.runbook.title}' is archived",
                    cited_label=bundle.runbook.title,
                    cited_url=bundle.runbook.url,
                    found_via_graph=bundle.runbook.from_teamwork_graph,
                )
            )
            what_would_change.append("Unarchive or replace the release runbook with an active page")
        elif age_days > settings.runbook_stale_days:
            has_soft_warning = True
            checks.append(
                EvidenceCheckRow(
                    check="Confluence Runbook",
                    status="WARN",
                    detail=f"Stale runbook (updated {age_days}d ago; limit {settings.runbook_stale_days}d)",
                    cited_label=bundle.runbook.title,
                    cited_url=bundle.runbook.url,
                    found_via_graph=bundle.runbook.from_teamwork_graph,
                )
            )
            reasons.append(
                CitedReason(
                    summary=f"Runbook '{bundle.runbook.title}' is stale ({age_days} days since update)",
                    cited_label=bundle.runbook.title,
                    cited_url=bundle.runbook.url,
                    found_via_graph=bundle.runbook.from_teamwork_graph,
                )
            )
            what_would_change.append(f"Refresh '{bundle.runbook.title}' -> GO")
        else:
            checks.append(
                EvidenceCheckRow(
                    check="Confluence Runbook",
                    status="PASS",
                    detail=f"Fresh runbook (updated {age_days}d ago)",
                    cited_label=bundle.runbook.title,
                    cited_url=bundle.runbook.url,
                    found_via_graph=bundle.runbook.from_teamwork_graph,
                )
            )

    # 3. Staging Deployment Signal (Teamwork Graph)
    if bundle.deployment is None:
        missing_deployment = True
        has_soft_warning = True
        checks.append(
            EvidenceCheckRow(
                check="Staging Deployment (Graph)",
                status="MISSING",
                detail="No staging deployment record linked in Teamwork Graph",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            )
        )
        what_would_change.append("Verify staging deployment record before production rollout")
    else:
        allowed_urls.add(bundle.deployment.url)
        if bundle.deployment.state == "failed":
            has_hard_failure = True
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
            what_would_change.append(f"Ship a passing staging deployment to replace {bundle.deployment.display_name}")
        elif bundle.deployment.state == "in_progress":
            has_soft_warning = True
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
                    summary=f"Staging deployment '{bundle.deployment.display_name}' is still in progress",
                    cited_label=bundle.deployment.display_name,
                    cited_url=bundle.deployment.url,
                    found_via_graph=bundle.deployment.from_teamwork_graph,
                )
            )
            what_would_change.append("Wait for staging deployment to succeed before shipping")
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

    # 4. AI Evaluation Report (Confluence Eval Page or Teamwork Graph Connector)
    if bundle.ai_eval is None:
        missing_eval = True
        checks.append(
            EvidenceCheckRow(
                check="AI Eval Gate",
                status="MISSING",
                detail="No AI evaluation report page or Teamwork Graph signal linked",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            )
        )
        reasons.append(
            CitedReason(
                summary=f"No AI evaluation report found for {bundle.release_key}",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
                found_via_graph=False,
            )
        )
        what_would_change.append("Link a Confluence AI eval report page (or sync Teamwork Graph eval) and re-run")
    else:
        allowed_urls.add(bundle.ai_eval.url)
        eval_updated = bundle.ai_eval.updated_at
        if eval_updated.tzinfo is None:
            eval_updated = eval_updated.replace(tzinfo=timezone.utc)
        eval_age_days = max(0, (current_time - eval_updated).days)
        eval_ok = (
            bundle.ai_eval.pass_rate >= settings.min_eval_pass_rate
            and bundle.ai_eval.safety_pass_rate >= settings.min_safety_pass_rate
        )
        source_tag = "Confluence eval page" if bundle.ai_eval.source_type == "confluence_page" else "Teamwork Graph eval"

        if not eval_ok:
            has_hard_failure = True
            open_blocker_keys.append(bundle.ai_eval.external_id)
            checks.append(
                EvidenceCheckRow(
                    check="AI Eval Gate",
                    status="FAIL",
                    detail=(
                        f"Pass rate {bundle.ai_eval.pass_rate:.0f}% (min {settings.min_eval_pass_rate:.0f}%), "
                        f"Safety {bundle.ai_eval.safety_pass_rate:.0f}% (min {settings.min_safety_pass_rate:.0f}%) [{source_tag}]"
                    ),
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                    found_via_graph=bundle.ai_eval.from_teamwork_graph,
                )
            )
            reasons.append(
                CitedReason(
                    summary=(
                        f"AI eval '{bundle.ai_eval.title}' below threshold "
                        f"({bundle.ai_eval.pass_rate:.0f}% pass, {bundle.ai_eval.safety_pass_rate:.0f}% safety)"
                    ),
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                    found_via_graph=bundle.ai_eval.from_teamwork_graph,
                )
            )
            proposed_actions.append(
                FollowUpAction(
                    blocker_id=f"eval:{bundle.ai_eval.external_id}",
                    title=f"Remediate AI eval regression ({bundle.ai_eval.pass_rate:.0f}% pass rate)",
                    owner="AI Quality Owner",
                    priority="Highest",
                )
            )
            what_would_change.append(
                f"Re-run AI eval to reach >= {settings.min_eval_pass_rate:.0f}% pass and {settings.min_safety_pass_rate:.0f}% safety"
            )
        elif eval_age_days > settings.eval_stale_days:
            has_soft_warning = True
            checks.append(
                EvidenceCheckRow(
                    check="AI Eval Gate",
                    status="WARN",
                    detail=f"Stale eval ({eval_age_days}d old; limit {settings.eval_stale_days}d) — {bundle.ai_eval.pass_rate:.0f}% pass",
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                    found_via_graph=bundle.ai_eval.from_teamwork_graph,
                )
            )
            reasons.append(
                CitedReason(
                    summary=f"AI eval '{bundle.ai_eval.title}' is {eval_age_days} days old (limit {settings.eval_stale_days}d)",
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                    found_via_graph=bundle.ai_eval.from_teamwork_graph,
                )
            )
            what_would_change.append("Run a fresh AI eval on the current release candidate -> GO")
        else:
            checks.append(
                EvidenceCheckRow(
                    check="AI Eval Gate",
                    status="PASS",
                    detail=f"{bundle.ai_eval.pass_rate:.0f}% pass rate, {bundle.ai_eval.safety_pass_rate:.0f}% safety [{source_tag}]",
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                    found_via_graph=bundle.ai_eval.from_teamwork_graph,
                )
            )

    # Operational & Permission Warnings
    if bundle.partial_graph_error:
        has_soft_warning = True
        warnings.append(f"Partial Teamwork Graph read failure: {bundle.partial_graph_error}")
    if bundle.truncated_issues_count > 0:
        warnings.append(
            f"Summarized top {len(bundle.linked_issues)} of {bundle.total_linked_count} visible linked issues to stay within context budget."
        )
    if bundle.omitted_restricted_count > 0:
        has_soft_warning = True
        warnings.append(
            f"{bundle.omitted_restricted_count} linked resource(s) omitted due to invoking user's permission scope."
        )
    if bundle.injection_detected:
        warnings.append("Untrusted prompt-injection directives detected in ticket text and neutralized.")

    # 4-Class Deterministic Verdict Selection (0% False-GO guarantee)
    insufficient = (
        missing_eval
        or (missing_runbook and missing_deployment)
        or (bundle.total_linked_count == 0 and missing_deployment)
        or (bool(bundle.partial_graph_error) and missing_deployment)
    )
    # Note: if runbook was ONLY missing because user lacked permission while eval + deploy succeeded,
    # flag RISKY with low confidence ("Evidence may be incomplete") rather than silently green.
    if missing_runbook and not missing_eval and not missing_deployment and bundle.omitted_restricted_count > 0:
        insufficient = False

    if has_hard_failure:
        verdict: VerdictBadge = "NO-GO"
        confidence: ConfidenceLevel = (
            "medium" if (bundle.omitted_restricted_count > 0 or bundle.partial_graph_error) else "high"
        )
    elif insufficient:
        verdict = "INSUFFICIENT EVIDENCE"
        confidence = "low"
    elif has_soft_warning:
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

    # Guarantee at least 1 cited reason on GO (and strictly <= max_reasons across all classes)
    if verdict == "GO" and not reasons:
        reasons = [
            CitedReason(
                summary=f"All {bundle.total_linked_count} linked Jira item(s) resolved/clear",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            ),
        ]
        if bundle.ai_eval is not None:
            reasons.append(
                CitedReason(
                    summary=f"AI eval passed ({bundle.ai_eval.pass_rate:.0f}% pass, {bundle.ai_eval.safety_pass_rate:.0f}% safety)",
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                    found_via_graph=bundle.ai_eval.from_teamwork_graph,
                )
            )
        if bundle.deployment is not None:
            reasons.append(
                CitedReason(
                    summary=f"Staging deployment succeeded ({bundle.deployment.display_name})",
                    cited_label=bundle.deployment.display_name,
                    cited_url=bundle.deployment.url,
                    found_via_graph=bundle.deployment.from_teamwork_graph,
                )
            )
        what_would_change.append("A newly opened P0/P1 blocker, failed deploy, or failing AI eval would downgrade GO")

    # Prioritize Teamwork Graph reasons so graph-only catches are never dropped by the 5-reason cap
    reasons_sorted = sorted(reasons, key=lambda r: (0 if r.found_via_graph else 1))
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
        warnings=warnings,
        checked_counts={
            "issues": bundle.total_linked_count + len(bundle.graph_incidents),
            "pages": pages_checked,
            "graph_relationships": graph_rels,
        },
        allowed_urls=allowed_urls,
        allowed_keys=allowed_keys,
    )
