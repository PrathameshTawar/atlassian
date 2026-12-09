# Release Gate — Stage 1 Memo & Architecture Decisions

> **Status:** Stage 1 sharpened (Dec 9, 2026) · Target Codegeist Deadline: **Mon, Dec 21, 2026 (IST)**

---

## 1. Product Summary

**Release Gate** is an assignable Rovo AI agent built on Atlassian Forge (`rovo:agentConnector` + `graph:connector` + Forge Remote FastAPI backend). When an engineer or release manager assigns a Jira release ticket or epic to `@ReleaseGate`, the agent queries user-scoped release evidence across Jira, Confluence, and external CI/AI-eval objects ingested into Atlassian's **Teamwork Graph**, then posts a cited **GO / RISKY / NO-GO** Evidence Card comment in Atlassian Document Format (ADF) and idempotently files owner-assigned follow-up tasks for unresolved blockers.

---

## 2. Answers to the 3 Stage 1 Sharpening Questions

### Q1. Why does this genuinely require Teamwork Graph instead of plain Jira REST APIs?

Plain Jira REST APIs only see Jira issue fields and native issue links. They cannot natively see **external AI evaluation reports** or **staging deployment health** unless those signals are ingested into Atlassian's shared graph and linked to Jira work items.

- **Verified Atlassian platform constraint (from developer docs):**
  - `graph:connector` supports `atlassian:deployment` and `atlassian:document` object types via `@forge/teamwork-graph` (`graph.setObjects()`).
  - Notably, `atlassian:deployment` is **not** currently indexed for direct Rovo Search/Chat experiences, whereas `atlassian:document` **is**, and Teamwork Graph provides curated GraphQL queries (such as `jiraWorkItemLinkedExternalDeployments`, `jiraWorkItemLinkedExternalPullRequests`, `jiraWorkItemComments`, and `jiraWorkItemGoals`) via `/gateway/api/graphql/twg` (or `api.asUser().requestTeamworkGraph(...)`).
  - Raw `cypherQuery` execution is restricted for new apps, so Release Gate relies exclusively on **curated Teamwork Graph queries** + user-scoped Jira/Confluence REST APIs.
- **Concrete Architecture Decision:**
  1. Ingest **Staging Deployment Events** as `atlassian:deployment` (linked via repository/work-item associations) AND **AI Eval Reports** (pass rate, safety/security gate, regression deltas) as `atlassian:document` with explicit ACLs via `graph:connector`.
  2. Query them alongside Jira blockers and Confluence runbooks using user-scoped tokens (`x-forge-oauth-user` / `api.asUser()`).
  3. **The "Caught It" Proof:** In `REL-101`, the Jira description mentions nothing about an AI regression, yet Release Gate catches a failing external AI Eval (`72% pass rate`, safety threshold missed) ingested via `graph:connector` and blocks the release.

---

### Q2. What if the free dev site does not have Rovo / `rovo:agentConnector` enabled on Day 1?

- **Hard Cut-Off Gate:** **End of Day 1 (Thu, Dec 10, 2026 — 24-hour Spike Box).**
- **Day 1 Spike A:** Deploy minimal `rovo:agentConnector` (`protocols.agent2Agent.version: "1.0"`, `jsonRpcTransport`, `appUserToken: enabled`) to `go.atlassian.com/cloud-dev` and verify `@ReleaseGate` appears as an assignable participant in Jira.
- **Immediate Pivot Protocol (if blocked past Dec 10 EOD):**
  - **Fallback A (Zero-Rovo Jira-native):** Keep the exact same FastAPI remote backend, FIT validation, Teamwork Graph ingestion (`graph:connector`), and ADF verdict engine, and invoke `/api/v1/evaluate` from a `jira:issuePanel` / `jira:issueAction` ("Run Release Gate") or Jira automation webhook.
  - **Fallback B (Rovo standard modules):** Switch from `rovo:agentConnector` to `rovo:agent` + `rovo:action` backed by Forge Remote `endpoint`.
- **Zero wasted work:** The FastAPI backend exposes **both** `/a2a/json-rpc` (A2A 1.0 JSON-RPC) and `/api/v1/evaluate` (REST), sharing the exact same policy, FIT verification, and verdict pipeline.

---

### Q3. Who owns the "NO-GO" override? Hard Blockers vs. Soft Warnings.

If every warning blocks shipping, engineers ignore the bot within a week. Release Gate separates policy outcomes into three strict tiers plus an auditable override:

| Tier | Trigger Conditions | Auto-Action | Override Policy |
| :--- | :--- | :--- | :--- |
| `NO-GO` (Hard Blocker) | Open P0/Highest bug, active P0/P1 incident, failed staging deploy, or AI eval failing launch-blocking safety (`< 100%`) or pass threshold (`< 85%`) | Auto-creates owner-assigned remediation subtask(s) linked to parent release (idempotent) | Requires explicit emergency waiver comment (`release-gate-override: <reason>`) by an authorized Release Manager / Project Lead; verdict remains flagged as **Waived NO-GO** in audit footer |
| `RISKY` (Soft Warning) | Stale Confluence runbook (`> 90 days`), missing staging deploy signal, missing AI eval record, or open P2/Medium defects | Lists mitigation actions without auto-filing blocker subtasks unless requested | Acknowledged via explicit risk acceptance or resolved on next re-run |
| `GO` (Ready) | Zero hard blockers, fresh runbook (`<= 90 days`), healthy staging deploy, passing AI eval (`>= 85%` overall, `100%` safety) | Posts green Evidence Card + audit timestamp | None required |

---

## 3. Verified Security & Forge Remote Design

1. **Forge Invocation Token (FIT) Verification:**
   - Every Forge Remote request carries `Authorization: Bearer <FIT>`.
   - FastAPI verifies signature against Atlassian JWKS (`https://forge.cdn.prod.atlassian-dev.net/.well-known/jwks.json`), enforcing `iss == "forge/invocation-token"`, `aud == "ari:cloud:ecosystem::app/{appId}"`, and `5s` clock-skew tolerance.
   - Missing/expired FIT -> `401 Unauthorized`; tampered signature / wrong audience or issuer -> `403 Forbidden`.
2. **User-Scoped Permissions (Zero Admin Bypass):**
   - Uses `appUserToken` (`x-forge-oauth-user`) rather than `appSystemToken` when querying Jira, Confluence, or Teamwork Graph.
   - Restricted projects/pages unreadable by the invoking user are omitted before LLM summarization—never leaked in titles, summaries, or citations.
3. **Prompt Injection & Untrusted Text Isolation:**
   - Deterministic policy rules compute verdict status and validate all clickable URLs/ticket keys **outside** the LLM.
   - Untrusted issue descriptions, comments, and Confluence excerpts are stripped of zero-width/control characters, sanitized against `javascript:` / phishing / SSRF links, and wrapped strictly as inert data for narrative summarization.
