from __future__ import annotations

import json
from types import SimpleNamespace

import httpx

from tests.conftest import make_async_client, sign_fit_token


async def test_a2a_rel_101_nogo_comment_only_default_and_adf_card(
    client: httpx.AsyncClient, rsa_keypair
) -> None:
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

    status_msg_text = result["status"]["message"]["parts"][0]["text"]
    assert "### RELEASE GATE | REL-101 | NO-GO" in status_msg_text
    assert "**What would change this verdict**" in status_msg_text
    assert "What leaves Atlassian:" in status_msg_text
    assert "Copy for Slack:" in status_msg_text
    assert result["artifacts"][0]["parts"][1]["mediaType"] == "text/markdown"

    assert verdict["verdict"] == "NO-GO"
    assert verdict["confidence"] == "high"
    # Comment-only non-mutating default ("people decide")
    assert verdict["follow_up_actions"] == []
    assert 1 <= len(verdict["reasons"]) <= 5
    assert all(r["cited_url"] for r in verdict["reasons"])
    assert verdict["what_would_change"]
    assert "Copy for Slack:" in verdict["slack_copy_line"]
    assert "Checked " in verdict["trust_note"]

    check_names = {c["check"]: c for c in verdict["checks"]}
    assert check_names["Eval Report"]["status"] == "FAIL"
    assert "72%" in check_names["Eval Report"]["detail"]

    adf = verdict["adf_comment"]
    assert adf["type"] == "doc"
    node_types = [node["type"] for node in adf["content"]]
    assert "panel" in node_types
    assert "table" in node_types
    assert "bulletList" in node_types


async def test_opt_in_followups_idempotent_on_rerun(client: httpx.AsyncClient, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key, principal="release-mgr")

    r1 = await client.post(
        "/api/v1/evaluate",
        headers={"Authorization": f"Bearer {fit}"},
        json={"issue_key": "REL-101", "create_follow_up_tasks": True},
    )
    assert r1.status_code == 200
    v1 = r1.json()
    assert len(v1["follow_up_actions"]) == 2
    assert v1["follow_up_actions"][0]["owner"] == "Alice Chen"
    assert v1["follow_up_actions"][0]["reused_existing"] is False

    r2 = await client.post(
        "/api/v1/evaluate",
        headers={"Authorization": f"Bearer {fit}"},
        json={"issue_key": "REL-101", "create_follow_up_tasks": True},
    )
    v2 = r2.json()
    assert all(action["reused_existing"] is True for action in v2["follow_up_actions"])
    assert (
        v2["follow_up_actions"][0]["created_issue_key"]
        == v1["follow_up_actions"][0]["created_issue_key"]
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
        task_id = r1.json()["result"]["task"]["id"]
        assert r1.json()["result"]["task"]["status"]["message"]["role"] == "ROLE_AGENT"

    app2 = app_factory(sqlite_db_path=db_path)
    async with make_async_client(app2) as c2:
        r2 = await c2.post(
            "/a2a/json-rpc",
            headers={"Authorization": f"Bearer {fit}"},
            json={"jsonrpc": "2.0", "id": 11, "method": "GetTask", "params": {"id": task_id}},
        )
        assert r2.status_code == 200
        res2 = r2.json()["result"]
        assert res2["status"]["state"] == "TASK_STATE_COMPLETED"
        assert res2["artifacts"][0]["parts"][0]["data"]["verdict"] == "GO"


async def test_four_verdict_classes_graph_catch_and_flip_change_note(
    client: httpx.AsyncClient, rsa_keypair
) -> None:
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key)
    headers = {"Authorization": f"Bearer {fit}"}

    # 1. REL-102 -> GO (high confidence)
    r_go = await client.post("/api/v1/evaluate", headers=headers, json={"issue_key": "REL-102"})
    assert r_go.status_code == 200
    assert r_go.json()["verdict"] == "GO"
    assert r_go.json()["confidence"] == "high"

    # 2. REL-103 -> INSUFFICIENT EVIDENCE (low confidence; refuses to guess)
    r_insuf = await client.post("/api/v1/evaluate", headers=headers, json={"issue_key": "REL-103"})
    assert r_insuf.status_code == 200
    assert r_insuf.json()["verdict"] == "INSUFFICIENT EVIDENCE"
    assert r_insuf.json()["confidence"] == "low"

    # 3. REL-204 -> RISKY: INC-77 from linked Confluence page + Staging Deploy from Teamwork Graph
    r_graph = await client.post("/api/v1/evaluate", headers=headers, json={"issue_key": "REL-204"})
    assert r_graph.status_code == 200
    g_body = r_graph.json()
    assert g_body["verdict"] == "RISKY"
    assert g_body["confidence"] == "medium"
    assert any(
        r["discovery_source"] == "confluence_two_hop"
        and r["found_via_graph"] is False
        and "INC-77" in r["cited_label"]
        for r in g_body["reasons"]
    )
    assert any(
        "Staging Deployment" in chk["check"] and chk["found_via_graph"] is True
        for chk in g_body["checks"]
    )
    adf_str = json.dumps(g_body["adf_comment"])
    assert "[found via linked Confluence page]" in adf_str
    assert "[Teamwork Graph]" in adf_str

    # 4. Flip-to-Green on REL-101 with explicit Change Note
    r_first = await client.post("/api/v1/evaluate", headers=headers, json={"issue_key": "REL-101"})
    assert r_first.json()["verdict"] == "NO-GO"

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
    flipped = r_flipped.json()
    assert flipped["verdict"] == "GO"
    assert flipped["previous_verdict"] == "NO-GO"
    assert "NO-GO -> GO" in (flipped["change_note"] or "")
    assert "PAY-412" in (flipped["change_note"] or "")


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
                        "what_would_change": ["Proceed with rollout on REL-102."],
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
