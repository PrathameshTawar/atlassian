from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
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

    async def _periodic_retention_purge() -> None:
        while True:
            await asyncio.sleep(21600)
            purged = store.purge_expired_task_payloads(cfg.data_retention_days)
            if purged:
                logger.info("Periodic retention purge removed %d expired payload(s).", purged)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        purge_task = asyncio.create_task(_periodic_retention_purge())
        try:
            yield
        finally:
            purge_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await purge_task
            store.recover_interrupted_tasks()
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

    @app.get("/healthz")
    async def healthz() -> Response:
        if not store.ping():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Task store unavailable.",
            )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        db_ok = store.ping()
        if not db_ok:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Task store health check failed.",
            )
        return {
            "status": "paused" if cfg.kill_switch else "ok",
            "db_ok": db_ok,
            "provider_mode": cfg.provider_mode,
            "llm_mode": cfg.llm_mode,
            "rules_version": cfg.rules_version,
            "auto_create_followups": cfg.auto_create_followups,
            "data_retention_days": cfg.data_retention_days,
            "per_site_rate_limit_per_minute": cfg.per_site_rate_limit_per_minute,
            "today_spend_usd": round(store.get_today_spend(), 4),
            "daily_spend_cap_usd": cfg.daily_spend_cap_usd,
        }

    def _build_a2a_message(
        task_id: str,
        context_id: str,
        text: str,
        *,
        v1: bool,
    ) -> dict[str, Any]:
        return {
            "messageId": f"msg-{uuid.uuid4().hex[:10]}",
            "taskId": task_id,
            "contextId": context_id,
            "role": "ROLE_AGENT" if v1 else "agent",
            "parts": [{"kind": "text", "text": text, "mediaType": "text/markdown"}],
        }

    def _verdict_reply_text(verdict_dict: dict[str, Any] | None) -> str | None:
        if not verdict_dict:
            return None
        md = verdict_dict.get("markdown_summary")
        if isinstance(md, str) and md.strip():
            return md
        headline = str(verdict_dict.get("headline", "")).strip()
        summary = str(verdict_dict.get("executive_summary", "")).strip()
        return f"{headline}\n{summary}".strip() or None

    def _build_a2a_task_payload(
        task_id: str,
        context_id: str,
        state: str,
        *,
        message_text: str | None = None,
        verdict_dict: dict[str, Any] | None = None,
        v1: bool = False,
    ) -> dict[str, Any]:
        status_obj: dict[str, Any] = {"state": state}
        resolved_text = message_text or _verdict_reply_text(verdict_dict)
        if resolved_text is not None:
            status_obj["message"] = _build_a2a_message(
                task_id, context_id, resolved_text, v1=v1
            )
        artifact_parts: list[dict[str, Any]] = []
        if verdict_dict:
            artifact_parts.append(
                {
                    "kind": "data",
                    "data": verdict_dict,
                    "mediaType": "application/json",
                }
            )
            if resolved_text:
                artifact_parts.append(
                    {
                        "kind": "text",
                        "text": resolved_text,
                        "mediaType": "text/markdown",
                    }
                )
        artifacts = (
            [
                {
                    "artifactId": f"art-{task_id}",
                    "name": "release-evidence-card",
                    "parts": artifact_parts,
                }
            ]
            if verdict_dict
            else []
        )
        return {
            "id": task_id,
            "contextId": context_id,
            "status": status_obj,
            "artifacts": artifacts,
        }

    @app.post("/a2a/json-rpc", response_model=None)
    async def a2a_json_rpc(
        rpc: JsonRpcRequest,
        fit_ctx: FITContext = Depends(require_fit),
    ) -> JsonRpcResponse | StreamingResponse:
        method = rpc.method.strip()
        is_v1 = method in ("SendMessage", "SendStreamingMessage", "GetTask", "CancelTask")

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
                result=_build_a2a_task_payload(
                    task["task_id"],
                    task["context_id"],
                    task["state"],
                    verdict_dict=task["result"],
                    v1=is_v1,
                ),
            )

        if method in ("tasks/cancel", "CancelTask"):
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
            store.upsert_task(
                task_id=task["task_id"],
                context_id=task["context_id"],
                release_key=task["release_key"],
                state="TASK_STATE_CANCELED",
                result=task["result"],
            )
            return JsonRpcResponse(
                id=rpc.id,
                result=_build_a2a_task_payload(
                    task["task_id"],
                    task["context_id"],
                    "TASK_STATE_CANCELED",
                    message_text="Task canceled.",
                    verdict_dict=task["result"],
                    v1=is_v1,
                ),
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
                queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

                async def _on_progress(step_text: str) -> None:
                    await queue.put(("progress", step_text))

                async def _run_eval() -> None:
                    try:
                        verdict_res = await engine.evaluate_release(
                            issue_key=issue_key,
                            invoking_user=invoking_user,
                            fit_ctx=fit_ctx,
                            post_comment=True,
                            on_progress=_on_progress,
                        )
                        await queue.put(("done", verdict_res))
                    except HTTPException as exc:
                        await queue.put(("http_error", exc))
                    except Exception as exc:  # pragma: no cover - safety net
                        await queue.put(("error", exc))

                eval_task = asyncio.create_task(_run_eval())
                verdict: ReleaseGateVerdict | None = None
                try:
                    while True:
                        kind, payload_val = await queue.get()
                        if kind == "progress":
                            status_payload = {
                                "state": "TASK_STATE_WORKING",
                                "message": _build_a2a_message(
                                    task_id, context_id, str(payload_val), v1=is_v1
                                ),
                            }
                            result_frame = (
                                {
                                    "statusUpdate": {
                                        "taskId": task_id,
                                        "contextId": context_id,
                                        "status": status_payload,
                                        "final": False,
                                    }
                                }
                                if is_v1
                                else {
                                    "id": task_id,
                                    "contextId": context_id,
                                    "status": status_payload,
                                }
                            )
                            yield f"data: {json.dumps({'jsonrpc': '2.0', 'id': rpc.id, 'result': result_frame})}\n\n"
                        elif kind == "http_error":
                            exc = payload_val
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
                        elif kind == "error":
                            err_event = {
                                "jsonrpc": "2.0",
                                "id": rpc.id,
                                "error": {"code": -32000, "message": str(payload_val)},
                            }
                            yield f"data: {json.dumps(err_event)}\n\n"
                            return
                        elif kind == "done":
                            verdict = payload_val
                            break
                finally:
                    if not eval_task.done():
                        eval_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await eval_task

                assert verdict is not None
                verdict_dict = verdict.model_dump()
                store.upsert_task(
                    task_id=task_id,
                    context_id=context_id,
                    release_key=issue_key,
                    state="TASK_STATE_COMPLETED",
                    evidence_ids=verdict.retrieved_evidence_ids,
                    result=verdict_dict,
                )
                task_payload = _build_a2a_task_payload(
                    task_id,
                    context_id,
                    "TASK_STATE_COMPLETED",
                    message_text=verdict.markdown_summary,
                    verdict_dict=verdict_dict,
                    v1=is_v1,
                )
                done_event = {
                    "jsonrpc": "2.0",
                    "id": rpc.id,
                    "result": {"task": task_payload} if is_v1 else task_payload,
                }
                yield f"data: {json.dumps(done_event)}\n\n"

            return StreamingResponse(
                _sse_stream(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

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

        task_payload = _build_a2a_task_payload(
            task_id,
            context_id,
            "TASK_STATE_COMPLETED",
            message_text=verdict.markdown_summary,
            verdict_dict=verdict_dict,
            v1=is_v1,
        )
        return JsonRpcResponse(
            id=rpc.id,
            result={"task": task_payload} if is_v1 else task_payload,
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
