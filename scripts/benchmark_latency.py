"""Measure Day-8 20-issue release latency SLOs over real local HTTP + SSE sockets.

Verifies:
- First SSE progress frame p95 <= 5000 ms
- End-to-end verdict p50 <= 30000 ms
- End-to-end verdict p95 <= 60000 ms
"""

from __future__ import annotations

import asyncio
import json
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


def _make_20_issue_scenario() -> dict[str, Any]:
    return {
        "project_key": "REL",
        "summary": "Release 2.8 — 20-issue latency benchmark",
        "status": "In Progress",
        "url": "https://demo.atlassian.net/browse/REL-208",
        "linked_issues": [
            {
                "key": f"LAT-{i}",
                "summary": f"Work item {i}",
                "issue_type": "Task",
                "priority": "Medium",
                "status": "Done",
                "url": f"https://demo.atlassian.net/browse/LAT-{i}",
            }
            for i in range(20)
        ],
        "runbook": {
            "page_id": "rb-lat-20",
            "title": "Latency Benchmark Runbook",
            "url": "https://demo.atlassian.net/wiki/spaces/ENG/pages/888",
            "updated_at": "2026-12-09T10:00:00+00:00",
        },
        "deployment": {
            "external_id": "deploy-lat-20",
            "display_name": "Staging Deploy #888",
            "environment": "staging",
            "state": "successful",
            "url": "https://ci.example.com/deployments/888",
            "updated_at": "2026-12-10T10:00:00+00:00",
        },
        "ai_eval": {
            "external_id": "eval-lat-20",
            "title": "Latency Benchmark Eval",
            "pass_rate": 96.0,
            "safety_pass_rate": 100.0,
            "source_type": "confluence_page",
            "url": "https://demo.atlassian.net/wiki/spaces/EVAL/pages/889",
            "updated_at": "2026-12-10T10:00:00+00:00",
        },
    }


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, int(pct * (len(sorted_vals) - 1)))
    return sorted_vals[idx]


async def _run_benchmark() -> int:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(priv.public_key()))
    pub_jwk["kid"] = "bench-key-1"
    pub_jwk["use"] = "sig"
    pub_jwk["alg"] = "RS256"

    async def _jwks() -> dict[str, Any]:
        return {"keys": [pub_jwk]}

    now = int(time.time())
    fit = jwt.encode(
        {
            "iss": "forge/invocation-token",
            "aud": "ari:cloud:ecosystem::app/bench-app-id",
            "principal": "bench-lead",
            "iat": now,
            "nbf": now,
            "exp": now + 300,
            "app": {"id": "ari:cloud:ecosystem::app/bench-app-id", "installationId": "bench-cloud"},
            "context": {"cloudId": "bench-cloud", "accountId": "bench-lead"},
        },
        priv,
        algorithm="RS256",
        headers={"kid": "bench-key-1"},
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "bench.db")
        settings = Settings(
            app_env="local",
            provider_mode="fixture",
            llm_mode="mock",
            forge_app_id="bench-app-id",
            sqlite_db_path=db_path,
            fixtures_path=str(BACKEND_DIR / "fixtures" / "demo_scenarios.json"),
            per_site_rate_limit_per_minute=200,
        )
        app = create_app(settings=settings, jwks_fetcher=_jwks)
        app.state.provider._scenarios["REL-208"] = _make_20_issue_scenario()

        port = 18089
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        try:
            base_url = f"http://127.0.0.1:{port}"
            headers = {"Authorization": f"Bearer {fit}"}
            async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
                server_ready = False
                for _ in range(50):
                    try:
                        r = await client.get(f"{base_url}/healthz")
                        if r.status_code == 204:
                            server_ready = True
                            break
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(0.1)
                if not server_ready:
                    raise RuntimeError(f"Benchmark server did not become ready on {base_url}/healthz")

                verdict_ms: list[float] = []
                for idx in range(20):
                    t0 = time.perf_counter()
                    resp = await client.post(
                        f"{base_url}/a2a/json-rpc",
                        headers=headers,
                        json={
                            "jsonrpc": "2.0",
                            "id": idx + 1,
                            "method": "SendMessage",
                            "params": {"message": {"parts": [{"text": "Evaluate REL-208"}]}},
                        },
                    )
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    assert resp.status_code == 200
                    body = resp.json()
                    assert body.get("result") is not None, f"Unexpected JSON-RPC error: {body}"
                    verdict_data = body["result"]["task"]["artifacts"][0]["parts"][0]["data"]
                    assert verdict_data["verdict"] == "GO"
                    verdict_ms.append(elapsed)

                first_progress_ms: list[float] = []
                for idx in range(10):
                    t0 = time.perf_counter()
                    first_frame_ms = None
                    async with client.stream(
                        "POST",
                        f"{base_url}/a2a/json-rpc",
                        headers=headers,
                        json={
                            "jsonrpc": "2.0",
                            "id": 100 + idx,
                            "method": "SendStreamingMessage",
                            "params": {"message": {"parts": [{"text": "Evaluate REL-208"}]}},
                        },
                    ) as stream_resp:
                        assert stream_resp.status_code == 200
                        async for line in stream_resp.aiter_lines():
                            if first_frame_ms is None and line.startswith("data: "):
                                first_frame_ms = (time.perf_counter() - t0) * 1000.0
                    assert first_frame_ms is not None
                    first_progress_ms.append(first_frame_ms)

            verdict_sorted = sorted(verdict_ms)
            prog_sorted = sorted(first_progress_ms)
            prog_p95 = _percentile(prog_sorted, 0.95)
            verdict_p50 = statistics.median(verdict_sorted)
            verdict_p95 = _percentile(verdict_sorted, 0.95)

            print(
                json.dumps(
                    {
                        "runs": {"verdict": len(verdict_ms), "streaming": len(first_progress_ms)},
                        "first_progress_p95_ms": round(prog_p95, 2),
                        "verdict_p50_ms": round(verdict_p50, 2),
                        "verdict_p95_ms": round(verdict_p95, 2),
                        "slos_met": (
                            prog_p95 <= 5000.0 and verdict_p50 <= 30000.0 and verdict_p95 <= 60000.0
                        ),
                    },
                    indent=2,
                )
            )
            if prog_p95 > 5000.0 or verdict_p50 > 30000.0 or verdict_p95 > 60000.0:
                return 1
            return 0
        finally:
            server.should_exit = True
            thread.join(timeout=3.0)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_run_benchmark()))
