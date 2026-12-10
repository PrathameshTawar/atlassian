# Release Gate — Assignable Rovo Release Readiness Agent

**Release Gate** is an Atlassian Forge app (`rovo:agentConnector`) backed by a Python FastAPI Forge Remote service. Assigning a Jira release epic or ticket to `@ReleaseGate` queries Jira blockers, Confluence runbooks, Confluence AI eval/decision pages, and Atlassian **Teamwork Graph** relationships, then posts a cited **Evidence Brief** recommending **`GO`**, **`RISKY`**, **`NO-GO`**, or **`INSUFFICIENT EVIDENCE`** with confidence level, **5 or fewer cited reasons**, **"What would change this verdict"**, re-run **Change Notes**, a 3-line trust footer, and a `Copy for Slack:` summary.

**Rules decide; the model only explains.** Release Gate is comment-only by default (`AUTO_CREATE_FOLLOWUPS=false`)—it recommends with evidence and people decide.

For judge walkthrough instructions, see [JUDGES.md](JUDGES.md). For Stage 1 product decisions and Day 1 Rovo cut-off gates, see [docs/STAGE1_MEMO.md](docs/STAGE1_MEMO.md).

---

## Architecture

```mermaid
flowchart LR
    U["Engineering Lead<br/>Assigns Release Epic to @ReleaseGate"] --> J["Jira Cloud<br/>(rovo:agentConnector + jira:projectPage)"]
    CONF["Confluence Eval & Runbook Pages"] --> TWG["Atlassian Teamwork Graph<br/>(/gateway/api/graphql/twg)"]
    GC["Optional Stretch: Forge graph:connector<br/>(@forge/teamwork-graph)"] --> TWG
    J -->|"A2A 1.0 JSON-RPC (message/send or message/stream)<br/>+ FIT + x-forge-oauth-user"| API["FastAPI Forge Remote<br/>(HTTPS Backend)"]
    API --> FIT["FIT JWKS Verifier &<br/>Injection/SSRF Sanitizer"]
    FIT --> Rules["Deterministic 4-Class Rules<br/>(GO / RISKY / NO-GO / INSUFFICIENT EVIDENCE)"]
    API <-->|"User-scoped REST + GraphQL"| TWG
    Rules --> Gemini["Google Gemini Structured Narration<br/>(Schema Repair + Citation Guard)"]
    Gemini --> ADF["ADF Release Readiness Card<br/>(<=5 Cited Reasons, Change Note, Slack Line)"]
    ADF -->|"Comment Only (Default)"| J
```

---

## Repository Layout

- `JUDGES.md` — 3-minute install, Demo Seeder walkthrough, and the 3 shareable test moments.
- `docs/STAGE1_MEMO.md` — Aligned Codegeist 2026 memo, challenged assumptions, and Day 1 fallback gate.
- `forge-app/` — Atlassian Forge app (`rovo:agentConnector`, `jira:projectPage` Demo Seeder, and optional/stretch `graph:connector`). Note: `rovo:mcp` is intentionally omitted.
- `backend/` — FastAPI A2A (`message/send` + SSE `message/stream`) remote backend, FIT JWKS verifier, sanitizer, 4-class policy engine, Gemini narrator, SQLite task & verdict-history store, `Dockerfile`, `requirements.txt`, `render.yaml`, and `railway.json`.
- `scripts/smoke_check.ps1` — Verifies `/health` (`200`), unsigned `/a2a/json-rpc` (`401` FIT gate), `< 2s` latency, and optional pytest execution.

---

## What Data Leaves Atlassian & Security Model

1. **Authentication Boundary:** Every inbound request to FastAPI requires a valid Atlassian **Forge Invocation Token (FIT)** signed by Atlassian's JWKS (`iss == "forge/invocation-token"`, `aud == forge_app_ari`, `5s` clock-skew tolerance). Unsigned/expired tokens return `401`; tampered/wrong-audience/wrong-issuer/HS256 tokens return `403`.
2. **User-Scoped Permissions (Zero Admin Bypass):** Live reads use `x-forge-oauth-user` (`appUserToken`), never `appSystemToken`, so restricted Jira issues and Confluence pages inaccessible to the invoking user are omitted before LLM narration—and the 3-line trust note discloses that evidence may be incomplete.
3. **What Goes to Gemini (`LLM_MODE=gemini`):** Only sanitized, bounded policy findings (`reasons`, `what_would_change`, truncated safe text stripped of zero-width Unicode and prompt-injection directives). Secrets, OAuth tokens, and restricted titles are never sent to Gemini or logged.

---

## Automated Evaluation Snapshot

### Verified Local Suite & 30-Release Synthetic Benchmark
Executed via `python -m pytest -v` (`25/25` passed in `2.96s`) and `scripts/smoke_check.ps1`:

| Category | Verified Checks | Result | Scope & Conditions |
| :--- | :--- | :--- | :--- |
| Labeled 30-Release Benchmark | 30 synthetic releases (`8 GO`, `8 RISKY`, `8 NO-GO`, `6 INSUFFICIENT EVIDENCE`) | 30/30 PASSED | **0 of 14 false GO**, **0 uncited claims**, `<= 5` reasons per card, 10/10 repeatability across all 4 classes. |
| FIT Auth & Startup Guard | 9 tests | 9/9 PASSED | RSA-2048 JWKS verification (`401` unsigned/expired, `403` tampered/wrong aud/iss/HS256, `5s` skew, prod env checks). |
| A2A, Streaming & Narration | 8 tests | 8/8 PASSED | `message/send`, SSE `message/stream` progress, `GetTask` restart persistence, comment-only default, opt-in follow-up idempotency, `[found via Teamwork Graph]` catch (`INC-77`), `NO-GO -> GO` change note, waiver override, Gemini JSON repair & key guard. |
| Security, Scale & Resilience | 7 tests | 7/7 PASSED | Non-admin exclusion (`REL-301` hiding `SEC-999` + restricted runbook), prompt-injection & SSRF/XSS sanitization (`REL-201`), 55-issue circular-link truncation, partial Teamwork Graph failure (`REL-501`), kill switch (`503`), spend cap (`429`), user-token check on `LiveAtlassianProvider`. |
| Live Smoke Probe | 2 checks | 2/2 PASSED | `GET /health -> 200` (`75ms`) and unsigned `POST /a2a/json-rpc -> 401` against running `uvicorn`. |

### Stage 3 Hardening Roadmap (Target: Dec 20 Code Freeze)
- Expand automated + human evaluation coverage to the **118-behavior inventory** (`38 launch-blocking / 44 P0` at `100%`, `56 P1` at `>= 90%`, `18 P2` post-submission) and record live clean-site p50 (`<= 30s`) / p95 (`<= 60s`) latencies after deploying `forge-app/` to an Atlassian Cloud developer site.

---

## Local Verification & Smoke Check

Run the end-to-end verification suite (pytest + live `uvicorn` smoke probes):

```powershell
pwsh -File d:\atlessian\scripts\smoke_check.ps1 -RunTests
```

Check a live hosted HTTPS backend:

```powershell
pwsh -File d:\atlessian\scripts\smoke_check.ps1 -BaseUrl https://your-backend.onrender.com
```

---

## Production Hosting & Forge Setup

### 1. Deploy FastAPI Backend (`backend/`)
- **Docker:** `docker build -t release-gate-backend ./backend && docker run -p 8000:8000 -v release_gate_data:/data --env-file ./backend/.env release-gate-backend`
- **Render / Railway:** Configurations in [backend/render.yaml](backend/render.yaml) and [backend/railway.json](backend/railway.json) mount `/data` for persistent SQLite (`SQLITE_DB_PATH=/data/release_gate.db`) and probe `/health`.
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
