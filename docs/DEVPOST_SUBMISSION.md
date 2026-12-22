# Codegeist 2026 Devpost Submission Draft — Release Gate

> **Target Submission Window:** Save complete draft by **Mon, Dec 21, 2026** · Deadline: **Tue, Dec 22, 12:00 PM PT (Wed, Dec 23, 1:30 AM IST)**
> **Category:** Apps for Software Teams
> **Bonus Tags:** Best Agents (Rovo/Assignable), Best Teamwork Graph Integration

---

## Devpost Copy

**Project Name:** Release Gate  
**Tagline:** Release Gate gives engineering leads a cited go or no-go for every release in 60 seconds.

**The Problem:**  
Before every release, engineering leads and release managers spend `[INSERT MEASURED BASELINE MINUTES]` manually checking Jira blockers, Confluence runbooks, historical incidents, and AI evaluation sheets across tabs. Skipping a check risks shipping regressions; checking everything by hand slows delivery.

**What It Does:**  
Assign a Jira release epic or ticket to **`@ReleaseGate`**. Within 60 seconds, Release Gate posts a structured **Evidence Brief** comment recommending **`GO`**, **`RISKY`**, **`NO-GO`**, or **`INSUFFICIENT EVIDENCE`** with a confidence level, **5 or fewer linked reasons**, **"What would change this verdict"**, re-run **Change Notes**, and a one-line **`Copy for Slack:`** summary.  
- Rules in code decide the verdict (`NO-GO`, `INSUFFICIENT EVIDENCE`, `RISKY`, `GO`).  
- Google Gemini only explains the retrieved, citation-validated evidence.  
- Comment-only by default (`AUTO_CREATE_FOLLOWUPS=false`)—Release Gate recommends with evidence and people decide.

**How We Built It (Technology):**  
- **Atlassian Forge (`rovo:agentConnector` + `jira:projectPage` + optional `graph:connector`):** Makes `@ReleaseGate` assignable/mentionable in Jira and provides a 1-click idempotent Demo Seeder + Rovo-off direct check fallback.
- **Hosted FastAPI A2A 1.0 Remote (`SendMessage` polling default; `SendStreamingMessage` SSE + `GetTask` also implemented):** Verifies Atlassian Forge Invocation Tokens (FIT) cryptographically via JWKS (`iss`, `aud`, `exp`, `nbf`, `5s` skew tolerance), enforces per-site rate limits and daily spend caps, persists verdict history in SQLite for re-run Change Notes, and emits the full Markdown Evidence Brief in the `@ReleaseGate` A2A `status.message` alongside the mirrored ADF Jira comment.
- **User-Scoped Jira, Confluence & Teamwork Graph Reads (`x-forge-oauth-user`):** Queries Jira blockers/children, parses Confluence evaluation tables (`metric, value, threshold, date`) deterministically in code (tagging Confluence two-hop incidents `[found via linked Confluence page]`), and queries Teamwork Graph curated endpoints (`jiraWorkItemLinkedExternalDeployments` at `/graphql/twg` or `/gateway/api/graphql/twg`)—tagging only true Teamwork Graph or `graph:connector` items `[found via Teamwork Graph]`.
- **Safety & Data Minimization:** Strips hidden Unicode, neutralizes prompt-injection directives and SSRF/XSS URLs, validates every reason against retrieved `evidence_id`s (`0` uncited claims), and purges full text payloads after 7 days while retaining task state and evidence IDs.

**Bonus Write-Ups:**  
- **Best Agents (Rovo / Assignable):** Built on `rovo:agentConnector` (`agent2Agent` v1.0 JSON-RPC polling default `streaming: false` in `manifest.yml` per Atlassian's `polling-vs-streaming` guidance, with real stage-callback `SendStreamingMessage` SSE also verified on the backend), returning the complete Markdown Evidence Brief in `@ReleaseGate`'s A2A reply plus a graceful Forge UI fallback when Rovo is disabled.
- **Best Teamwork Graph Integration:** Uses user-scoped Teamwork Graph GraphQL queries (`x-forge-oauth-user` against `/graphql/twg` / `/gateway/api/graphql/twg` for `jiraWorkItemLinkedExternalDeployments`) and an optional `graph:connector` (`@forge/teamwork-graph` `setEntities`) module—explicitly distinguishing true Graph items (`[found via Teamwork Graph]`) from Confluence two-hop REST lookups (`[found via linked Confluence page]`).

**Data Handling Statement (What Leaves Atlassian):**  
1. **Authentication:** Requests carry a signed Atlassian FIT (`Authorization: Bearer <FIT>`) and user-scoped OAuth token (`x-forge-oauth-user`); zero system-wide admin tokens are used for reading Jira/Confluence data.  
2. **Sent to Model (`LLM_MODE=gemini`):** Only sanitized policy findings (`evidence_id`, truncated safe titles, checked statuses, and "what would change" items). OAuth tokens, secrets, and restricted resources invisible to the invoking user never leave Atlassian or enter logs.  
3. **Retention:** SQLite stores task state, release verdict history (for Change Notes), and evidence IDs; full verdict payloads are purged automatically after 7 days (`DATA_RETENTION_DAYS=7`).

---

## Pre-Submit Verification Checklist (Day 10 Ship)

- **Repository URL:** `https://github.com/PrathameshTawar/atlassian`
- **Registered Forge App:** `easy flow` (`ari:cloud:ecosystem::app/3adf8328-9869-43f4-991e-c41b0516ae69`)
- **CI Status (Green):** `https://github.com/PrathameshTawar/atlassian/actions/runs/50482820977`
- **Install Link:** `<PENDING_FORGE_INSTALL_URL>` *(update after `forge deploy` -> Developer Console -> Distribution -> test from fresh Atlassian account)*
- **Live Health Endpoint:** `https://atlassian-218l.onrender.com/health`
- **Public YouTube Demo (`< 5m`):** `<PENDING_YOUTUBE_URL>` *(shot list in [DEMO_SCRIPT.md](DEMO_SCRIPT.md))*
- **Data Handling Doc:** [DATA_HANDLING.md](DATA_HANDLING.md) · **Judge Walkthrough:** [JUDGES.md](../JUDGES.md)

- [x] Offline automated suite (`48/48` pytest checks, `39/39` automated P0 rows, `54/56` P1 rows = `96.4%`, `30/30` **synthetic** rule-consistency fixture checks with `0/14` false `GO`, `0` uncited claims, local 20-issue latency SLOs).
- [x] Final `README.md`, `JUDGES.md`, `docs/BUILD_PLAN.md`, `docs/decisions.md`, `docs/DATA_HANDLING.md`, `docs/DEMO_SCRIPT.md`, `docs/eval_status_report.md`, and `docs/DEVPOST_SUBMISSION.md`.
- [ ] Run `forge login`, deploy always-on HTTPS backend (`plan: starter` + persistent disk `/data` + `DAILY_SPEND_CAP_USD`), set `FORGE_APP_ID` + `GEMINI_API_KEY`, and attach external uptime check to `/healthz`.
- [ ] Complete Day 1–2 Spikes A, B, C on `go.atlassian.com/cloud-dev` (verify live `jiraWorkItemLinkedExternalDeployments` on `/graphql/twg`, FIT JWKS, A2A reply vs. Jira comment identity, and update `docs/decisions.md`).
- [ ] Run the 4 seeded releases plus ~10 real releases on a live site and record real-world accuracy + install results from a fresh Atlassian account across 3 clean sites + the 3-minute stranger readability test (`>= 4/5`).
- [ ] Record `< 5`-minute public YouTube demo showing real Jira footage (30–45s per bonus tag, zero third-party trademarks/music), save Devpost draft, verify editability vs. holding final submit until **Mon, Dec 21** (deadline **Tue, Dec 22, 12:00 PM PT** / **Wed, Dec 23, 1:30 AM IST**).
