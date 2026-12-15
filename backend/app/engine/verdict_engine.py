from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, status
from pydantic import ValidationError

from app.clients.adf_builder import build_verdict_adf, build_verdict_markdown
from app.clients.atlassian import AtlassianProvider, ProgressCallback
from app.config import Settings
from app.engine.citation_validator import validate_reason_citations
from app.engine.rules import PolicyEvaluation, evaluate_release_policy
from app.models.verdict import FollowUpAction, ReleaseGateVerdict, VerdictNarrative
from app.security.fit_auth import FITContext
from app.security.rate_limit import SiteRateLimiter
from app.storage.task_store import TaskStore

logger = logging.getLogger("release_gate.engine")

ISSUE_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9_]+-\d+)\b")
URL_IN_TEXT_RE = re.compile(r"https?://[^\s)\]>\"']+", re.IGNORECASE)
METRIC_PCT_RE = re.compile(r"\b(\d+(?:\.\d+)?)%")
AI_FILLER_RE = re.compile(r"^(as an ai[^.,]*[.,]\s*|i am an ai[^.,]*[.,]\s*)", re.IGNORECASE)


def _enforce_two_sentences(text: str) -> str:
    cleaned = AI_FILLER_RE.sub("", text.strip()).strip()
    parts = re.split(r"(?<=[.!?])\s+", cleaned)
    return " ".join(parts[:2]).strip()


def _strip_hallucinated_keys(text: str, allowed_keys: set[str]) -> str:
    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        return key if key in allowed_keys else "[UNVERIFIED-KEY]"

    return ISSUE_KEY_RE.sub(_replace, text)


def _extract_numeric_tokens(text: str) -> set[str]:
    nums: set[str] = set()
    for raw in re.findall(r"\b\d+(?:\.\d+)?\b", text):
        try:
            nums.add(f"{float(raw):g}")
        except ValueError:
            pass
    return nums


def _narrative_has_ungrounded_claims(
    text: str,
    allowed_numbers: set[str],
    allowed_urls: set[str],
) -> bool:
    for url in URL_IN_TEXT_RE.findall(text):
        cleaned_url = url.rstrip(".,;:")
        if cleaned_url not in allowed_urls:
            return True
    for pct_raw in METRIC_PCT_RE.findall(text):
        try:
            pct_norm = f"{float(pct_raw):g}"
        except ValueError:
            continue
        if pct_norm not in allowed_numbers:
            return True
    return False


def _deterministic_narrative(release_key: str, policy: PolicyEvaluation) -> VerdictNarrative:
    if policy.verdict == "NO-GO":
        summary = (
            f"Recommendation: hold {release_key} ({len(policy.open_blocker_keys)} blocking signal(s) found). "
            f"Resolve the cited blockers below before shipping."
        )
    elif policy.verdict == "INSUFFICIENT EVIDENCE":
        summary = (
            f"Cannot verify readiness for {release_key} because required evaluation, issue, or graph evidence is missing. "
            f"Link the missing evidence and re-run instead of guessing."
        )
    elif policy.verdict == "RISKY":
        summary = (
            f"{release_key} has no NO-GO blockers, but cited risks or stale eval data need review. "
            f"Verify the warnings below before proceeding."
        )
    else:
        summary = (
            f"{release_key} passed all visible Jira, eval report, and Teamwork Graph checks. "
            f"Recommended ready to ship."
        )

    return VerdictNarrative(
        executive_summary=_enforce_two_sentences(summary),
        what_would_change=policy.what_would_change[:4],
    )


def _build_change_note(
    previous_state: dict[str, Any] | None,
    new_verdict: str,
    new_blockers: list[str],
) -> tuple[str | None, str | None]:
    if not previous_state:
        return None, None
    prev_verdict = str(previous_state["last_verdict"])
    prev_blockers = set(previous_state.get("open_blockers", []))
    curr_blockers = set(new_blockers)
    resolved = sorted(prev_blockers - curr_blockers)
    added = sorted(curr_blockers - prev_blockers)

    if prev_verdict == new_verdict and not resolved and not added:
        return prev_verdict, None

    details: list[str] = []
    if resolved:
        details.append(f"{', '.join(resolved)} resolved")
    if added:
        details.append(f"{', '.join(added)} newly flagged")

    suffix = f" because {' and '.join(details)}" if details else ""
    return prev_verdict, f"{prev_verdict} -> {new_verdict}{suffix}."


class VerdictEngine:
    """Deterministic policy gates paired with citation validation, rate limits, and bounded Gemini narration."""

    def __init__(
        self,
        settings: Settings,
        provider: AtlassianProvider,
        store: TaskStore,
        gemini_client: Any | None = None,
        rate_limiter: SiteRateLimiter | None = None,
    ) -> None:
        self._settings = settings
        self._provider = provider
        self._store = store
        self._gemini_client = gemini_client
        self._rate_limiter = rate_limiter or SiteRateLimiter(settings.per_site_rate_limit_per_minute)

    def _get_gemini_client(self) -> Any:
        if self._gemini_client is not None:
            return self._gemini_client
        from google import genai

        self._gemini_client = genai.Client(api_key=self._settings.gemini_api_key)
        return self._gemini_client

    async def _synthesize_narrative(
        self,
        release_key: str,
        policy: PolicyEvaluation,
    ) -> tuple[VerdictNarrative, str]:
        fallback = _deterministic_narrative(release_key, policy)
        if self._settings.llm_mode != "gemini" or not self._settings.gemini_api_key:
            return fallback, "deterministic-policy-v1"

        prompt_payload = {
            "release_key": release_key,
            "verdict": policy.verdict,
            "confidence": policy.confidence,
            "reasons": [
                {
                    "evidence_id": r.evidence_id,
                    "summary": r.summary,
                    "cited_label": r.cited_label,
                    "found_via_graph": r.found_via_graph,
                }
                for r in policy.reasons
            ],
            "what_would_change": policy.what_would_change,
        }
        system_instruction = (
            "You write a brief, neutral release recommendation for engineering leads. "
            "Rules already decided the verdict; explain only the retrieved evidence. "
            "Never invent ticket keys, URLs, or metrics. Write <= 2 crisp sentences in executive_summary "
            "with zero filler like 'As an AI'. Output valid JSON matching VerdictNarrative."
        )

        payload_json = json.dumps(prompt_payload)
        allowed_numbers = _extract_numeric_tokens(payload_json)
        for attempt in range(2):
            try:
                client = self._get_gemini_client()
                prompt = (
                    f"{system_instruction}\n\nRetrieved policy evidence:\n"
                    f"{payload_json}"
                )
                if attempt == 1:
                    prompt += "\nReturn strictly valid JSON matching VerdictNarrative with executive_summary <= 280 chars."

                from google.genai import types

                response = await asyncio.wait_for(
                    asyncio.to_thread(
                        client.models.generate_content,
                        model=self._settings.gemini_model,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            temperature=0.1,
                            response_mime_type="application/json",
                            response_schema=VerdictNarrative,
                        ),
                    ),
                    timeout=self._settings.llm_timeout_seconds,
                )
                raw_text = getattr(response, "text", "") or ""
                narrative = VerdictNarrative.model_validate_json(raw_text)
                if _narrative_has_ungrounded_claims(
                    f"{narrative.executive_summary}\n" + "\n".join(narrative.what_would_change),
                    allowed_numbers,
                    policy.allowed_urls,
                ):
                    logger.warning(
                        "Gemini emitted ungrounded metric or unauthorized URL for %s; falling back to template.",
                        release_key,
                    )
                    return fallback, f"{self._settings.gemini_model}-fallback"
                narrative.executive_summary = _strip_hallucinated_keys(
                    _enforce_two_sentences(narrative.executive_summary), policy.allowed_keys
                )
                narrative.what_would_change = [
                    _strip_hallucinated_keys(step, policy.allowed_keys)
                    for step in (narrative.what_would_change or fallback.what_would_change)[:4]
                ]
                return narrative, self._settings.gemini_model
            except (TimeoutError, asyncio.TimeoutError):
                logger.warning("Gemini request timed out on attempt %d for %s", attempt + 1, release_key)
                break
            except (ValidationError, ValueError, Exception) as exc:
                logger.warning("Gemini output repair needed on attempt %d for %s: %s", attempt + 1, release_key, exc)

        return fallback, f"{self._settings.gemini_model}-fallback"

    async def evaluate_release(
        self,
        issue_key: str,
        invoking_user: str,
        fit_ctx: FITContext | None = None,
        post_comment: bool = True,
        create_follow_up_tasks: bool | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> ReleaseGateVerdict:
        started = time.perf_counter()

        if self._settings.kill_switch:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Release Gate is temporarily paused via maintenance kill switch.",
            )

        site_key = (fit_ctx.cloud_id if fit_ctx and fit_ctx.cloud_id else "default")
        self._rate_limiter.check_rate_limit(site_key)

        if self._store.get_today_spend() >= self._settings.daily_spend_cap_usd:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Daily Release Gate evaluation spend cap reached. Try again after reset.",
            )

        bundle = await self._provider.fetch_release_bundle(
            issue_key=issue_key,
            invoking_user=invoking_user,
            fit_ctx=fit_ctx,
            on_progress=on_progress,
        )

        if on_progress is not None:
            await on_progress(f"Applying Verdict Rules v1 & validating citations for {bundle.release_key}...")

        policy = evaluate_release_policy(bundle=bundle, settings=self._settings)
        citation_check = validate_reason_citations(policy.reasons, policy.retrieved_evidence)
        validated_reasons = citation_check.valid_reasons[: self._settings.max_reasons]
        if citation_check.dropped_count > 0:
            policy.warnings.append(
                f"Dropped {citation_check.dropped_count} unverified claim(s) not backed by retrieved evidence."
            )

        if on_progress is not None:
            await on_progress(f"Composing Release Readiness brief ({policy.verdict})...")

        narrative, model_used = await self._synthesize_narrative(issue_key, policy)

        should_create_tasks = (
            self._settings.auto_create_followups
            if create_follow_up_tasks is None
            else create_follow_up_tasks
        )
        final_actions: list[FollowUpAction] = []
        if should_create_tasks and policy.verdict == "NO-GO":
            for action in policy.proposed_actions:
                existing = self._store.get_follow_up(bundle.release_key, action.blocker_id, site_key=site_key)
                if existing:
                    final_actions.append(
                        action.model_copy(
                            update={
                                "created_issue_key": existing["created_issue_key"],
                                "created_issue_url": existing["created_issue_url"],
                                "reused_existing": True,
                            }
                        )
                    )
                else:
                    created_key, created_url = await self._provider.create_follow_up_issue(
                        release_key=bundle.release_key,
                        project_key=bundle.project_key,
                        action=action,
                        fit_ctx=fit_ctx,
                    )
                    self._store.record_follow_up(
                        release_key=bundle.release_key,
                        blocker_id=action.blocker_id,
                        created_issue_key=created_key,
                        created_issue_url=created_url,
                        owner=action.owner,
                        site_key=site_key,
                    )
                    final_actions.append(
                        action.model_copy(
                            update={
                                "created_issue_key": created_key,
                                "created_issue_url": created_url,
                                "reused_existing": False,
                            }
                        )
                    )

        prev_state = self._store.get_last_release_state(bundle.release_key, site_key=site_key)
        previous_verdict, change_note = _build_change_note(
            prev_state, policy.verdict, policy.active_finding_keys
        )

        raw_headline = (
            f"RELEASE GATE | {bundle.release_key} | WAIVED NO-GO (confidence: {policy.confidence})"
            if policy.waived_no_go
            else f"RELEASE GATE | {bundle.release_key} | {policy.verdict} (confidence: {policy.confidence})"
        )
        headline = " ".join(raw_headline.split())

        counts = policy.checked_counts
        trust_note = (
            f"What it read: Checked {counts['issues']} Jira issue(s), {counts['pages']} Confluence page(s), "
            f"{counts['graph_relationships']} Teamwork Graph relationship(s) as your account.\n"
            "What it never touched: Never transitioned Jira issues, triggered deploys, or bypassed user permissions.\n"
            f"What leaves Atlassian: Sanitized findings & evidence IDs only (zero OAuth tokens; "
            f"full payloads purge in {self._settings.data_retention_days} days)."
        )
        top_reason_snippet = (
            "; ".join(" ".join(r.cited_label.split()) for r in validated_reasons[:3])
            if validated_reasons
            else "All checks clear"
        )
        raw_slack = (
            f"Copy for Slack: {bundle.release_key}: {policy.verdict} (confidence: {policy.confidence}). "
            f"{top_reason_snippet}. Details: {bundle.release_url}"
        )
        slack_copy_line = " ".join(raw_slack.split())

        audit_id = f"rg-{uuid.uuid4().hex[:10]}"
        evaluated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        latency_ms = max(1, int((time.perf_counter() - started) * 1000))
        retrieved_ids = sorted(policy.retrieved_evidence.keys())

        verdict = ReleaseGateVerdict(
            audit_id=audit_id,
            release_key=bundle.release_key,
            verdict=policy.verdict,
            confidence=policy.confidence,
            waived_no_go=policy.waived_no_go,
            waiver_reason=policy.waiver_reason,
            waiver_author=policy.waiver_author,
            previous_verdict=previous_verdict,  # type: ignore[arg-type]
            change_note=change_note,
            headline=headline,
            executive_summary=narrative.executive_summary,
            reasons=validated_reasons,
            what_would_change=narrative.what_would_change,
            checks=policy.checks,
            follow_up_actions=final_actions,
            next_steps=narrative.what_would_change,
            warnings=policy.warnings,
            retrieved_evidence_ids=retrieved_ids,
            checked_counts=counts,
            trust_note=trust_note,
            slack_copy_line=slack_copy_line,
            rules_version=self._settings.rules_version,
            model_name=model_used,
            evaluated_at=evaluated_at,
            latency_ms=latency_ms,
        )
        verdict.adf_comment = build_verdict_adf(verdict)
        verdict.markdown_summary = build_verdict_markdown(verdict)

        if post_comment:
            await self._provider.post_verdict_comment(
                issue_key=bundle.release_key,
                adf_doc=verdict.adf_comment,
                fit_ctx=fit_ctx,
            )

        user_hash = hashlib.sha256(invoking_user.encode("utf-8")).hexdigest()[:12]
        self._store.add_spend(self._settings.estimated_cost_per_eval_usd)
        self._store.record_release_state(
            release_key=bundle.release_key,
            verdict=verdict.verdict,
            open_blockers=policy.active_finding_keys,
            site_key=site_key,
        )
        self._store.record_audit(
            audit_id=audit_id,
            release_key=bundle.release_key,
            verdict=verdict.verdict,
            invoking_user_hash=user_hash,
            model_name=model_used,
            latency_ms=latency_ms,
        )

        return verdict
