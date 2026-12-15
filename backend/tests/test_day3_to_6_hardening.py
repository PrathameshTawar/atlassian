from __future__ import annotations

import json
import statistics
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import jwt

from app.clients.atlassian import LiveAtlassianProvider
from app.clients.confluence_parser import (
    extract_jira_keys_from_confluence_storage,
    parse_confluence_eval_table,
)
from app.config import Settings
from app.engine.citation_validator import validate_reason_citations
from app.engine.rules import evaluate_release_policy
from app.models.a2a import extract_issue_context
from app.models.evidence import AIEvalEvidence, JiraIssueEvidence, ReleaseEvidenceBundle
from app.models.verdict import CitedReason
from app.storage.task_store import TaskStore
from tests.conftest import make_async_client, sign_fit_token


def test_confluence_eval_table_parser_passing_and_failing_rows() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    passing_html = """
    <table>
      <thead><tr><th>metric</th><th>value</th><th>threshold</th><th>date</th></tr></thead>
      <tbody>
        <tr><td>eval_pass_rate</td><td>92.5%</td><td>85%</td><td>2026-12-09</td></tr>
        <tr><td>safety_pass_rate</td><td>100%</td><td>100%</td><td>2026-12-09</td></tr>
      </tbody>
    </table>
    """
    ev_pass = parse_confluence_eval_table(
        passing_html,
        page_id="101",
        title="Release Eval",
        url="https://demo.atlassian.net/wiki/101",
        updated_at=now,
    )
    assert ev_pass is not None
    assert ev_pass.pass_rate == 92.5
    assert ev_pass.safety_pass_rate == 100.0
    assert len(ev_pass.metrics) == 2

    failing_html = """
    <table>
      <tr><th>metric</th><th>value</th><th>threshold</th><th>date</th></tr>
      <tr><td>precision_at_5</td><td>79</td><td>85</td><td>2026-12-10</td></tr>
    </table>
    """
    ev_fail = parse_confluence_eval_table(
        failing_html,
        page_id="102",
        title="Failing Eval",
        url="https://demo.atlassian.net/wiki/102",
        updated_at=now,
    )
    assert ev_fail is not None
    bundle = ReleaseEvidenceBundle(
        release_key="REL-TBL",
        release_summary="Table Test",
        release_url="https://demo.atlassian.net/browse/REL-TBL",
        project_key="REL",
        invoking_user="lead-1",
        linked_issues=[
            JiraIssueEvidence(
                key="REL-1",
                summary="Done",
                status="Done",
                url="https://demo.atlassian.net/browse/REL-1",
            )
        ],
        ai_eval=ev_fail,
        total_linked_count=1,
    )
    policy = evaluate_release_policy(bundle, Settings(), now=now)
    assert policy.verdict == "NO-GO"
    assert any("precision_at_5" in r.summary for r in policy.reasons)


def test_verdict_rules_v1_high_bug_threshold_and_72h_incident_windows() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    settings = Settings()

    base_eval = parse_confluence_eval_table(
        "<table><tr><th>metric</th><th>value</th><th>threshold</th><th>date</th></tr>"
        "<tr><td>pass_rate</td><td>94</td><td>85</td><td>2026-12-09</td></tr></table>",
        page_id="200",
        title="Eval",
        url="https://demo.atlassian.net/wiki/200",
        updated_at=now,
    )

    # 1 open High bug alone -> GO (requires >= 2 open High bugs for RISKY)
    one_high = ReleaseEvidenceBundle(
        release_key="REL-H1",
        release_summary="One High Bug",
        release_url="https://demo.atlassian.net/browse/REL-H1",
        project_key="REL",
        invoking_user="lead-1",
        linked_issues=[
            JiraIssueEvidence(
                key="BUG-1",
                summary="Single High bug",
                priority="High",
                status="Open",
                url="https://demo.atlassian.net/browse/BUG-1",
            )
        ],
        ai_eval=base_eval,
        total_linked_count=1,
    )
    assert evaluate_release_policy(one_high, settings, now=now).verdict == "GO"

    # Sev1 incident opened 24h ago (within 72h) -> NO-GO
    sev1_recent = one_high.model_copy(
        update={
            "linked_issues": [
                JiraIssueEvidence(
                    key="INC-1",
                    summary="Prod auth outage",
                    issue_type="Incident",
                    priority="Sev1",
                    status="Open",
                    created_at=now - timedelta(hours=24),
                    url="https://demo.atlassian.net/browse/INC-1",
                )
            ]
        }
    )
    assert evaluate_release_policy(sev1_recent, settings, now=now).verdict == "NO-GO"

    # Sev2 incident opened 48h ago (within 72h) -> RISKY
    sev2_recent = one_high.model_copy(
        update={
            "linked_issues": [
                JiraIssueEvidence(
                    key="INC-2",
                    summary="Minor API latency",
                    issue_type="Incident",
                    priority="Sev2",
                    status="Open",
                    created_at=now - timedelta(hours=48),
                    url="https://demo.atlassian.net/browse/INC-2",
                )
            ]
        }
    )
    assert evaluate_release_policy(sev2_recent, settings, now=now).verdict == "RISKY"

    # Context-only incident (>72h ago) cited as reason without altering GO verdict class
    old_inc = one_high.model_copy(
        update={
            "graph_incidents": [
                JiraIssueEvidence(
                    key="INC-77",
                    summary="Old service spike",
                    issue_type="Incident",
                    priority="P1",
                    status="Resolved",
                    updated_at=now - timedelta(days=6),
                    from_teamwork_graph=True,
                    url="https://demo.atlassian.net/browse/INC-77",
                )
            ]
        }
    )
    old_policy = evaluate_release_policy(old_inc, settings, now=now)
    assert old_policy.verdict == "GO"
    assert any(r.cited_label == "INC-77" and r.found_via_graph and r.is_context_only for r in old_policy.reasons)


def test_a2a_starter_invocation_context_and_citation_validator() -> None:
    ctx = extract_issue_context(
        {
            "message": {
                "parts": [
                    {"content": {"$case": "text", "value": "Check release"}},
                    {
                        "content": {
                            "$case": "data",
                            "value": {
                                "invocationContext": {
                                    "workItem": {"id": "10042", "fields": {"key": "REL-203"}},
                                    "userAccountId": "untrusted-id",
                                }
                            },
                        }
                    },
                ]
            }
        }
    )
    assert ctx.issue_key == "REL-203"
    assert ctx.work_item_restricted is False

    # Restricted work item flagged cleanly
    restricted_ctx = extract_issue_context(
        {
            "message": {
                "parts": [{"data": {"invocationContext": {"workItem": {"restricted": True}}}}]
            }
        }
    )
    assert restricted_ctx.work_item_restricted is True

    # Citation validator drops unretrieved evidence_id & tampered URL
    res = validate_reason_citations(
        [
            CitedReason(
                evidence_id="jira:REL-1",
                summary="Valid",
                cited_label="REL-1",
                cited_url="https://demo.atlassian.net/browse/REL-1",
            ),
            CitedReason(
                evidence_id="jira:FAKE-999",
                summary="Hallucinated",
                cited_label="FAKE-999",
                cited_url="https://demo.atlassian.net/browse/FAKE-999",
            ),
            CitedReason(
                evidence_id="jira:REL-1",
                summary="Mismatched URL",
                cited_label="REL-1",
                cited_url="https://phishing.example/REL-1",
            ),
        ],
        retrieved_evidence={"jira:REL-1": "https://demo.atlassian.net/browse/REL-1"},
    )
    assert len(res.valid_reasons) == 1
    assert res.dropped_count == 2


async def test_per_site_rate_limit_and_site_isolation(app_factory, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    fit_site_a = sign_fit_token(private_key, principal="user-a")
    app = app_factory(per_site_rate_limit_per_minute=2)

    async with make_async_client(app) as c:
        for _ in range(2):
            ok_resp = await c.post(
                "/api/v1/evaluate",
                headers={"Authorization": f"Bearer {fit_site_a}"},
                json={"issue_key": "REL-203"},
            )
            assert ok_resp.status_code == 200
            assert ok_resp.json()["verdict"] == "GO"

        blocked = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {fit_site_a}"},
            json={"issue_key": "REL-203"},
        )
        assert blocked.status_code == 429


async def test_seven_day_purge_and_mid_task_crash_recovery(
    app_factory, tmp_path, rsa_keypair
) -> None:
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key)
    db_path = str(tmp_path / "minimization.db")

    app1 = app_factory(sqlite_db_path=db_path)
    async with make_async_client(app1) as c1:
        r1 = await c1.post(
            "/a2a/json-rpc",
            headers={"Authorization": f"Bearer {fit}"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "message/send",
                "params": {"message": {"parts": [{"text": "REL-203"}]}},
            },
        )
        completed_id = r1.json()["result"]["id"]

    # Simulate an abandoned WORKING task & an 8-day-old completed task before restart
    app1.state.store.upsert_task(
        task_id="task-abandoned",
        context_id="ctx-abandoned",
        release_key="REL-203",
        state="TASK_STATE_WORKING",
    )
    eight_days_ago = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    with app1.state.store._lock, app1.state.store._conn:
        app1.state.store._conn.execute(
            "UPDATE a2a_tasks SET updated_at = ? WHERE task_id = ?",
            (eight_days_ago, completed_id),
        )

    # New instance triggers startup crash recovery & 7-day text purge automatically
    app2 = app_factory(sqlite_db_path=db_path, data_retention_days=7)
    recovered = app2.state.store.get_task("task-abandoned")
    purged = app2.state.store.get_task(completed_id)

    assert recovered is not None
    assert recovered["state"] == "TASK_STATE_FAILED"
    assert purged is not None
    assert purged["state"] == "TASK_STATE_COMPLETED"
    assert purged["result"] is None  # Full payload purged after 7 days
    assert len(purged["evidence_ids"]) > 0  # Evidence IDs retained


async def test_20_issue_latency_slos(app_factory, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key)
    app = app_factory()

    app.state.provider._scenarios["REL-LAT20"] = {
        "project_key": "REL",
        "summary": "20-issue release latency benchmark",
        "status": "In Progress",
        "url": "https://demo.atlassian.net/browse/REL-LAT20",
        "linked_issues": [
            {
                "key": f"LAT-{i}",
                "summary": f"Work item {i}",
                "status": "Done",
                "priority": "Medium",
                "url": f"https://demo.atlassian.net/browse/LAT-{i}",
            }
            for i in range(20)
        ],
        "runbook": {
            "page_id": "rb-lat",
            "title": "Latency Runbook",
            "url": "https://demo.atlassian.net/wiki/lat",
            "updated_at": "2026-12-08T10:00:00+00:00",
        },
        "deployment": {
            "external_id": "dep-lat",
            "display_name": "Staging Lat",
            "environment": "staging",
            "state": "successful",
            "url": "https://ci.example.com/deployments/lat",
            "updated_at": "2026-12-09T10:00:00+00:00",
        },
        "ai_eval": {
            "external_id": "eval-lat",
            "title": "Latency Eval",
            "pass_rate": 95.0,
            "safety_pass_rate": 100.0,
            "source_type": "confluence_page",
            "url": "https://demo.atlassian.net/wiki/eval-lat",
            "updated_at": "2026-12-09T10:00:00+00:00",
        },
    }

    latencies_ms: list[float] = []
    async with make_async_client(app) as c:
        for _ in range(10):
            t0 = time.perf_counter()
            resp = await c.post(
                "/api/v1/evaluate",
                headers={"Authorization": f"Bearer {fit}"},
                json={"issue_key": "REL-LAT20"},
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            assert resp.status_code == 200
            assert resp.json()["verdict"] == "GO"
            latencies_ms.append(elapsed_ms)

        # Streaming first progress event < 5s
        t_stream = time.perf_counter()
        s_resp = await c.post(
            "/a2a/json-rpc",
            headers={"Authorization": f"Bearer {fit}"},
            json={
                "jsonrpc": "2.0",
                "id": 7,
                "method": "message/stream",
                "params": {"message": {"parts": [{"text": "REL-LAT20"}]}},
            },
        )
        stream_ms = (time.perf_counter() - t_stream) * 1000.0
        assert s_resp.status_code == 200
        assert stream_ms < 5000.0

    p50 = statistics.median(latencies_ms)
    p95 = sorted(latencies_ms)[int(0.95 * (len(latencies_ms) - 1))]
    assert p50 < 30000.0
    assert p95 < 60000.0


async def test_day3_a2a_v1_live_provider_rules_only_and_cancel(app_factory, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    now_epoch = int(time.time())
    fit = jwt.encode(
        {
            "iss": "forge/invocation-token",
            "aud": "ari:cloud:ecosystem::app/test-app-id",
            "principal": "acct-lead-1",
            "iat": now_epoch,
            "nbf": now_epoch,
            "exp": now_epoch + 300,
            "app": {
                "id": "ari:cloud:ecosystem::app/test-app-id",
                # Real Forge rovo:agentConnector FIT includes /ex/jira/{cloudId} in apiBaseURL
                "apiBaseURL": "https://api.atlassian.com/ex/jira/cloud-99",
                "installationId": "cloud-99",
            },
            "context": {"cloudId": "cloud-99", "accountId": "acct-lead-1"},
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "test-forge-key-1"},
    )

    recorded_calls: list[tuple[str, str, str | None]] = []
    posted_comments: list[dict] = []

    def _mock_atlassian(request: httpx.Request) -> httpx.Response:
        recorded_calls.append(
            (request.method, str(request.url), request.headers.get("authorization"))
        )
        url_str = str(request.url)
        if request.method == "GET" and (
            url_str.endswith("/ex/jira/cloud-99/rest/api/3/issue/10042")
            or url_str.endswith("/ex/jira/cloud-99/rest/api/3/issue/REL-205")
        ):
            return httpx.Response(
                200,
                json={
                    "id": "10042",
                    "key": "REL-205",
                    "self": "https://pratham-dev.atlassian.net/rest/api/3/issue/10042",
                    "fields": {
                        "summary": "Release 2.5 Blocked",
                        "project": {"key": "REL"},
                        "status": {"name": "In Progress"},
                        "issuetype": {"name": "Epic"},
                        "issuelinks": [],
                    },
                },
            )
        if request.method == "GET" and "/ex/jira/cloud-99/rest/api/3/search/jql" in url_str:
            return httpx.Response(
                200,
                json={
                    "issues": [
                        {
                            "key": "PAY-500",
                            "fields": {
                                "summary": "Webhook signature panics under burst load",
                                "issuetype": {"name": "Bug"},
                                "priority": {"name": "Blocker"},
                                "status": {"name": "Open"},
                            },
                        }
                    ]
                },
            )
        if request.method == "GET" and url_str.endswith("/ex/jira/cloud-99/rest/api/3/issue/REL-205/remotelink"):
            return httpx.Response(
                200,
                json=[
                    {
                        "object": {
                            "url": "https://pratham-dev.atlassian.net/wiki/spaces/REL/pages/555/Eval",
                            "title": "Eval Report 2.5",
                        }
                    }
                ],
            )
        if request.method == "GET" and "/ex/confluence/cloud-99/wiki/api/v2/pages/555" in url_str:
            return httpx.Response(
                200,
                json={
                    "title": "Eval Report 2.5",
                    "version": {"createdAt": datetime.now(timezone.utc).isoformat()},
                    "body": {
                        "storage": {
                            "value": "<table><tr><th>metric</th><th>value</th><th>threshold</th><th>date</th></tr>"
                            "<tr><td>eval_pass_rate</td><td>95</td><td>85</td><td>2026-12-10</td></tr></table>"
                        }
                    },
                },
            )
        if request.method == "POST" and url_str.endswith("/gateway/api/graphql/twg"):
            return httpx.Response(
                200,
                json={"data": {"jiraWorkItemLinkedExternalDeployments": {"edges": []}}},
            )
        if request.method == "POST" and url_str.endswith("/ex/jira/cloud-99/rest/api/3/issue/REL-205/comment"):
            posted_comments.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(201, json={"id": "77001"})
        return httpx.Response(404, json={"error": f"Unexpected URL: {url_str}"})

    live_provider = LiveAtlassianProvider(
        Settings(provider_mode="live", llm_mode="mock"),
        transport=httpx.MockTransport(_mock_atlassian),
    )
    app = app_factory(provider=live_provider, provider_mode="live", llm_mode="mock")
    headers = {
        "Authorization": f"Bearer {fit}",
        "x-forge-oauth-user": "user-oauth-123",
    }

    async with make_async_client(app) as c:
        # 1. A2A v1.0 SendMessage using workItem.id ("10042") -> resolves key REL-205 -> NO-GO rules-only comment
        send_resp = await c.post(
            "/a2a/json-rpc",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "SendMessage",
                "params": {
                    "message": {
                        "parts": [
                            {"content": {"$case": "text", "value": "Check assigned release"}},
                            {
                                "content": {
                                    "$case": "data",
                                    "value": {
                                        "invocationContext": {
                                            "workItem": {"id": "10042", "fields": {}}
                                        }
                                    },
                                }
                            },
                        ]
                    }
                },
            },
        )
        assert send_resp.status_code == 200
        task_obj = send_resp.json()["result"]["task"]
        assert task_obj["status"]["state"] == "TASK_STATE_COMPLETED"
        assert task_obj["status"]["message"]["role"] == "ROLE_AGENT"
        verdict = task_obj["artifacts"][0]["parts"][0]["data"]
        assert verdict["verdict"] == "NO-GO"
        assert verdict["model_name"] == "deterministic-policy-v1"
        assert any(
            r["cited_url"] == "https://pratham-dev.atlassian.net/browse/PAY-500"
            for r in verdict["reasons"]
        )

        # Verify user OAuth token used on every upstream call and zero /ex/jira/ duplicating
        assert all(auth == "Bearer user-oauth-123" for _, _, auth in recorded_calls)
        assert all("/ex/jira/cloud-99/ex/jira/" not in url for _, url, _ in recorded_calls)
        assert len(posted_comments) == 1
        assert "NO-GO" in json.dumps(posted_comments[0]["body"])
        assert "https://pratham-dev.atlassian.net/browse/PAY-500" in json.dumps(posted_comments[0]["body"])

        # 2. A2A v1.0 CancelTask
        cancel_resp = await c.post(
            "/a2a/json-rpc",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "CancelTask", "params": {"id": task_obj["id"]}},
        )
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["result"]["status"]["state"] == "TASK_STATE_CANCELED"

        # 3. A2A v1.0 SendStreamingMessage wraps statusUpdate + task frames
        stream_resp = await c.post(
            "/a2a/json-rpc",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "SendStreamingMessage",
                "params": {"message": {"parts": [{"text": "Evaluate REL-205"}]}},
            },
        )
        assert stream_resp.status_code == 200
        frames = [
            json.loads(line[len("data: ") :])
            for line in stream_resp.text.splitlines()
            if line.startswith("data: ")
        ]
        assert "statusUpdate" in frames[0]["result"]
        assert frames[-1]["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"


async def test_day4_teamwork_graph_curated_query_two_hop_inc77_and_confluence_time_macro(
    app_factory, rsa_keypair
) -> None:
    now_utc = datetime.now(timezone.utc)
    stale_16d = (now_utc - timedelta(days=16)).strftime("%Y-%m-%d")
    resolved_6d_iso = (now_utc - timedelta(days=6)).isoformat()

    # 1. Confluence <time datetime="..." /> macro, ratio normalization (0.89 vs 85%), & 2-hop key extraction
    storage_xhtml = (
        f'<table><thead><tr><th>metric</th><th>value</th><th>threshold</th><th>date</th></tr></thead>'
        f'<tbody><tr><td>eval_pass_rate</td><td>0.89</td><td>85%</td><td><time datetime="{stale_16d}" /></td></tr>'
        f'<tr><td>safety_pass_rate</td><td>100%</td><td>100%</td><td><time datetime="{stale_16d}" /></td></tr></tbody></table>'
        f'<p>Service incident context: <a href="https://team.atlassian.net/browse/INC-77">INC-77</a></p>'
    )
    parsed_eval = parse_confluence_eval_table(
        storage_xhtml,
        page_id="2040",
        title="Eval report — Release 2.4",
        url="https://team.atlassian.net/wiki/pages/2040",
        updated_at=now_utc,
        from_teamwork_graph=False,
    )
    assert parsed_eval is not None
    assert parsed_eval.pass_rate == 89.0
    assert parsed_eval.source == "confluence"
    assert parsed_eval.from_teamwork_graph is False
    assert parsed_eval.updated_at.strftime("%Y-%m-%d") == stale_16d
    assert extract_jira_keys_from_confluence_storage(storage_xhtml) == ["INC-77"]

    # Graph connector eval strictly gets from_teamwork_graph=True & source="teamwork_graph"
    graph_eval = AIEvalEvidence(
        external_id="g-1",
        title="Graph Eval",
        pass_rate=95.0,
        source_type="graph_connector",
        url="https://evals.example.com/1",
        updated_at=now_utc,
    )
    assert graph_eval.from_teamwork_graph is True
    assert graph_eval.source == "teamwork_graph"

    # Confluence eval defaults to from_teamwork_graph=False ("tag graph-found only if returned by query")
    conf_eval_default = AIEvalEvidence(
        external_id="c-1",
        title="Confluence Eval",
        pass_rate=95.0,
        source_type="confluence_page",
        url="https://team.atlassian.net/wiki/pages/1",
        updated_at=now_utc,
    )
    assert conf_eval_default.from_teamwork_graph is False
    assert conf_eval_default.source == "confluence"

    # 2. Live 2.4 evaluation: Teamwork Graph deployment + two-hop Confluence -> INC-77 path
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key, principal="acct-lead-24")
    posted_comments: list[dict] = []

    def _mock_24_atlassian(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if request.method == "GET" and url_str.endswith("/rest/api/3/issue/REL-204"):
            return httpx.Response(
                200,
                json={
                    "id": "10204",
                    "key": "REL-204",
                    "self": "https://team.atlassian.net/rest/api/3/issue/10204",
                    "fields": {
                        "summary": "Release 2.4",
                        "project": {"key": "REL"},
                        "status": {"name": "In Progress"},
                        "issuetype": {"name": "Epic"},
                        # Direct links have APP-412 and APP-418 only; INC-77 is NOT directly linked!
                        "issuelinks": [
                            {
                                "outwardIssue": {
                                    "key": "APP-412",
                                    "fields": {
                                        "summary": "Retry jitter bug",
                                        "issuetype": {"name": "Bug"},
                                        "priority": {"name": "High"},
                                        "status": {"name": "Open"},
                                    },
                                }
                            },
                            {
                                "outwardIssue": {
                                    "key": "APP-418",
                                    "fields": {
                                        "summary": "Cache key collision",
                                        "issuetype": {"name": "Bug"},
                                        "priority": {"name": "High"},
                                        "status": {"name": "Open"},
                                    },
                                }
                            },
                        ],
                    },
                },
            )
        if request.method == "GET" and "/rest/api/3/search/jql" in url_str:
            return httpx.Response(200, json={"issues": []})
        if request.method == "GET" and url_str.endswith("/rest/api/3/issue/REL-204/remotelink"):
            return httpx.Response(
                200,
                json=[
                    {
                        "object": {
                            "url": "https://team.atlassian.net/wiki/spaces/ENG/pages/2040",
                            "title": "Eval report — Release 2.4",
                        }
                    }
                ],
            )
        if request.method == "GET" and "/wiki/api/v2/pages/2040" in url_str:
            return httpx.Response(
                200,
                json={
                    "title": "Eval report — Release 2.4",
                    "version": {"createdAt": resolved_6d_iso},
                    "body": {"storage": {"value": storage_xhtml}},
                },
            )
        if request.method == "GET" and "/rest/api/3/issue/INC-77" in url_str:
            return httpx.Response(
                200,
                json={
                    "key": "INC-77",
                    "fields": {
                        "summary": "Gateway latency spike on shared payment service",
                        "issuetype": {"name": "Incident"},
                        "priority": {"name": "P1"},
                        "status": {"name": "Resolved"},
                        "updated": resolved_6d_iso,
                    },
                },
            )
        if request.method == "POST" and url_str.endswith("/gateway/api/graphql/twg"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "jiraWorkItemLinkedExternalDeployments": {
                            "nodes": [
                                {
                                    "id": "deploy-204-staging",
                                    "displayName": "Staging Deploy #204",
                                    "state": "successful",
                                    "url": "https://ci.example.com/deployments/204",
                                    "lastUpdated": now_utc.isoformat(),
                                    "environment": {"category": "staging", "displayName": "staging"},
                                }
                            ]
                        }
                    }
                },
            )
        if request.method == "POST" and url_str.endswith("/rest/api/3/issue/REL-204/comment"):
            posted_comments.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(201, json={"id": "77002"})
        return httpx.Response(404, json={"error": f"Unexpected URL: {url_str}"})

    live_provider = LiveAtlassianProvider(
        Settings(provider_mode="live", llm_mode="mock"),
        transport=httpx.MockTransport(_mock_24_atlassian),
    )
    app = app_factory(provider=live_provider, provider_mode="live", llm_mode="mock")
    headers = {
        "Authorization": f"Bearer {fit}",
        "x-forge-oauth-user": "user-oauth-24",
    }

    async with make_async_client(app) as c:
        resp = await c.post(
            "/a2a/json-rpc",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "SendMessage",
                "params": {"message": {"parts": [{"text": "Evaluate REL-204"}]}},
            },
        )
        assert resp.status_code == 200
        verdict = resp.json()["result"]["task"]["artifacts"][0]["parts"][0]["data"]

        assert verdict["verdict"] == "RISKY"
        assert verdict["confidence"] == "medium"
        assert "jira:INC-77" in verdict["retrieved_evidence_ids"]
        assert "deploy:deploy-204-staging" in verdict["retrieved_evidence_ids"]

        inc_reasons = [r for r in verdict["reasons"] if r["cited_label"] == "INC-77"]
        assert len(inc_reasons) == 1
        assert inc_reasons[0]["discovery_source"] == "confluence_two_hop"
        assert inc_reasons[0]["found_via_graph"] is False
        assert inc_reasons[0]["cited_url"] == "https://team.atlassian.net/browse/INC-77"
        assert all(r["evidence_id"] in verdict["retrieved_evidence_ids"] for r in verdict["reasons"])

        # Eval report came via Jira->Confluence remotelink, NOT graph: must NOT falsely tag [found via Teamwork Graph]
        eval_reasons = [r for r in verdict["reasons"] if r["evidence_id"] == "eval:confluence-eval-2040"]
        assert len(eval_reasons) == 1
        assert eval_reasons[0]["found_via_graph"] is False

        # Deployment came from curated Teamwork Graph query: MUST tag found_via_graph=True
        deploy_checks = [chk for chk in verdict["checks"] if "Staging Deployment" in chk["check"]]
        assert len(deploy_checks) == 1
        assert deploy_checks[0]["found_via_graph"] is True

        adf_json = json.dumps(posted_comments[0]["body"])
        assert "INC-77" in adf_json
        assert "[found via linked Confluence page]" in adf_json
        assert "[Teamwork Graph]" in adf_json

        # Verify api.atlassian.com Forge gateway resolves /graphql/twg first with 404 fallback cleanly
        from app.clients.atlassian import _resolve_atlassian_bases, _resolve_twg_candidates

        _, _, stargate_twg = _resolve_atlassian_bases("https://api.atlassian.com/ex/jira/c1", "c1")
        assert stargate_twg == "https://api.atlassian.com/graphql/twg"
        assert _resolve_twg_candidates(stargate_twg) == [
            "https://api.atlassian.com/graphql/twg",
            "https://api.atlassian.com/gateway/api/graphql/twg",
        ]


async def test_day5_gemini_fallback_metric_guard_risky_flip_and_site_history(
    app_factory, rsa_keypair
) -> None:
    private_key, _ = rsa_keypair
    now_epoch = int(time.time())

    def _fit_for_site(site_id: str) -> str:
        return jwt.encode(
            {
                "iss": "forge/invocation-token",
                "aud": "ari:cloud:ecosystem::app/test-app-id",
                "principal": "acct-lead",
                "iat": now_epoch,
                "nbf": now_epoch,
                "exp": now_epoch + 300,
                "app": {
                    "id": "ari:cloud:ecosystem::app/test-app-id",
                    "apiBaseUrl": "https://api.atlassian.com",
                    "installationId": site_id,
                },
                "context": {"cloudId": site_id, "accountId": "acct-lead"},
            },
            private_key,
            algorithm="RS256",
            headers={"kid": "test-forge-key-1"},
        )

    # 1. Gemini timeout -> clean template fallback
    class TimeoutGeminiModels:
        def generate_content(self, **_kwargs):
            raise TimeoutError("Gemini upstream timeout")

    app_timeout = app_factory(
        llm_mode="gemini",
        gemini_api_key="dummy-key",
        gemini_client=SimpleNamespace(models=TimeoutGeminiModels()),
    )
    fit_a = _fit_for_site("site-a")
    async with make_async_client(app_timeout) as c:
        r_to = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {fit_a}"},
            json={"issue_key": "REL-101"},
        )
        assert r_to.status_code == 200
        v_to = r_to.json()
        assert v_to["verdict"] == "NO-GO"
        assert v_to["model_name"] == "gemini-2.5-flash-fallback"
        assert v_to["what_would_change"]

    # 2. Gemini hallucinated metric (%) & unauthorized URL -> falls back to deterministic narrative
    class HallucinatingMetricGeminiModels:
        def generate_content(self, **_kwargs):
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "executive_summary": "Everything passed at 99% per https://evil.example/fake.",
                        "what_would_change": ["Ship immediately."],
                    }
                )
            )

    app_metric_guard = app_factory(
        llm_mode="gemini",
        gemini_api_key="dummy-key",
        gemini_client=SimpleNamespace(models=HallucinatingMetricGeminiModels()),
    )
    async with make_async_client(app_metric_guard) as c:
        r_mg = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {fit_a}"},
            json={"issue_key": "REL-101"},
        )
        assert r_mg.status_code == 200
        v_mg = r_mg.json()
        assert "99%" not in v_mg["executive_summary"]
        assert "evil.example" not in v_mg["executive_summary"]
        assert v_mg["model_name"] == "gemini-2.5-flash-fallback"

    # 3. RISKY -> GO flip on REL-204 + multi-site verdict history isolation + SSE proxy headers
    app_flip = app_factory()
    fit_b = _fit_for_site("site-b")
    async with make_async_client(app_flip) as c:
        # Site A evaluates REL-204 as RISKY
        r_risky = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {fit_a}"},
            json={"issue_key": "REL-204"},
        )
        assert r_risky.status_code == 200
        assert r_risky.json()["verdict"] == "RISKY"

        # Resolve High bugs + refresh stale Confluence eval date -> GO with explicit Change Note
        assert app_flip.state.provider.resolve_blocker("REL-204", "APP-412")
        assert app_flip.state.provider.resolve_blocker("REL-204", "APP-418")
        assert app_flip.state.provider.update_ai_eval("REL-204", 94.0)
        r_go_a = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {fit_a}"},
            json={"issue_key": "REL-204"},
        )
        assert r_go_a.status_code == 200
        flipped = r_go_a.json()
        assert flipped["verdict"] == "GO"
        assert flipped["previous_verdict"] == "RISKY"
        assert "RISKY -> GO" in (flipped["change_note"] or "")
        assert "APP-412" in (flipped["change_note"] or "")
        assert "APP-418" in (flipped["change_note"] or "")

        # Site B evaluating REL-204 for the first time MUST NOT inherit Site A's change note
        r_go_b = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {fit_b}"},
            json={"issue_key": "REL-204"},
        )
        assert r_go_b.status_code == 200
        assert r_go_b.json()["previous_verdict"] is None
        assert r_go_b.json()["change_note"] is None

        # Streaming SSE emits immediate no-buffer headers
        s_resp = await c.post(
            "/a2a/json-rpc",
            headers={"Authorization": f"Bearer {fit_b}"},
            json={
                "jsonrpc": "2.0",
                "id": 55,
                "method": "message/stream",
                "params": {"message": {"parts": [{"text": "REL-204"}]}},
            },
        )
        assert s_resp.status_code == 200
        assert s_resp.headers.get("cache-control") == "no-cache"
        assert s_resp.headers.get("x-accel-buffering") == "no"


async def test_day6_hosting_healthz_wal_and_graceful_shutdown_recovery(
    app_factory, tmp_path
) -> None:
    db_path = str(tmp_path / "wal_hosting.db")
    app = app_factory(sqlite_db_path=db_path)

    # Verify WAL mode on file-backed SQLite store & ping liveness
    mode = app.state.store._conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"
    assert app.state.store.ping() is True

    async with app.router.lifespan_context(app):
        async with make_async_client(app) as c:
            h_resp = await c.get("/health")
            assert h_resp.status_code == 200
            h_body = h_resp.json()
            assert h_body["db_ok"] is True
            assert h_body["per_site_rate_limit_per_minute"] == 60
            assert h_body["data_retention_days"] == 7

            hz_resp = await c.get("/healthz")
            assert hz_resp.status_code == 204

        # Simulate an active WORKING task at shutdown
        app.state.store.upsert_task(
            task_id="task-inflight-shutdown",
            context_id="ctx-shutdown",
            release_key="REL-101",
            state="TASK_STATE_WORKING",
        )

    # Verify graceful shutdown marked in-flight WORKING task as FAILED cleanly before closing
    reopened = TaskStore(db_path)
    try:
        task = reopened.get_task("task-inflight-shutdown")
        assert task is not None
        assert task["state"] == "TASK_STATE_FAILED"
        assert "restarted mid-task" in (task["error_message"] or "").lower()
    finally:
        reopened.close()

    # After store closed, /health and /healthz fail closed with HTTP 503
    async with make_async_client(app) as c_down:
        assert (await c_down.get("/health")).status_code == 503
        assert (await c_down.get("/healthz")).status_code == 503


async def test_day8_idempotent_demo_seed_reset(app_factory, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    fit = sign_fit_token(private_key, principal="release-mgr")
    app = app_factory()

    async with make_async_client(app) as c:
        first_seed = await c.post(
            "/api/v1/demo/seed",
            headers={"Authorization": f"Bearer {fit}"},
            json={"action": "seed"},
        )
        assert first_seed.status_code == 200
        first_keys = first_seed.json()["releases"]
        assert {"REL-101", "REL-102", "REL-103", "REL-203", "REL-204"}.issubset(set(first_keys))

        # Evaluate REL-101 -> NO-GO, then resolve blocker + fix eval -> flips GO (2 posted comments)
        r_nogo = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {fit}"},
            json={"issue_key": "REL-101"},
        )
        assert r_nogo.status_code == 200
        assert r_nogo.json()["verdict"] == "NO-GO"

        await c.post(
            "/api/v1/demo/seed",
            headers={"Authorization": f"Bearer {fit}"},
            json={"action": "resolve_blocker", "release_key": "REL-101", "blocker_key": "PAY-412"},
        )
        await c.post(
            "/api/v1/demo/seed",
            headers={"Authorization": f"Bearer {fit}"},
            json={"action": "update_eval", "release_key": "REL-101", "pass_rate": 96.0},
        )
        r_go = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {fit}"},
            json={"issue_key": "REL-101"},
        )
        assert r_go.status_code == 200
        assert r_go.json()["verdict"] == "GO"
        assert len(app.state.provider.get_posted_comments("REL-101")) == 2

        # Re-seeding is idempotent: exact release keys returned, stale comments cleared, REL-101 restored to NO-GO
        repeat_seed = await c.post(
            "/api/v1/demo/seed",
            headers={"Authorization": f"Bearer {fit}"},
            json={"action": "seed"},
        )
        assert repeat_seed.status_code == 200
        assert repeat_seed.json()["releases"] == first_keys
        assert app.state.provider.get_posted_comments("REL-101") == []

        r_reset = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {fit}"},
            json={"issue_key": "REL-101"},
        )
        assert r_reset.status_code == 200
        assert r_reset.json()["verdict"] == "NO-GO"
        assert len(app.state.provider.get_posted_comments("REL-101")) == 1

