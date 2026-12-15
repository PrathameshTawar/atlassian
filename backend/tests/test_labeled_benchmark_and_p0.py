from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.config import Settings
from app.engine.rules import evaluate_release_policy
from app.models.evidence import ReleaseEvidenceBundle
from tests.conftest import sign_fit_token


def test_labeled_30_release_benchmark_accuracy_and_zero_false_go() -> None:
    fixture_path = Path(__file__).resolve().parents[1] / "fixtures" / "labeled_releases_30.json"
    data = json.loads(fixture_path.read_text(encoding="utf-8"))
    cases = data["cases"]
    assert len(cases) == 30

    settings = Settings()
    fixed_now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)

    exact_matches = 0
    false_go_count = 0
    uncited_reason_count = 0
    over_reason_limit_count = 0

    for item in cases:
        expected = item["expected_verdict"]
        bundle = ReleaseEvidenceBundle.model_validate(item["bundle"])
        policy = evaluate_release_policy(bundle, settings, now=fixed_now)

        if policy.verdict == expected:
            exact_matches += 1
        if expected in ("NO-GO", "INSUFFICIENT EVIDENCE") and policy.verdict == "GO":
            false_go_count += 1
        if len(policy.reasons) > 5:
            over_reason_limit_count += 1
        for reason in policy.reasons:
            if not reason.cited_url or reason.cited_url not in policy.allowed_urls:
                uncited_reason_count += 1

    assert false_go_count == 0
    assert uncited_reason_count == 0
    assert over_reason_limit_count == 0
    assert exact_matches >= 27
    assert exact_matches == 30


async def test_a2a_streaming_sse_progress_and_completion(
    client: httpx.AsyncClient, rsa_keypair
) -> None:
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key, principal="release-mgr")

    resp = await client.post(
        "/a2a/json-rpc",
        headers={"Authorization": f"Bearer {fit}"},
        json={
            "jsonrpc": "2.0",
            "id": 99,
            "method": "message/stream",
            "params": {"message": {"parts": [{"text": "REL-204"}]}},
        },
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")

    frames = [
        json.loads(line[len("data: ") :])
        for line in resp.text.splitlines()
        if line.startswith("data: ")
    ]
    assert len(frames) >= 4
    assert all(f["result"]["status"]["state"] == "TASK_STATE_WORKING" for f in frames[:-1])
    step_texts = [f["result"]["status"]["message"]["parts"][0]["text"] for f in frames[:-1]]
    assert any("Reading release" in txt for txt in step_texts)
    assert any("Verdict Rules v1" in txt for txt in step_texts)
    final_frame = frames[-1]["result"]
    assert final_frame["status"]["state"] == "TASK_STATE_COMPLETED"
    assert "### RELEASE GATE | REL-204 | RISKY" in final_frame["status"]["message"]["parts"][0]["text"]
    verdict = final_frame["artifacts"][0]["parts"][0]["data"]
    assert verdict["verdict"] == "RISKY"


async def test_a2a_error_handling_and_10x_repeat_determinism(
    client: httpx.AsyncClient, rsa_keypair
) -> None:
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key)
    headers = {"Authorization": f"Bearer {fit}"}

    # Unsupported method -> -32601
    r_method = await client.post(
        "/a2a/json-rpc",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "unknown/op", "params": {}},
    )
    assert r_method.json()["error"]["code"] == -32601

    # Missing issue key -> -32602
    r_missing = await client.post(
        "/a2a/json-rpc",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 2, "method": "message/send", "params": {"message": {"parts": [{"text": "hello"}]}}},
    )
    assert r_missing.json()["error"]["code"] == -32602

    # Missing task ID -> -32004
    r_notask = await client.post(
        "/a2a/json-rpc",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 3, "method": "tasks/get", "params": {"id": "nonexistent"}},
    )
    assert r_notask.json()["error"]["code"] == -32004

    # Unknown release key -> -32000
    r_unknown_rel = await client.post(
        "/a2a/json-rpc",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 4, "method": "message/send", "params": {"message": {"parts": [{"text": "NOPE-404"}]}}},
    )
    assert r_unknown_rel.json()["error"]["code"] == -32000

    # 10/10 repeatability on seeded GO / RISKY / NO-GO / INSUFFICIENT EVIDENCE
    expected_map = {
        "REL-102": "GO",
        "REL-204": "RISKY",
        "REL-101": "NO-GO",
        "REL-103": "INSUFFICIENT EVIDENCE",
    }
    for key, expected_verdict in expected_map.items():
        for _ in range(10):
            resp = await client.post("/api/v1/evaluate", headers=headers, json={"issue_key": key})
            assert resp.status_code == 200
            assert resp.json()["verdict"] == expected_verdict
            assert resp.json()["latency_ms"] < 5000
