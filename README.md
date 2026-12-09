# Release Gate — Assignable Rovo Release Readiness Agent

**Release Gate** is an Atlassian Forge app (`rovo:agentConnector` + `graph:connector` + `jira:projectPage`) backed by a Python FastAPI Forge Remote service. Assigning a Jira release ticket to `@ReleaseGate` evaluates Jira blockers, Confluence runbook freshness, and external CI deployment / AI eval objects ingested into Teamwork Graph, then posts a cited **GO / RISKY / NO-GO** Evidence Card in Atlassian Document Format (ADF).

---

## Repository Layout

- `docs/STAGE1_MEMO.md` — Sharpened Stage 1 product memo, answers to the 3 open design questions, and verified Forge platform constraints.
- `forge-app/` — Atlassian Forge manifest (`rovo:agentConnector`, `graph:connector`, `jira:projectPage`), `@forge/teamwork-graph` ingestion handlers, and 1-click Demo Release Scenario UI.
- `backend/` — Python FastAPI Forge Remote service with cryptographic FIT verification (`PyJWT` + JWKS), prompt-injection/SSRF sanitization, deterministic release policy gates, Google Gemini structured verdict synthesis, SQLite task/idempotency persistence, and pytest evaluation suite.
- `scripts/smoke_check.ps1` — Local verification helper to run the test suite and verify server `/health`.

---

## Local Verification (Works Offline Without Forge / Dev Site)

Run the FastAPI test suite right now in `d:\atlessian\backend`:

```powershell
cd d:\atlessian\backend
pytest -v
```

Start the local FastAPI remote server in fixture + deterministic mock mode:

```powershell
cd d:\atlessian\backend
uvicorn app.main:app --host 127.0.0.1 --port 8080
```

---

## Day 0–2 Atlassian Setup (When Ready for Live Dev Site)

1. **Install Forge CLI & log in:**
   ```powershell
   npm install -g @forge/cli
   forge login
   ```
2. **Spin up a free Atlassian Cloud Developer Site:**
   Visit https://go.atlassian.com/cloud-dev
3. **Install Forge app dependencies & register the app:**
   ```powershell
   cd d:\atlessian\forge-app
   npm install
   forge register
   ```
4. **Configure remote endpoint & secrets:**
   - Deploy `backend/` to a stable HTTPS host (e.g., Render, Railway, or AWS ECS/Lambda) and set `remotes[0].baseUrl` in `forge-app/manifest.yml`.
   - Copy `backend/.env.example` to `backend/.env`, set `FORGE_APP_ID` to your registered app UUID, set `PROVIDER_MODE=live`, and set `LLM_MODE=gemini` with `GEMINI_API_KEY`.
5. **Lint, deploy, and install:**
   ```powershell
   cd d:\atlessian\forge-app
   forge lint
   forge deploy
   forge install
   ```
