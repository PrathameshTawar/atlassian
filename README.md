# Release Gate — Assignable Rovo Release Readiness Agent

**Release Gate** is an Atlassian Forge app (`rovo:agentConnector` + `graph:connector` + `jira:projectPage`) backed by a Python FastAPI Forge Remote service. Assigning a Jira release ticket to `@ReleaseGate` queries Jira blockers, Confluence runbook freshness, and external CI deployment / AI eval objects ingested into Atlassian **Teamwork Graph**, then posts a cited **GO / RISKY / NO-GO** Evidence Card in Atlassian Document Format (ADF) and creates owner-assigned follow-up tasks idempotently.

For judge walkthrough instructions, see [JUDGES.md](JUDGES.md). For Stage 1 architectural decisions and fallback gates, see [docs/STAGE1_MEMO.md](docs/STAGE1_MEMO.md).

---

## Architecture

```mermaid
flowchart LR
    U["Engineer / Release Manager<br/>Assigns REL-101 to @ReleaseGate"] --> J["Jira Cloud<br/>(rovo:agentConnector + jira:projectPage)"]
    CI["CI Deploy & AI Eval Signals"] --> GC["Forge graph:connector<br/>(@forge/teamwork-graph)"]
    GC --> TWG["Atlassian Teamwork Graph<br/>(atlassian:deployment + atlassian:document)"]
    J -->|"A2A 1.0 JSON-RPC + FIT + x-forge-oauth-user"| API["FastAPI Forge Remote<br/>(HTTPS Backend)"]
    API --> FIT["FIT JWKS Verifier &<br/>Injection/SSRF Sanitizer"]
    FIT --> Rules["Deterministic Policy Gates<br/>(Hard Blocker vs Soft Warning)"]
    API <-->|"User-scoped REST + GraphQL (/gateway/api/graphql/twg)"| TWG
    Rules --> Gemini["Google Gemini Structured Output<br/>(Schema Repair + Citation Guard)"]
    Gemini --> ADF["ADF Release Evidence Card +<br/>Idempotent SQLite Follow-ups"]
    ADF -->|"Comment + Subtasks"| J
```

---

## Repository Layout

- `JUDGES.md` — Clean-site install walkthrough and live test scenarios for evaluators.
- `docs/STAGE1_MEMO.md` — Stage 1 product memo, answers to the 3 open design questions, and Day 1 Rovo cut-off protocol.
- `forge-app/` — Atlassian Forge app (`rovo:agentConnector`, `graph:connector`, `jira:projectPage`, `@forge/teamwork-graph` ingestion, and Demo Seeder UI). Note: `rovo:mcp` is intentionally excluded per the Stage 2 scope cut-list.
- `backend/` — FastAPI remote backend, FIT JWKS verifier, sanitizer, deterministic policy engine, Gemini structured verdict synthesizer, SQLite task/idempotency store, `Dockerfile`, `requirements.txt`, `render.yaml`, and `railway.json`.
- `scripts/smoke_check.ps1` — Verifies `/health` (`200`), unsigned `/a2a/json-rpc` (`401` FIT gate), `< 2s` response time, and optional pytest execution.

---

## What Data Leaves Atlassian & Security Model

1. **Authentication Boundary:** Every inbound request to FastAPI must carry a valid Atlassian **Forge Invocation Token (FIT)** signed by Atlassian's JWKS (`iss == "forge/invocation-token"`, `aud == forge_app_ari`, `5s` clock-skew tolerance). Unsigned or expired tokens return `401`; tampered/wrong-audience/wrong-issuer tokens return `403`.
2. **User-Scoped Access (Zero Admin Bypass):** Live reads use `x-forge-oauth-user` (`appUserToken`), never `appSystemToken`, so restricted Jira projects and Confluence pages inaccessible to the invoking user are excluded before policy evaluation or LLM prompting.
3. **What Goes to Gemini (`LLM_MODE=gemini`):** Only sanitized, bounded metadata (checked policy statuses, truncated summaries stripped of zero-width Unicode and prompt-injection directives, and allowlisted URLs/keys). Raw secrets, OAuth tokens, and restricted resource titles are never sent to the model or written to logs.

---

## Automated Evaluation Snapshot

### Currently Verified (Offline Fixture & Cryptographic FIT Suite)
Executed via `python -m pytest -v` in `backend/` (**21/21 passed in 0.91s**):

| Category | Verified Tests | Result | Scope & Conditions |
| :--- | :--- | :--- | :--- |
| FIT Auth & Startup Validation | 9 | 9/9 PASSED | Ephemeral RSA-2048 JWKS crypto verification (`401` unsigned/expired, `403` tampered/wrong aud/iss/HS256, `5s` skew leeway, prod env guard). |
| A2A Protocol, Verdicts & Gemini Repair | 5 | 5/5 PASSED | A2A `message/send` + `GetTask` persistence across restart, `REL-101` (`NO-GO`), `REL-102` (`GO`), `REL-103`/`REL-104` (`RISKY`), Flip-to-Green, idempotency, waiver override, mocked Gemini JSON repair & hallucinated-key stripping. |
| Security, Scale & Resilience | 7 | 7/7 PASSED | Non-admin exclusion of restricted `SEC-999` + runbook (`REL-301`), prompt-injection & SSRF/XSS sanitization (`REL-201`), 55-issue circular-link truncation, partial Teamwork Graph failure degradation (`REL-501`), kill switch (`503`), spend cap (`429`), user-token enforcement on `LiveAtlassianProvider`. |

### Planned Day 8 Expansion (Stage 3 Target)
- Expand automated fixture suite toward the **105-behavior matrix** (`>= 85%` overall target, `100%` launch-blocking security target) and log live site clean-install + p95 latency metrics after deploying `forge-app/` to an Atlassian Cloud developer site.

---

## Local Verification & Smoke Check

Run the unit/integration suite:

```powershell
cd d:\atlessian\backend
python -m pytest -v
```

Run the end-to-end smoke check (starts local `uvicorn`, checks `/health == 200` under `2s` and unsigned `/a2a/json-rpc == 401`, and optionally runs `pytest`):

```powershell
pwsh -File d:\atlessian\scripts\smoke_check.ps1 -RunTests
```

Check a live hosted HTTPS backend:

```powershell
pwsh -File d:\atlessian\scripts\smoke_check.ps1 -BaseUrl https://your-backend.onrender.com
```

---

## Production Hosting & Forge Setup (Day 0–7)

### 1. Deploy FastAPI Backend (`backend/`)
- **Docker:** `docker build -t release-gate-backend ./backend && docker run -p 8000:8000 -v release_gate_data:/data --env-file ./backend/.env release-gate-backend`
- **Render / Railway:** Configurations are provided in [backend/render.yaml](backend/render.yaml) and [backend/railway.json](backend/railway.json) with `/data` persistent disk for SQLite (`SQLITE_DB_PATH=/data/release_gate.db`) and `/health` healthchecks.
- Set `APP_ENV=production`, `PROVIDER_MODE=live`, `LLM_MODE=gemini`, `FORGE_APP_ID`, and `GEMINI_API_KEY`.

### 2. Register & Deploy Forge App (`forge-app/`)
```powershell
npm install -g @forge/cli
forge login
cd d:\atlessian\forge-app
npm install
forge register
# Update remotes[0].baseUrl in forge-app/manifest.yml with your HTTPS backend URL
npm run check
forge deploy
forge install
```
