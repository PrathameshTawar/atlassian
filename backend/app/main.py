from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.clients.atlassian import AtlassianProvider, FixtureAtlassianProvider, LiveAtlassianProvider
from app.config import Settings, get_settings
from app.engine.verdict_engine import VerdictEngine
from app.models.a2a import JsonRpcError, JsonRpcRequest, JsonRpcResponse, extract_issue_context
from app.models.verdict import ReleaseGateVerdict
from app.security.fit_auth import FITContext, FITVerifier
from app.security.rate_limit import SiteRateLimiter
from app.storage.task_store import TaskStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("release_gate.api")


class DirectEvaluateRequest(BaseModel):
    issue_key: str = Field(min_length=1, max_length=64)
    invoking_user: str | None = None
    post_comment: bool = True
    create_follow_up_tasks: bool | None = None


class DemoSeedRequest(BaseModel):
    action: Literal["seed", "resolve_blocker", "update_eval"] = "seed"
    release_key: str | None = None
    blocker_key: str | None = None
    pass_rate: float | None = None
    safety_pass_rate: float | None = None


def create_app(
    settings: Settings | None = None,
    jwks_fetcher: Any = None,
    provider: AtlassianProvider | None = None,
    gemini_client: Any = None,
) -> FastAPI:
    cfg = settings or get_settings()
    cfg.validate_startup()

    store = TaskStore(cfg.sqlite_db_path)
    store.recover_interrupted_tasks()
    store.purge_expired_task_payloads(cfg.data_retention_days)

    resolved_provider: AtlassianProvider = provider or (
        LiveAtlassianProvider(cfg) if cfg.provider_mode == "live" else FixtureAtlassianProvider(cfg)
    )
    verifier = FITVerifier(cfg, jwks_fetcher=jwks_fetcher)
    rate_limiter = SiteRateLimiter(cfg.per_site_rate_limit_per_minute)
    engine = VerdictEngine(
        settings=cfg,
        provider=resolved_provider,
        store=store,
        gemini_client=gemini_client,
        rate_limiter=rate_limiter,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            store.close()

    app = FastAPI(
        title="Release Gate Remote Agent",
        version="0.3.0",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.store = store
    app.state.provider = resolved_provider
    app.state.verifier = verifier
    app.state.rate_limiter = rate_limiter
    app.state.engine = engine

    async def require_fit(request: Request) -> FITContext:
        return await verifier.verify_request(request)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "paused" if cfg.kill_switch else "ok",
            "provider_mode": cfg.provider_mode,
            "llm_mode": cfg.llm_mode,
            "rules_version": cfg.rules_version,
            "auto_create_followups": cfg.auto_create_followups,
            "data_retention_days": cfg.data_retention_days,
            "today_spend_usd": round(store.get_today_spend(), 4),
            "daily_spend_cap_usd": cfg.daily_spend_cap_usd,
        }

    @app.post("/a2a/json-rpc", response_model=None)
    async def a2a_json_rpc(
        rpc: JsonRpcRequest,
        fit_ctx: FITContext = Depends(require_fit),
    ) -> JsonRpcResponse | StreamingResponse:
        method = rpc.method.strip()

        if method in ("tasks/get", "GetTask"):
            task_id = str(rpc.params.get("id") or rpc.params.get("taskId") or "").strip()
            if not task_id:
                return JsonRpcResponse(
                    id=rpc.id,
                    error=JsonRpcError(code=-32602, message="Missing task id parameter."),
                )
            task = store.get_task(task_id)
            if not task:
                return JsonRpcResponse(
                    id=rpc.id,
                    error=JsonRpcError(code=-32004, message=f"Task '{task_id}' not found."),
                )
            return JsonRpcResponse(
                id=rpc.id,
                result={
                    "id": task["task_id"],
                    "contextId": task["context_id"],
                    "status": {"state": task["state"]},
                    "artifacts": [
                        {
                            "name": "release-evidence-card",
                            "parts": [{"kind": "data", "data": task["result"]}],
                        }
                    ]
                    if task["result"]
                    else [],
                },
            )

        if method not in ("message/send", "SendMessage", "message/stream", "SendStreamingMessage"):
            return JsonRpcResponse(
                id=rpc.id,
                error=JsonRpcError(code=-32601, message=f"Unsupported A2A method '{method}'."),
            )

        extracted = extract_issue_context(rpc.params)
        if extracted.work_item_restricted:
            return JsonRpcResponse(
                id=rpc.id,
                error=JsonRpcError(
                    code=-32003,
                    message="Work item context is restricted for the invoking user.",
                ),
            )
        if not extracted.issue_key:
            return JsonRpcResponse(
                id=rpc.id,
                error=JsonRpcError(
                    code=-32602,
                    message="Could not determine Jira issueKey from A2A message metadata or text.",
                ),
            )

        issue_key = extracted.issue_key
        invoking_user = fit_ctx.principal_account_id or extracted.user_hint or "anonymous-user"
        task_id = f"task-{uuid.uuid4().hex[:12]}"
        context_id = str(
            (rpc.params.get("message") or {}).get("contextId")
            or rpc.params.get("contextId")
            or issue_key
        )

        store.upsert_task(
            task_id=task_id,
            context_id=context_id,
            release_key=issue_key,
            state="TASK_STATE_WORKING",
        )

        if method in ("message/stream", "SendStreamingMessage"):

            async def _sse_stream() -> AsyncIterator[str]:
                for step_text in (
                    f"Reading Jira issues for {issue_key}...",
                    "Querying Teamwork Graph and Confluence evaluation pages...",
                ):
                    progress_event = {
                        "jsonrpc": "2.0",
                        "id": rpc.id,
                        "result": {
                            "id": task_id,
                            "contextId": context_id,
                            "status": {
                                "state": "TASK_STATE_WORKING",
                                "message": {"role": "agent", "parts": [{"kind": "text", "text": step_text}]},
                            },
                        },
                    }
                    yield f"data: {json.dumps(progress_event)}\n\n"

                try:
                    verdict = await engine.evaluate_release(
                        issue_key=issue_key,
                        invoking_user=invoking_user,
                        fit_ctx=fit_ctx,
                        post_comment=True,
                    )
                except HTTPException as exc:
                    store.upsert_task(
                        task_id=task_id,
                        context_id=context_id,
                        release_key=issue_key,
                        state="TASK_STATE_FAILED",
                        error_message=str(exc.detail),
                    )
                    err_event = {
                        "jsonrpc": "2.0",
                        "id": rpc.id,
                        "error": {"code": -32000, "message": str(exc.detail)},
                    }
                    yield f"data: {json.dumps(err_event)}\n\n"
                    return

                verdict_dict = verdict.model_dump()
                store.upsert_task(
                    task_id=task_id,
                    context_id=context_id,
                    release_key=issue_key,
                    state="TASK_STATE_COMPLETED",
                    evidence_ids=verdict.retrieved_evidence_ids,
                    result=verdict_dict,
                )
                done_event = {
                    "jsonrpc": "2.0",
                    "id": rpc.id,
                    "result": {
                        "id": task_id,
                        "contextId": context_id,
                        "status": {
                            "state": "TASK_STATE_COMPLETED",
                            "message": {
                                "role": "agent",
                                "parts": [
                                    {"kind": "text", "text": f"{verdict.headline}\n{verdict.executive_summary}"}
                                ],
                            },
                        },
                        "artifacts": [
                            {"name": "release-evidence-card", "parts": [{"kind": "data", "data": verdict_dict}]}
                        ],
                    },
                }
                yield f"data: {json.dumps(done_event)}\n\n"

            return StreamingResponse(_sse_stream(), media_type="text/event-stream")

        try:
            verdict = await engine.evaluate_release(
                issue_key=issue_key,
                invoking_user=invoking_user,
                fit_ctx=fit_ctx,
                post_comment=True,
            )
        except HTTPException as exc:
            store.upsert_task(
                task_id=task_id,
                context_id=context_id,
                release_key=issue_key,
                state="TASK_STATE_FAILED",
                error_message=str(exc.detail),
            )
            return JsonRpcResponse(
                id=rpc.id,
                error=JsonRpcError(code=-32000, message=str(exc.detail)),
            )

        verdict_dict = verdict.model_dump()
        store.upsert_task(
            task_id=task_id,
            context_id=context_id,
            release_key=issue_key,
            state="TASK_STATE_COMPLETED",
            evidence_ids=verdict.retrieved_evidence_ids,
            result=verdict_dict,
        )

        return JsonRpcResponse(
            id=rpc.id,
            result={
                "id": task_id,
                "contextId": context_id,
                "status": {
                    "state": "TASK_STATE_COMPLETED",
                    "message": {
                        "role": "agent",
                        "parts": [
                            {
                                "kind": "text",
                                "text": f"{verdict.headline}\n{verdict.executive_summary}",
                            }
                        ],
                    },
                },
                "artifacts": [
                    {
                        "name": "release-evidence-card",
                        "parts": [{"kind": "data", "data": verdict_dict}],
                    }
                ],
            },
        )

    @app.post("/api/v1/evaluate", response_model=ReleaseGateVerdict)
    async def evaluate_direct(
        payload: DirectEvaluateRequest,
        fit_ctx: FITContext = Depends(require_fit),
    ) -> ReleaseGateVerdict:
        invoking_user = fit_ctx.principal_account_id or payload.invoking_user or "anonymous-user"
        return await engine.evaluate_release(
            issue_key=payload.issue_key.strip().upper(),
            invoking_user=invoking_user,
            fit_ctx=fit_ctx,
            post_comment=payload.post_comment,
            create_follow_up_tasks=payload.create_follow_up_tasks,
        )

    @app.get("/api/v1/tasks/{task_id}")
    async def get_task(
        task_id: str,
        _: FITContext = Depends(require_fit),
    ) -> dict[str, Any]:
        task = store.get_task(task_id)
        if not task:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
        return task

    @app.post("/api/v1/maintenance/purge")
    async def purge_expired(_: FITContext = Depends(require_fit)) -> dict[str, Any]:
        purged = store.purge_expired_task_payloads(cfg.data_retention_days)
        return {"purged_payloads": purged, "retention_days": cfg.data_retention_days}

    @app.post("/api/v1/demo/seed")
    async def demo_seed(
        req: DemoSeedRequest,
        _: FITContext = Depends(require_fit),
    ) -> dict[str, Any]:
        if not isinstance(resolved_provider, FixtureAtlassianProvider):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Demo fixture mutations are only available in PROVIDER_MODE=fixture.",
            )

        if req.action == "seed":
            keys = resolved_provider.seed_demo_data()
            return {"status": "seeded", "releases": keys}

        if req.action == "resolve_blocker":
            if not req.release_key or not req.blocker_key:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="release_key and blocker_key are required.",
                )
            ok = resolved_provider.resolve_blocker(req.release_key, req.blocker_key)
            return {"status": "updated" if ok else "not_found"}

        if req.action == "update_eval":
            if not req.release_key or req.pass_rate is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="release_key and pass_rate are required.",
                )
            ok = resolved_provider.update_ai_eval(
                req.release_key,
                pass_rate=req.pass_rate,
                safety_pass_rate=req.safety_pass_rate or 100.0,
            )
            return {"status": "updated" if ok else "not_found"}

        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported action.")

    return app


app = create_app()
