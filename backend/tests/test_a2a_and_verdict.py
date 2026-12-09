from __future__ import annotations

import json
from types import SimpleNamespace

import httpx

from tests.conftest import make_async_client, sign_fit_token


async def test_a2a_rel_101_nogo_creates_followup_and_posts_adf(client: httpx.AsyncClient, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key, principal="release-mgr")

    rpc_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "message/send",
        "params": {
            "message": {
                "messageId": "msg-1",
                "contextId": "ctx-rel-101",
                "parts": [{"kind": "text", "text": "Evaluate release ticket REL-101"}],
                "metadata": {"issueKey": "REL-101"},
            }
        },
    }

    resp = await client.post("/a2a/json-rpc", headers={"Authorization": f"Bearer {fit}"}, json=rpc_payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["error"] is None

    result = body["result"]
    assert result["status"]["state"] == "TASK_STATE_COMPLETED"
    verdict = result["artifacts"][0]["parts"][0]["data"]

    assert verdict["verdict"] == "NO-GO"
    assert len(verdict["follow_up_actions"]) == 2
    assert verdict["follow_up_actions"][0]["owner"] == "Alice Chen"
    assert verdict["follow_up_actions"][0]["reused_existing"] is False

    # Proves Teamwork Graph AI Eval failure was flagged despite not being in Jira description
    check_names = {c["check"]: c for c in verdict["checks"]}
    assert check_names["AI Eval Gate (Graph)"]["status"] == "FAIL"
    assert "72%" in check_names["AI Eval Gate (Graph)"]["detail"]

    # ADF Evidence Card structure check
    adf = verdict["adf_comment"]
    assert adf["type"] == "doc"
    node_types = [node["type"] for node in adf["content"]]
    assert "panel" in node_types
    assert "table" in node_types
    assert "bulletList" in node_types

    # Idempotent re-run must reuse follow-up tasks instead of duplicating
    resp2 = await client.post("/a2a/json-rpc", headers={"Authorization": f"Bearer {fit}"}, json=rpc_payload)
    verdict2 = resp2.json()["result"]["artifacts"][0]["parts"][0]["data"]
    assert all(action["reused_existing"] is True for action in verdict2["follow_up_actions"])
    assert (
        verdict2["follow_up_actions"][0]["created_issue_key"]
        == verdict["follow_up_actions"][0]["created_issue_key"]
    )


async def test_task_persists_across_app_restart(app_factory, tmp_path, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key)
    db_path = str(tmp_path / "persistent.db")

    app1 = app_factory(sqlite_db_path=db_path)
    async with make_async_client(app1) as c1:
        r1 = await c1.post(
            "/a2a/json-rpc",
            headers={"Authorization": f"Bearer {fit}"},
            json={
                "jsonrpc": "2.0",
                "id": 10,
                "method": "SendMessage",
                "params": {"message": {"parts": [{"text": "Check REL-102"}]}},
            },
        )
        task_id = r1.json()["result"]["id"]

    # New FastAPI instance pointing at same SQLite file simulates container restart
    app2 = app_factory(sqlite_db_path=db_path)
    async with make_async_client(app2) as c2:
        r2 = await c2.post(
            "/a2a/json-rpc",
            headers={"Authorization": f"Bearer {fit}"},
            json={
                "jsonrpc": "2.0",
                "id": 11,
                "method": "GetTask",
                "params": {"id": task_id},
            },
        )
        assert r2.status_code == 200
        res2 = r2.json()["result"]
        assert res2["status"]["state"] == "TASK_STATE_COMPLETED"
        assert res2["artifacts"][0]["parts"][0]["data"]["verdict"] == "GO"


async def test_flip_to_green_and_clean_vs_sparse_vs_stale_releases(
    client: httpx.AsyncClient, rsa_keypair
) -> None:
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key)
    headers = {"Authorization": f"Bearer {fit}"}

    # REL-102 -> GO with zero follow-up tasks
    r_go = await client.post("/api/v1/evaluate", headers=headers, json={"issue_key": "REL-102"})
    assert r_go.status_code == 200
    assert r_go.json()["verdict"] == "GO"
    assert r_go.json()["follow_up_actions"] == []

    # REL-103 -> RISKY (missing evidence)
    r_sparse = await client.post("/api/v1/evaluate", headers=headers, json={"issue_key": "REL-103"})
    assert r_sparse.status_code == 200
    assert r_sparse.json()["verdict"] == "RISKY"

    # REL-104 -> RISKY (stale runbook > 90 days + P2 bug)
    r_stale = await client.post("/api/v1/evaluate", headers=headers, json={"issue_key": "REL-104"})
    assert r_stale.status_code == 200
    assert r_stale.json()["verdict"] == "RISKY"
    stale_check = next(c for c in r_stale.json()["checks"] if c["check"] == "Confluence Runbook")
    assert stale_check["status"] == "WARN"

    # Flip-to-Green on REL-101: resolve PAY-412 + raise AI eval pass rate to 95%
    await client.post(
        "/api/v1/demo/seed",
        headers=headers,
        json={"action": "resolve_blocker", "release_key": "REL-101", "blocker_key": "PAY-412"},
    )
    await client.post(
        "/api/v1/demo/seed",
        headers=headers,
        json={"action": "update_eval", "release_key": "REL-101", "pass_rate": 95.0},
    )

    r_flipped = await client.post("/api/v1/evaluate", headers=headers, json={"issue_key": "REL-101"})
    assert r_flipped.status_code == 200
    assert r_flipped.json()["verdict"] == "GO"


async def test_override_waiver_recorded_without_hiding_nogo(app_factory, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key, principal="release-lead")

    app = app_factory()
    app.state.provider._scenarios["REL-101"]["comments"].append(
        "release-gate-override: Hotfix approved by VP Engineering for incident mitigation"
    )
    async with make_async_client(app) as c:
        resp = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {fit}"},
            json={"issue_key": "REL-101"},
        )
        body = resp.json()
        assert body["verdict"] == "NO-GO"
        assert body["waived_no_go"] is True
        assert "WAIVED NO-GO" in body["headline"]
        assert "VP Engineering" in body["waiver_reason"]


async def test_gemini_structured_output_repair_and_hallucination_guard(app_factory, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key)

    class FlakyThenValidGeminiModels:
        def __init__(self) -> None:
            self.calls = 0

        def generate_content(self, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(text="{not-valid-json")
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "executive_summary": (
                            "As an AI, REL-102 passed all checks alongside fake key FAKE-999. "
                            "Second sentence confirms deploy green. Third sentence must be trimmed."
                        ),
                        "blocker_reasons": [],
                        "next_steps": ["Proceed with rollout on REL-102."],
                    }
                )
            )

    fake_gemini = SimpleNamespace(models=FlakyThenValidGeminiModels())
    app = app_factory(llm_mode="gemini", gemini_api_key="dummy-key-for-mock-client", gemini_client=fake_gemini)

    async with make_async_client(app) as c:
        resp = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {fit}"},
            json={"issue_key": "REL-102"},
        )
        assert resp.status_code == 200
        verdict = resp.json()
        assert verdict["verdict"] == "GO"
        assert "As an AI" not in verdict["executive_summary"]
        assert "FAKE-999" not in verdict["executive_summary"]
        assert "[UNVERIFIED-KEY]" in verdict["executive_summary"]
        assert "Third sentence" not in verdict["executive_summary"]
