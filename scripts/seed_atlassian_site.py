"""Idempotent Day-2 seeder for Release Gate.

Supports two modes:
1. --generate-labeled-only (offline): validates/regenerates the 4 demo releases and
   the 30-release synthetic labeled benchmark JSON fixtures.
2. --site https://<site>.atlassian.net --project REL --space ENG (live): idempotently
   creates the 4 core demo releases (2.3 Clean, 2.4 Risky, 2.5 Blocked, 2.6 No Eval),
   child bugs, historical incident INC-77, and Confluence eval table pages via Atlassian REST APIs.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx


def _basic_auth_header(email: str, token: str) -> str:
    raw = f"{email}:{token}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def verify_local_fixtures(repo_root: Path) -> None:
    demo_path = repo_root / "backend" / "fixtures" / "demo_scenarios.json"
    labeled_path = repo_root / "backend" / "fixtures" / "labeled_releases_30.json"
    demo = json.loads(demo_path.read_text(encoding="utf-8"))
    labeled = json.loads(labeled_path.read_text(encoding="utf-8"))

    releases = demo.get("releases", {})
    required_demo = {"REL-101", "REL-102", "REL-103", "REL-204"}
    missing = required_demo - set(releases.keys())
    if missing:
        raise ValueError(f"demo_scenarios.json missing required releases: {sorted(missing)}")

    cases = labeled.get("cases", [])
    if len(cases) != 30:
        raise ValueError(f"Expected 30 labeled releases, found {len(cases)}")

    counts: dict[str, int] = {}
    for item in cases:
        v = item["expected_verdict"]
        counts[v] = counts.get(v, 0) + 1
    expected_counts = {"GO": 8, "RISKY": 8, "NO-GO": 8, "INSUFFICIENT EVIDENCE": 6}
    if counts != expected_counts:
        raise ValueError(f"Unexpected labeled set distribution: {counts} != {expected_counts}")

    print(f"Verified local fixtures: {len(releases)} demo scenarios, {len(cases)} labeled releases ({counts}).")


def _find_jira_issue_by_label(
    client: httpx.Client, site: str, headers: dict[str, str], project: str, label: str
) -> str | None:
    jql = f'project = "{project}" AND labels = "{label}"'
    resp = client.get(
        f"{site}/rest/api/3/search/jql",
        headers=headers,
        params={"jql": jql, "maxResults": 1, "fields": "summary"},
    )
    if resp.status_code != 200:
        return None
    issues = resp.json().get("issues", [])
    return issues[0]["key"] if issues else None


def _ensure_jira_issue(
    client: httpx.Client,
    site: str,
    headers: dict[str, str],
    project: str,
    tag_label: str,
    summary: str,
    issue_type: str,
    priority: str,
    description: str,
    mark_done: bool = False,
) -> str:
    existing = _find_jira_issue_by_label(client, site, headers, project, tag_label)
    if existing:
        return existing

    payload = {
        "fields": {
            "project": {"key": project},
            "summary": summary,
            "issuetype": {"name": issue_type},
            "priority": {"name": priority},
            "labels": ["release-gate-demo", tag_label],
            "description": {
                "type": "doc",
                "version": 1,
                "content": [{"type": "paragraph", "content": [{"type": "text", "text": description}]}],
            },
        }
    }
    resp = client.post(f"{site}/rest/api/3/issue", headers=headers, json=payload)
    if resp.status_code == 400 and issue_type != "Task":
        payload["fields"]["issuetype"] = {"name": "Task"}
        resp = client.post(f"{site}/rest/api/3/issue", headers=headers, json=payload)
    resp.raise_for_status()
    key = str(resp.json()["key"])

    if mark_done:
        trans = client.get(f"{site}/rest/api/3/issue/{key}/transitions", headers=headers)
        if trans.status_code == 200:
            done_t = next(
                (t["id"] for t in trans.json().get("transitions", []) if t["name"].lower() in {"done", "resolved"}),
                None,
            )
            if done_t:
                client.post(
                    f"{site}/rest/api/3/issue/{key}/transitions",
                    headers=headers,
                    json={"transition": {"id": done_t}},
                )
    return key


def _ensure_confluence_eval_page(
    client: httpx.Client,
    site: str,
    headers: dict[str, str],
    space_key: str,
    title: str,
    eval_date: str,
    pass_rate: float,
    safety_rate: float,
    related_note_html: str = "",
) -> dict[str, str]:
    space_resp = client.get(
        f"{site}/wiki/api/v2/spaces", headers=headers, params={"keys": space_key}
    )
    space_resp.raise_for_status()
    results = space_resp.json().get("results", [])
    if not results:
        raise ValueError(f"Confluence space '{space_key}' not found on {site}")
    space_id = results[0]["id"]

    storage_html = (
        "<table><thead><tr><th>metric</th><th>value</th><th>threshold</th><th>date</th></tr></thead>"
        f'<tbody><tr><td>eval_pass_rate</td><td>{pass_rate}</td><td>85</td><td><time datetime="{eval_date}" /></td></tr>'
        f'<tr><td>safety_pass_rate</td><td>{safety_rate}</td><td>100</td><td><time datetime="{eval_date}" /></td></tr></tbody></table>'
        f"{related_note_html}"
    )

    existing = client.get(
        f"{site}/wiki/api/v2/pages",
        headers=headers,
        params={"space-id": space_id, "title": title},
    )
    if existing.status_code == 200 and existing.json().get("results"):
        page = existing.json()["results"][0]
        return {
            "id": str(page["id"]),
            "url": f"{site}/wiki{page.get('_links', {}).get('webui', '')}",
        }

    create_resp = client.post(
        f"{site}/wiki/api/v2/pages",
        headers=headers,
        json={
            "spaceId": space_id,
            "status": "current",
            "title": title,
            "body": {"representation": "storage", "value": storage_html},
        },
    )
    create_resp.raise_for_status()
    page = create_resp.json()
    return {
        "id": str(page["id"]),
        "url": f"{site}/wiki{page.get('_links', {}).get('webui', '')}",
    }


def seed_live_site(site: str, project: str, space: str, email: str, token: str) -> None:
    site = site.rstrip("/")
    headers = {
        "Authorization": _basic_auth_header(email, token),
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    now_utc = datetime.now(timezone.utc)
    fresh_date = now_utc.strftime("%Y-%m-%d")
    stale_16d_date = (now_utc - timedelta(days=16)).strftime("%Y-%m-%d")

    with httpx.Client(timeout=20.0) as client:
        # 1. Core 4 release tickets + blockers + INC-77
        r_clean = _ensure_jira_issue(
            client, site, headers, project, "rg-23-clean",
            "[Demo] Release 2.3 Clean (GO)", "Epic", "Medium",
            "Clean release 2.3 with all child work Done and fresh passing evaluation.",
        )
        r_risky = _ensure_jira_issue(
            client, site, headers, project, "rg-24-risky",
            "[Demo] Release 2.4 — Try me: assign this to Release Gate (RISKY)", "Epic", "High",
            "Release 2.4 with 2 open High bugs and 16-day-old evaluation report.",
        )
        r_blocked = _ensure_jira_issue(
            client, site, headers, project, "rg-25-blocked",
            "[Demo] Release 2.5 Blocked (NO-GO)", "Epic", "Highest",
            "Release 2.5 with an open Blocker bug.",
        )
        r_no_eval = _ensure_jira_issue(
            client, site, headers, project, "rg-26-noeval",
            "[Demo] Release 2.6 Missing Eval (INSUFFICIENT EVIDENCE)", "Epic", "Medium",
            "Release 2.6 with linked work items and no evaluation report.",
        )

        # Child items & historical INC-77 (NOT linked directly to Release 2.4)
        inc_77 = _ensure_jira_issue(
            client, site, headers, project, "rg-inc-77",
            "INC-77: Gateway latency spike on shared payment service", "Incident", "High",
            "Historical incident resolved 6 days ago on shared payment service.",
            mark_done=True,
        )
        b_high1 = _ensure_jira_issue(
            client, site, headers, project, "rg-app-412",
            "APP-412: Retry jitter missing under burst load", "Bug", "High",
            "Open High bug linked to Release 2.4.",
        )
        b_high2 = _ensure_jira_issue(
            client, site, headers, project, "rg-app-418",
            "APP-418: Cache key collision on tenant switch", "Bug", "High",
            "Second open High bug linked to Release 2.4.",
        )
        b_blocker = _ensure_jira_issue(
            client, site, headers, project, "rg-blk-250",
            "Checkout payment idempotency blocker", "Bug", "Highest",
            "Open Blocker preventing Release 2.5.",
        )

        for parent, child in [(r_risky, b_high1), (r_risky, b_high2), (r_blocked, b_blocker)]:
            client.post(
                f"{site}/rest/api/3/issueLink",
                headers=headers,
                json={"type": {"name": "Relates"}, "inwardIssue": {"key": parent}, "outwardIssue": {"key": child}},
            )

        # Confluence eval pages (fresh for 2.3, 16d stale + two-hop INC-77 link for 2.4)
        eval_23 = _ensure_confluence_eval_page(
            client, site, headers, space, "Eval report — Release 2.3", fresh_date, 96.0, 100.0
        )
        inc_note_html = (
            f'<p>Related service incident reference (two-hop graph context): '
            f'<a href="{site}/browse/{inc_77}">{inc_77}</a> (INC-77: Gateway latency spike, resolved 6 days ago).</p>'
        )
        eval_24 = _ensure_confluence_eval_page(
            client,
            site,
            headers,
            space,
            "Eval report — Release 2.4",
            stale_16d_date,
            89.0,
            100.0,
            related_note_html=inc_note_html,
        )

        for issue_key, page in [(r_clean, eval_23), (r_risky, eval_24)]:
            client.post(
                f"{site}/rest/api/3/issue/{issue_key}/remotelink",
                headers=headers,
                json={"object": {"url": page["url"], "title": f"Confluence Eval ({issue_key})"}},
            )
        print(
            json.dumps(
                {
                    "seeded_releases": {
                        "2.3_clean": r_clean,
                        "2.4_risky": r_risky,
                        "2.5_blocked": r_blocked,
                        "2.6_no_eval": r_no_eval,
                        "inc_77": inc_77,
                    }
                },
                indent=2,
            )
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Release Gate Day-2 Seeder")
    parser.add_argument("--generate-labeled-only", action="store_true")
    parser.add_argument("--site", default=os.environ.get("ATLASSIAN_SITE", ""))
    parser.add_argument("--project", default="REL")
    parser.add_argument("--space", default="ENG")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    verify_local_fixtures(repo_root)

    if args.generate_labeled_only or not args.site:
        if not args.generate_labeled_only:
            print("No --site provided; verified local fixtures only.")
        return 0

    email = os.environ.get("ATLASSIAN_EMAIL", "")
    token = os.environ.get("ATLASSIAN_API_TOKEN", "")
    if not email or not token:
        print("Error: ATLASSIAN_EMAIL and ATLASSIAN_API_TOKEN must be set for live seeding.", file=sys.stderr)
        return 2

    seed_live_site(args.site, args.project, args.space, email, token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
