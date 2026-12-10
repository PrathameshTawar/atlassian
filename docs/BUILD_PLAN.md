# Release Gate: 10-Day Build Plan for Codegeist 2026

| Field | Value |
| :--- | :--- |
| **Deadline** | Tue Dec 22, 2026, 12:00 PM PT (Wed Dec 23, 1:30 AM IST) |
| **Build days** | Day 1 Thu Dec 10 (evening only) to Day 10 Sat Dec 19 |
| **Buffer** | Sun Dec 20 to Tue Dec 22: re-test and fix launch-blocking bugs only |
| **Effort assumed** | Solo, ~6 focused hours/day (~55 hours total) |
| **Category** | Apps for Software Teams |
| **Bonus tags** | Best Agents (Rovo/Assignable) and Best Teamwork Graph integration (`rovo:mcp` only if Day 9 allows) |

---

## 1. Scope & Verdict Rules v1

Evaluate in order; first match wins:

| # | Condition | Verdict |
| :--- | :--- | :--- |
| 1 | Any open Blocker, any failing eval metric, or a Sev1 incident opened in the last 72 h | `NO-GO` |
| 2 | Missing evidence: no linked issues, no eval report, or the graph query did not complete | `INSUFFICIENT EVIDENCE` |
| 3 | 2 or more open High bugs, an eval report older than 14 days, or a Sev2 incident in the last 72 h | `RISKY` |
| 4 | None of the above | `GO` |

- **Eval report:** A Confluence page linked to the epic with a table (`metric, value, threshold, date`). Parse the table in code; the model never reads metric values directly.
- **Incident:** A Jira issue of type `Incident`, with severity derived from priority.
- **Context items:** Items such as an incident resolved/opened older than 72 h may be cited as reasons (`[found via Teamwork Graph]`) without altering the verdict class.

### Seed Data (4 Core Releases + 30 Labeled Set)

| Release | Setup | Expected |
| :--- | :--- | :--- |
| `2.3 Clean` | 8 issues Done; fresh eval >= threshold; no incidents | `GO` |
| `2.4 Risky` | 2 open High bugs; eval report 16 days old; `INC-77` (resolved 6 days ago) reachable via Teamwork Graph | `RISKY` |
| `2.5 Blocked` | 1 open Blocker; everything else fine | `NO-GO` |
| `2.6 No eval` | Linked issues present, no eval report | `INSUFFICIENT EVIDENCE` |

---

## 2. Day-1 Spikes (1 Hour Each)

| Spike | Test | Go | Fallback |
| :--- | :--- | :--- | :--- |
| **A** | Run `atlassian-labs/explore-forge-remote-agent` on dev site and assign its Simulator agent | Agent replies in Jira | `rovo:agent` + actions (still qualifies for Best Agents) |
| **B** | Deploy stub `graph:connector` (`write:object:jira`, `read:object:jira`, `delete:object:jira` + `@forge/teamwork-graph`) | Deploys and installs cleanly | Skip connector write; Teamwork Graph reads alone qualify |
| **C** | Run 1 curated or persisted Teamwork Graph query from remote (`forge-twg-remote-example`) | Returns seeded relationships | Two-hop path (`epic > Confluence page > incident`); tag graph-found only if returned by query |

---

## 3. Day-by-Day Schedule (Dec 10 – Dec 22)

- **Day 1 (Thu Dec 10 evening):** Devpost registration, Node 24 (`v24.21.0` ready), `@forge/cli`, `forge login`, dev site (`go.atlassian.com/cloud-dev`), clone & run `explore-forge-remote-agent`, add plan + `docs/decisions.md`, add Forge MCP server (`https://mcp.atlassian.com/v1/forge/mcp`).
- **Day 2 (Fri Dec 11):** Spikes B & C (`docs/decisions.md`), skeleton Forge app + remote deployed, 4-release seed script + Confluence eval pages + `INC-77`.
- **Day 3 (Sat Dec 12):** A2A pipeline (`collect -> evaluate -> compose`), FIT verification, user-scoped Jira reads, Verdict Rules v1 unit tests.
- **Day 4 (Sun Dec 13):** Teamwork Graph curated/persisted queries, deterministic Confluence eval table parser, evidence IDs + `"found via Teamwork Graph"` tagging (`2.4` cites `INC-77`).
- **Day 5 (Mon Dec 14 — CHECKPOINT):** Bounded Gemini narration + template fallback, citation validator (`0` uncited claims), progress streaming (`< 5s`), `"what would change this verdict"`, confidence, verdict history + re-run flip Change Note.
- **Day 6 (Tue Dec 15):** Stable HTTPS host + persistent task store, secrets manager, spend cap, kill switch, health endpoint, uptime monitor, per-site rate limit, 7-day text purge.
- **Day 7 (Wed Dec 16):** Hardening I — fixture replay harness, automated P0 rows (2-user ACLs, prompt injection, tokens, dependency failures, spend cap).
- **Day 8 (Thu Dec 17):** Hardening II — 30-release labeled set (`>= 27/30`, `0/14` false GO), 20-issue latency runs (`p95 <= 5s` progress, `p50 <= 30s` / `p95 <= 60s` verdict), 3 clean-site installs, idempotent demo seeder, clear Rovo-off message, `JUDGES.md`.
- **Day 9 (Fri Dec 18 — CODE FREEZE):** 1080p Evidence Card polish (`Copy for Slack`, 3-line trust note), pinned demo issue, 3-minute stranger test, `>= 51/56` P1 pass, optional `rovo:mcp` (`get-release-verdict`) only if midday green.
- **Day 10 (Sat Dec 19):** Demo video (`< 5m`, public YouTube), final README / `JUDGES.md` / data-handling statement, Devpost draft & fresh-account install link test.
- **Buffer (Dec 20 – Dec 22):** Clean-site P0 regression & launch-blocking fixes only.

---

## 4. Ship Gates & Cut Order

- **Launch-blocking (`38` rows):** `100%` pass.
- **False GO:** `0 of 14` (`NO-GO` or `INSUFFICIENT EVIDENCE` returning `GO`).
- **Labeled Set Accuracy:** `>= 27 of 30`.
- **Latency:** First progress `p95 <= 5s`; verdict `p50 <= 30s`, `p95 <= 60s`.
- **Readability:** `>= 4 of 5` verdicts read correctly by a stranger in `20s`.
- **P1 Rows:** `>= 51 of 56` (`90%`) at code freeze.
- **Cut Order if Behind:** (1) `rovo:mcp`, (2) `graph:connector` write, (3) `rovo:agent` + actions fallback, (4) streaming progress, (5) follow-up tasks + Copy for Slack.
