from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from app.config import Settings
from app.models.evidence import JiraIssueEvidence, ReleaseEvidenceBundle
from app.models.verdict import EvidenceCheckRow, FollowUpAction, VerdictBadge

RESOLVED_STATUSES = {"done", "closed", "resolved", "completed", "mitigated"}
HARD_BLOCKER_PRIORITIES = {"p0", "highest", "critical", "blocker"}
INCIDENT_BLOCKER_PRIORITIES = {"p0", "p1", "highest", "high", "critical"}
SOFT_WARNING_PRIORITIES = {"p2", "medium"}


@dataclass
class PolicyEvaluation:
    verdict: VerdictBadge
    waived_no_go: bool
    waiver_reason: str | None
    waiver_author: str | None
    checks: list[EvidenceCheckRow]
    proposed_actions: list[FollowUpAction]
    blocker_reasons: list[str]
    next_steps: list[str]
    warnings: list[str]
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
    return prio in SOFT_WARNING_PRIORITIES or prio in {"p1", "high"}


def evaluate_release_policy(
    bundle: ReleaseEvidenceBundle,
    settings: Settings,
    now: datetime | None = None,
) -> PolicyEvaluation:
    """Apply deterministic, injection-proof release readiness rules to sanitized evidence."""
    current_time = now or datetime.now(timezone.utc)
    checks: list[EvidenceCheckRow] = []
    proposed_actions: list[FollowUpAction] = []
    blocker_reasons: list[str] = []
    next_steps: list[str] = []
    warnings: list[str] = []

    allowed_urls: set[str] = {bundle.release_url}
    allowed_keys: set[str] = {bundle.release_key}

    hard_blockers: list[JiraIssueEvidence] = []
    soft_issues: list[JiraIssueEvidence] = []

    for issue in bundle.linked_issues:
        allowed_urls.add(issue.url)
        allowed_keys.add(issue.key)
        if _is_hard_blocker(issue):
            hard_blockers.append(issue)
        elif _is_soft_issue(issue):
            soft_issues.append(issue)

    has_hard_failure = False
    has_soft_warning = False

    # 1. Jira Blockers & Active Incidents Check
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
            )
        )
        for blocker in hard_blockers:
            reason = f"{blocker.key} ({blocker.priority} {blocker.issue_type}) is {blocker.status}: {blocker.summary}"
            blocker_reasons.append(reason)
            proposed_actions.append(
                FollowUpAction(
                    blocker_id=f"jira:{blocker.key}",
                    title=f"Resolve blocker {blocker.key}: {blocker.summary[:80]}",
                    owner=blocker.owner or "Unassigned Release Owner",
                    owner_account_id=blocker.owner_account_id,
                    priority="Highest",
                )
            )
        next_steps.append(f"Resolve open blocker(s) ({', '.join(b.key for b in hard_blockers)}) and re-assign to @ReleaseGate.")
    elif soft_issues:
        has_soft_warning = True
        lead = soft_issues[0]
        checks.append(
            EvidenceCheckRow(
                check="Jira Blockers & Incidents",
                status="WARN",
                detail=f"{len(soft_issues)} open medium/high non-P0 issue(s)",
                cited_label=f"{lead.key} ({lead.priority})",
                cited_url=lead.url,
            )
        )
        next_steps.append(f"Review open issue {lead.key} or confirm ship-with-known-issue sign-off.")
    elif bundle.total_linked_count == 0:
        has_soft_warning = True
        checks.append(
            EvidenceCheckRow(
                check="Jira Blockers & Incidents",
                status="MISSING",
                detail="No linked Jira work items found on release",
                cited_label=bundle.release_key,
                cited_url=bundle.release_url,
            )
        )
        next_steps.append("Link scope tickets or confirm this release has zero child work items.")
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
        has_soft_warning = True
        checks.append(
            EvidenceCheckRow(
                check="Confluence Runbook",
                status="MISSING",
                detail="No linked Confluence release runbook found",
                cited_label="No runbook linked",
                cited_url=None,
            )
        )
        next_steps.append("Attach an up-to-date Confluence release runbook before shipping.")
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
                )
            )
            next_steps.append("Unarchive or replace the release runbook with an active page.")
        elif age_days > settings.runbook_stale_days:
            has_soft_warning = True
            checks.append(
                EvidenceCheckRow(
                    check="Confluence Runbook",
                    status="WARN",
                    detail=f"Stale runbook (last updated {age_days} days ago; limit {settings.runbook_stale_days}d)",
                    cited_label=bundle.runbook.title,
                    cited_url=bundle.runbook.url,
                )
            )
            next_steps.append(f"Review and refresh '{bundle.runbook.title}' (last updated {age_days}d ago).")
        else:
            checks.append(
                EvidenceCheckRow(
                    check="Confluence Runbook",
                    status="PASS",
                    detail=f"Fresh runbook (updated {age_days}d ago)",
                    cited_label=bundle.runbook.title,
                    cited_url=bundle.runbook.url,
                )
            )

    # 3. Teamwork Graph: Staging Deployment Check
    if bundle.deployment is None:
        has_soft_warning = True
        checks.append(
            EvidenceCheckRow(
                check="Staging Deployment (Graph)",
                status="MISSING",
                detail="No staging deployment ingested in Teamwork Graph",
                cited_label="Missing deployment signal",
                cited_url=None,
            )
        )
        next_steps.append("Run staging deployment and sync Teamwork Graph signal.")
    else:
        allowed_urls.add(bundle.deployment.url)
        if bundle.deployment.state == "failed":
            has_hard_failure = True
            checks.append(
                EvidenceCheckRow(
                    check="Staging Deployment (Graph)",
                    status="FAIL",
                    detail=f"{bundle.deployment.environment} deployment failed",
                    cited_label=bundle.deployment.display_name,
                    cited_url=bundle.deployment.url,
                )
            )
            blocker_reasons.append(f"Staging deployment '{bundle.deployment.display_name}' failed.")
            proposed_actions.append(
                FollowUpAction(
                    blocker_id=f"deploy:{bundle.deployment.external_id}",
                    title=f"Fix failed staging deployment ({bundle.deployment.display_name})",
                    owner="Release Manager",
                    priority="Highest",
                )
            )
        elif bundle.deployment.state == "in_progress":
            has_soft_warning = True
            checks.append(
                EvidenceCheckRow(
                    check="Staging Deployment (Graph)",
                    status="WARN",
                    detail="Staging deployment still in progress",
                    cited_label=bundle.deployment.display_name,
                    cited_url=bundle.deployment.url,
                )
            )
            next_steps.append("Wait for staging deployment to finish before production rollout.")
        else:
            checks.append(
                EvidenceCheckRow(
                    check="Staging Deployment (Graph)",
                    status="PASS",
                    detail="Staging deployment succeeded",
                    cited_label=bundle.deployment.display_name,
                    cited_url=bundle.deployment.url,
                )
            )

    # 4. Teamwork Graph: AI Evaluation Suite Check
    if bundle.ai_eval is None:
        has_soft_warning = True
        checks.append(
            EvidenceCheckRow(
                check="AI Eval Gate (Graph)",
                status="MISSING",
                detail="No AI evaluation report linked in Teamwork Graph",
                cited_label="Missing eval signal",
                cited_url=None,
            )
        )
        next_steps.append("Run AI evaluation suite and ingest results into Teamwork Graph.")
    else:
        allowed_urls.add(bundle.ai_eval.url)
        eval_ok = (
            bundle.ai_eval.pass_rate >= settings.min_eval_pass_rate
            and bundle.ai_eval.safety_pass_rate >= settings.min_safety_pass_rate
        )
        if not eval_ok:
            has_hard_failure = True
            checks.append(
                EvidenceCheckRow(
                    check="AI Eval Gate (Graph)",
                    status="FAIL",
                    detail=(
                        f"Pass rate {bundle.ai_eval.pass_rate:.0f}% (min {settings.min_eval_pass_rate:.0f}%), "
                        f"Safety {bundle.ai_eval.safety_pass_rate:.0f}% (min {settings.min_safety_pass_rate:.0f}%)"
                    ),
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                )
            )
            blocker_reasons.append(
                f"AI Eval '{bundle.ai_eval.title}' failed threshold ({bundle.ai_eval.pass_rate:.0f}% pass, {bundle.ai_eval.safety_pass_rate:.0f}% safety)."
            )
            proposed_actions.append(
                FollowUpAction(
                    blocker_id=f"eval:{bundle.ai_eval.external_id}",
                    title=f"Remediate AI eval regression ({bundle.ai_eval.pass_rate:.0f}% pass rate)",
                    owner="AI Quality Owner",
                    priority="Highest",
                )
            )
        else:
            checks.append(
                EvidenceCheckRow(
                    check="AI Eval Gate (Graph)",
                    status="PASS",
                    detail=f"{bundle.ai_eval.pass_rate:.0f}% pass rate, {bundle.ai_eval.safety_pass_rate:.0f}% safety",
                    cited_label=bundle.ai_eval.title,
                    cited_url=bundle.ai_eval.url,
                )
            )

    # Operational warnings (never leak restricted titles/keys)
    if bundle.partial_graph_error:
        has_soft_warning = True
        warnings.append(f"Partial Teamwork Graph read failure: {bundle.partial_graph_error}")
    if bundle.truncated_issues_count > 0:
        warnings.append(
            f"Summarized top {len(bundle.linked_issues)} of {bundle.total_linked_count} visible linked issues to stay within context budget."
        )
    if bundle.omitted_restricted_count > 0:
        warnings.append(
            f"{bundle.omitted_restricted_count} linked resource(s) omitted due to invoking user's permission scope."
        )
    if bundle.injection_detected:
        warnings.append("Untrusted prompt-injection directives detected in ticket text and neutralized.")

    verdict: VerdictBadge = "NO-GO" if has_hard_failure else ("RISKY" if has_soft_warning else "GO")

    waived_no_go = False
    waiver_reason = None
    waiver_author = None
    if verdict == "NO-GO" and bundle.override is not None:
        waived_no_go = True
        waiver_reason = bundle.override.reason
        waiver_author = bundle.override.author

    if not next_steps and verdict == "GO":
        next_steps.append("Cleared for release. Proceed with standard rollout checklist.")

    return PolicyEvaluation(
        verdict=verdict,
        waived_no_go=waived_no_go,
        waiver_reason=waiver_reason,
        waiver_author=waiver_author,
        checks=checks,
        proposed_actions=proposed_actions,
        blocker_reasons=blocker_reasons,
        next_steps=next_steps,
        warnings=warnings,
        allowed_urls=allowed_urls,
        allowed_keys=allowed_keys,
    )
