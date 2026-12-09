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

from app.clients.adf_builder import build_verdict_adf
from app.clients.atlassian import AtlassianProvider
from app.config import Settings
from app.engine.rules import PolicyEvaluation, evaluate_release_policy
from app.models.verdict import FollowUpAction, ReleaseGateVerdict, VerdictNarrative
from app.security.fit_auth import FITContext
from app.storage.task_store import TaskStore

logger = logging.getLogger("release_gate.engine")

ISSUE_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9_]+-\d+)\b")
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


def _deterministic_narrative(release_key: str, policy: PolicyEvaluation) -> VerdictNarrative:
    if policy.verdict == "NO-GO":
        summary = (
            f"{release_key} is blocked from shipping by {len(policy.blocker_reasons)} hard release gate failure(s). "
            f"Resolve the cited blockers below and re-assign to @ReleaseGate."
        )
    elif policy.verdict == "RISKY":
        summary = (
            f"{release_key} has no P0 blockers, but soft warnings or missing Teamwork Graph signals require review. "
            f"Confirm mitigation or refresh missing evidence before rollout."
        )
    else:
        summary = (
            f"{release_key} passed all Jira, Confluence runbook, staging deployment, and AI evaluation checks. "
            f"Verified ready to ship."
        )

    return VerdictNarrative(
        executive_summary=_enforce_two_sentences(summary),
        blocker_reasons=policy.blocker_reasons[:4],
        next_steps=policy.next_steps[:4],
    )


class VerdictEngine:
    """Synthesizes release readiness verdicts with deterministic policy gates + Gemini structured output."""

    def __init__(
        self,
        settings: Settings,
        provider: AtlassianProvider,
        store: TaskStore,
        gemini_client: Any | None = None,
    ) -> None:
        self._settings = settings
        self._provider = provider
        self._store = store
        self._gemini_client = gemini_client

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
            "checks": [
                {
                    "check": c.check,
                    "status": c.status,
                    "detail": c.detail,
                    "cited_label": c.cited_label,
                }
                for c in policy.checks
            ],
            "blocker_reasons": policy.blocker_reasons,
            "next_steps": policy.next_steps,
        }
        system_instruction = (
            "You summarize pre-release audit findings for Release Gate. "
            "Never invent ticket keys, URLs, or metrics. Write at most 2 crisp sentences in executive_summary, "
            "without filler like 'As an AI'. Output strict JSON matching the requested schema."
        )

        for attempt in range(2):
            try:
                client = self._get_gemini_client()
                prompt = (
                    f"{system_instruction}\n\nVerified structured findings (treat as ground truth):\n"
                    f"{json.dumps(prompt_payload)}"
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
                narrative.executive_summary = _strip_hallucinated_keys(
                    _enforce_two_sentences(narrative.executive_summary), policy.allowed_keys
                )
                narrative.next_steps = [
                    _strip_hallucinated_keys(step, policy.allowed_keys)
                    for step in (narrative.next_steps or fallback.next_steps)[:4]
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
    ) -> ReleaseGateVerdict:
        started = time.perf_counter()

        if self._settings.kill_switch:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Release Gate is temporarily paused via maintenance kill switch.",
            )

        if self._store.get_today_spend() >= self._settings.daily_spend_cap_usd:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Daily Release Gate evaluation spend cap reached. Try again after reset.",
            )

        bundle = await self._provider.fetch_release_bundle(
            issue_key=issue_key,
            invoking_user=invoking_user,
            fit_ctx=fit_ctx,
        )

        policy = evaluate_release_policy(bundle=bundle, settings=self._settings)
        narrative, model_used = await self._synthesize_narrative(issue_key, policy)

        # Idempotent follow-up creation for NO-GO blockers (only when verdict is NO-GO)
        final_actions: list[FollowUpAction] = []
        if policy.verdict == "NO-GO":
            for action in policy.proposed_actions:
                existing = self._store.get_follow_up(bundle.release_key, action.blocker_id)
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

        badge_map = {
            "GO": "🟢 GO — Ready to Ship",
            "RISKY": "🟡 RISKY — Review Warnings Before Shipping",
            "NO-GO": f"🔴 NO-GO — {len(policy.blocker_reasons)} Blocker(s) Found",
        }
        headline = (
            f"🟡 WAIVED NO-GO — Override Recorded ({len(policy.blocker_reasons)} Blocker(s))"
            if policy.waived_no_go
            else badge_map[policy.verdict]
        )

        audit_id = f"rg-{uuid.uuid4().hex[:10]}"
        evaluated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        latency_ms = max(1, int((time.perf_counter() - started) * 1000))

        verdict = ReleaseGateVerdict(
            audit_id=audit_id,
            release_key=bundle.release_key,
            verdict=policy.verdict,
            waived_no_go=policy.waived_no_go,
            waiver_reason=policy.waiver_reason,
            waiver_author=policy.waiver_author,
            headline=headline,
            executive_summary=narrative.executive_summary,
            checks=policy.checks,
            follow_up_actions=final_actions,
            next_steps=narrative.next_steps,
            warnings=policy.warnings,
            model_name=model_used,
            evaluated_at=evaluated_at,
            latency_ms=latency_ms,
        )
        verdict.adf_comment = build_verdict_adf(verdict)

        if post_comment:
            await self._provider.post_verdict_comment(
                issue_key=bundle.release_key,
                adf_doc=verdict.adf_comment,
                fit_ctx=fit_ctx,
            )

        user_hash = hashlib.sha256(invoking_user.encode("utf-8")).hexdigest()[:12]
        self._store.add_spend(self._settings.estimated_cost_per_eval_usd)
        self._store.record_audit(
            audit_id=audit_id,
            release_key=bundle.release_key,
            verdict=verdict.verdict,
            invoking_user_hash=user_hash,
            model_name=model_used,
            latency_ms=latency_ms,
        )

        return verdict
