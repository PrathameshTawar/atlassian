from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_seeder_module():
    spec = importlib.util.spec_from_file_location(
        "seed_atlassian_site", REPO_ROOT / "scripts" / "seed_atlassian_site.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_live_seeder_label_parity_fallbacks_and_idempotency() -> None:
    seeder = _load_seeder_module()

    state: dict[str, Any] = {
        "next_issue": 100,
        "next_page": 5000,
        "issues": {},          # key -> fields/labels/links/remotelinks
        "pages": {},           # title -> page dict
        "created_issues": 0,
        "created_links": 0,
        "created_remotelinks": 0,
        "created_pages": 0,
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        qs = parse_qs(request.url.query.decode("utf-8"))

        if request.method == "GET" and path == "/rest/api/3/search/jql":
            jql = qs.get("jql", [""])[0]
            searched_labels = re.findall(r'labels = "([^"]+)"', jql)
            matched = []
            for key, issue in state["issues"].items():
                if any(lbl in issue["labels"] for lbl in searched_labels):
                    matched.append({"key": key, "fields": {"summary": issue["summary"]}})
                    break
            return httpx.Response(200, json={"issues": matched})

        if request.method == "POST" and path == "/rest/api/3/issue":
            body = json.loads(request.content.decode("utf-8"))
            fields = body["fields"]
            # Simulate clean team-managed Jira site rejecting Epic or Highest priority
            if fields["issuetype"]["name"] == "Epic":
                return httpx.Response(400, json={"errors": {"issuetype": "Epic disabled"}})
            if (fields.get("priority") or {}).get("name") == "Highest":
                return httpx.Response(400, json={"errors": {"priority": "Highest unavailable"}})
            state["next_issue"] += 1
            state["created_issues"] += 1
            key = f"KAN-{state['next_issue']}"
            state["issues"][key] = {
                "summary": fields["summary"],
                "labels": list(fields["labels"]),
                "issuetype": fields["issuetype"]["name"],
                "priority": (fields.get("priority") or {}).get("name"),
                "status": "To Do",
                "issuelinks": [],
                "remotelinks": [],
            }
            return httpx.Response(201, json={"key": key})

        m_trans = re.fullmatch(r"/rest/api/3/issue/([^/]+)/transitions", path)
        if m_trans:
            key = m_trans.group(1)
            if request.method == "GET":
                return httpx.Response(200, json={"transitions": [{"id": "31", "name": "Done"}]})
            state["issues"][key]["status"] = "Done"
            return httpx.Response(204)

        m_issue = re.fullmatch(r"/rest/api/3/issue/([^/]+)", path)
        if m_issue and request.method == "GET":
            key = m_issue.group(1)
            return httpx.Response(200, json={"fields": {"issuelinks": state["issues"][key]["issuelinks"]}})

        if request.method == "POST" and path == "/rest/api/3/issueLink":
            body = json.loads(request.content.decode("utf-8"))
            in_k = body["inwardIssue"]["key"]
            out_k = body["outwardIssue"]["key"]
            state["created_links"] += 1
            state["issues"][in_k]["issuelinks"].append({"outwardIssue": {"key": out_k}})
            return httpx.Response(201)

        m_rl = re.fullmatch(r"/rest/api/3/issue/([^/]+)/remotelink", path)
        if m_rl:
            key = m_rl.group(1)
            if request.method == "GET":
                return httpx.Response(200, json=state["issues"][key]["remotelinks"])
            body = json.loads(request.content.decode("utf-8"))
            state["created_remotelinks"] += 1
            state["issues"][key]["remotelinks"].append(body)
            return httpx.Response(201, json={"id": state["created_remotelinks"]})

        if request.method == "GET" and path == "/wiki/api/v2/spaces":
            return httpx.Response(200, json={"results": [{"id": "777", "key": "ENG"}]})

        if request.method == "GET" and path == "/wiki/api/v2/pages":
            title = qs.get("title", [""])[0]
            page = state["pages"].get(title)
            return httpx.Response(200, json={"results": [page] if page else []})

        if request.method == "POST" and path == "/wiki/api/v2/pages":
            body = json.loads(request.content.decode("utf-8"))
            state["next_page"] += 1
            state["created_pages"] += 1
            pid = str(state["next_page"])
            page = {
                "id": pid,
                "title": body["title"],
                "_links": {"webui": f"/wiki/spaces/ENG/pages/{pid}"},
            }
            state["pages"][body["title"]] = page
            return httpx.Response(200, json=page)

        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    transport = httpx.MockTransport(_handler)
    first = seeder.seed_live_site(
        "https://demo.atlassian.net", "KAN", "ENG", "lead@example.com", "tok", transport=transport
    )
    assert state["created_issues"] == 10
    assert state["created_links"] == 5
    assert state["created_remotelinks"] == 2
    assert state["created_pages"] == 2

    # Ensure UI seeder rg-demo-* labels match and Confluence URLs avoid double /wiki/wiki/
    r24_key = first["seeded_releases"]["2.4_risky"]
    assert "rg-demo-2-4-risky" in state["issues"][r24_key]["labels"]
    rl_url = state["issues"][r24_key]["remotelinks"][0]["object"]["url"]
    assert rl_url.startswith("https://demo.atlassian.net/wiki/spaces/ENG/pages/")
    assert "/wiki/wiki/" not in rl_url

    # Second run is 100% idempotent (0 duplicate issues, links, remotelinks, or pages)
    second = seeder.seed_live_site(
        "https://demo.atlassian.net", "KAN", "ENG", "lead@example.com", "tok", transport=transport
    )
    assert second == first
    assert state["created_issues"] == 10
    assert state["created_links"] == 5
    assert state["created_remotelinks"] == 2
    assert state["created_pages"] == 2
