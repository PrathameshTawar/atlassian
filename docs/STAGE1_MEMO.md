# Release Gate — Stage 1 Memo & Architecture Decisions

> **Status:** Aligned to Codegeist 2026 Build Doc (Dec 10, 2026) · Target Devpost Draft: **Dec 21, 2026** · Live Window: **Through Feb 15, 2027**

---

## 1. Product Summary

**Release Gate** is an assignable Jira Rovo agent built on Atlassian Forge (`rovo:agentConnector`) with a hosted FastAPI A2A remote. When an engineering lead or release manager assigns a release epic/ticket to `@ReleaseGate`, the agent evaluates Jira blockers, Confluence runbooks, Confluence AI eval/decision pages, and Teamwork Graph relationships, then posts a cited **Evidence Brief** recommending **`GO`**, **`RISKY`**, **`NO-GO`**, or **`INSUFFICIENT EVIDENCE`** with a confidence level (`high`, `medium`, `low`), **5 or fewer cited reasons**, **"What would change this verdict"**, a 3-line trust footer, and a `Copy for Slack:` summary.

**Rules decide; the model only explains.** Deterministic policy gates compute the verdict class and verify every URL/key before Google Gemini generates the short explanation.

---

## 2. Updated Design Decisions & Challenged Assumptions

1. **Non-Authoritative Evidence Brief (Comment-Only Default):**
   - Release Gate never deploys, blocks CI pipelines, or mutates issue workflows by default (`AUTO_CREATE_FOLLOWUPS=false`). People decide; opt-in follow-up task creation remains available when explicitly requested.
2. **Primary Teamwork Graph Path vs. Optional Connector Stretch:**
   - Reading linked **Confluence evaluation / decision pages** and **graph-linked related incidents** via user-scoped Teamwork Graph queries (`/gateway/api/graphql/twg`) is the primary path—avoiding third-party connector OAuth friction.
   - `graph:connector` (`@forge/teamwork-graph`) stays in `forge-app/` as an optional/stretch module (`atlassian:deployment` + `atlassian:document`). If Spike B fails or is behind schedule on Dec 15, `graph:connector` and `rovo:mcp` are cut without breaking the core verdict flow.
3. **Refusing to Guess (`INSUFFICIENT EVIDENCE`):**
   - Missing AI evaluation evidence or unverified deployment/runbook state returns `INSUFFICIENT EVIDENCE` (`confidence: low`) rather than silently guessing `GO` or inflating `RISKY`.
4. **Hard Blockers (`NO-GO`) vs. Soft Warnings (`RISKY`) & Re-Run Change Notes:**
   - **Hard Blockers (`NO-GO`):** Open P0/Highest bugs, open P0/P1 incidents (including graph-discovered active incidents), failed staging deployment, or AI eval below thresholds (`< 85%` pass or `< 100%` safety).
   - **Soft Warnings (`RISKY`):** Open High/P2 defects, stale runbook (`> 90d`), stale eval (`> 14d`), recent resolved graph-linked incident (`<= 14d`), deployment `in_progress`, or restricted resources omitted due to user permissions (`Evidence may be incomplete`).
   - **Change Notes:** Persisting prior release verdict state in SQLite lets re-runs emit explicit deltas (`NO-GO -> GO because PAY-412 resolved`).
5. **Day 1 Rovo Fallback Protocol:**
   - If `rovo:agentConnector` is blocked on a dev site past Day 1 EOD (Dec 10), `/api/v1/evaluate` serves the exact same FIT-authenticated pipeline from a Jira issue action/panel or `rovo:agent` + `rovo:action` without throwing away backend logic.

---

## 3. Stage 3 Evaluation Targets (118 Behaviors & 30-Release Labeled Set)

- **118-Behavior Inventory:** `44 P0` (of which `38` are launch-blocking at `100%`), `56 P1` (`>= 51/56`, `90%` target), `18 P2` (post-Dec 22).
- **30 Synthetic Labeled Releases:** `8 GO`, `8 RISKY`, `8 NO-GO`, `6 INSUFFICIENT EVIDENCE` — requiring **`0 of 14` false GO**, **`>= 27 of 30` exact accuracy**, and **`0` uncited claims**.
- **Latency & Guardrails:** `<= 5s` first streaming progress, `<= 30s` p50 verdict, `<= 60s` p95 verdict, daily spend cap, and maintenance kill switch.
