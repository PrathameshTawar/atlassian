# Release Gate — Assignable Rovo Release Readiness Agent

**Release Gate** is an Atlassian Forge app (`rovo:agentConnector`) backed by a Python FastAPI Forge Remote service. Assigning a Jira release epic or ticket to `@ReleaseGate` queries Jira blockers, Confluence runbooks, Confluence AI eval tables (`metric, value, threshold, date`), and Atlassian **Teamwork Graph** relationships, then posts a cited **Evidence Brief** recommending **`GO`**, **`RISKY`**, **`NO-GO`**, or **`INSUFFICIENT EVIDENCE`** with a confidence level, **5 or fewer cited reasons**, **"What would change this verdict"**, re-run **Change Notes**, a 3-line trust footer, and a `Copy for Slack:` summary.

**Rules decide; the model only explains.** Release Gate is comment-only by default (`AUTO_CREATE_FOLLOWUPS=false`)—it recommends with evidence and people decide.

- Judge guide: [JUDGES.md](JUDGES.md)
- Data handling & security statement: [docs/DATA_HANDLING.md](docs/DATA_HANDLING.md)
- Demo recording script (`< 5m`): [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md)
- 10-day build plan & decisions: [docs/BUILD_PLAN.md](docs/BUILD_PLAN.md) · [docs/decisions.md](docs/decisions.md)
- Automated gate report: [docs/eval_status_report.md](docs/eval_status_report.md)
- Devpost submission draft: [docs/DEVPOST_SUBMISSION.md](docs/DEVPOST_SUBMISSION.md)

---

## Architecture

```mermaid
flowchart LR
    U["Engineering Lead<br/>Assigns Release Epic to @ReleaseGate"] --> J["Jira Cloud<br/>(rovo:agentConnector + jira:projectPage)"]
    CONF["Confluence Eval Tables & Runbooks"] --> J
    TWG["Atlassian Teamwork Graph<br/>(/graphql/twg + /gateway/api/graphql/twg)"]
    GC["Optional Stretch: Forge graph:connector<br/>(@forge/teamwork-graph)"] --> TWG
    J -->|"A2A 1.0 JSON-RPC (SendMessage polling default;<br/>streaming: false in manifest) + FIT + x-forge-oauth-user"| API["FastAPI Forge Remote<br/>(HTTPS Backend)"]
    API --> FIT["FIT JWKS Verifier,<br/>Site Rate Limit & Sanitizer"]
    FIT --> Rules["Verdict Rules v1 (Order 1->4)<br/>NO-GO / INSUFFICIENT EVIDENCE / RISKY / GO"]
    API <-->|"User-scoped Jira REST + Confluence v2/Two-Hop + TWG"| TWG
    Rules --> Cit["Citation Validator<br/>(0 Uncited Claims)"]
    Cit --> Gemini["Google Gemini Structured Narration<br/>(Template Fallback)"]
    Gemini --> ADF["Full Markdown A2A Reply + ADF Card<br/>(<=5 Cited Reasons, Change Note, Slack Line)"]
    ADF -->|"A2A Reply (@ReleaseGate) + Comment (x-forge-oauth-user)"| J
```

---

## Repository Layout

- `JUDGES.md` — 3-minute install, idempotent Demo Seeder walkthrough, and Rovo-off fallback instructions.
- `docs/` — `BUILD_PLAN.md`, `decisions.md`, `STAGE1_MEMO.md`, `DATA_HANDLING.md`, `DEMO_SCRIPT.md`, `eval_status_report.md`, and `DEVPOST_SUBMISSION.md`.
- `forge-app/` — Atlassian Forge app (`rovo:agentConnector`, idempotent `jira:projectPage` Demo Seeder + fallback evaluator, and optional/stretch `graph:connector`).
- `backend/` — FastAPI A2A (`message/send`, SSE `message/stream`, `tasks/get`) remote backend, FIT JWKS verifier, sanitizer, per-site rate limiter, Verdict Rules v1, deterministic Confluence HTML table parser, citation validator, Gemini narrator, SQLite 7-day data-minimization store, `Dockerfile`, `requirements.txt`, `render.yaml`, and `railway.json`.
- `scripts/` — `seed_atlassian_site.py` (offline fixture verifier & live Jira/Confluence seeder), `run_evals.py` (118-behavior tracker & pytest gate runner), `benchmark_latency.py` (20-issue TCP HTTP/SSE latency probe), and `smoke_check.ps1` (`/health` + `401` FIT probe).

---

## What Data Leaves Atlassian & Security Model

1. **Authentication Boundary:** Every inbound request requires a signed Atlassian **Forge Invocation Token (FIT)** verified via JWKS (`iss == "forge/invocation-token"`, `aud == forge_app_ari`, `5s` clock-skew tolerance). Unsigned/expired tokens return `401`; tampered/wrong-audience/wrong-issuer/HS256 tokens return `403`.
2. **User-Scoped Permissions & Attribution Clarity:** Live reads use `x-forge-oauth-user` (`appUserToken`), never `appSystemToken`, so restricted Jira issues and Confluence pages inaccessible to the invoking user are omitted before LLM narration. When invoked via `@ReleaseGate`, the **A2A reply** (`status.message` in `text/markdown`) carries the full rendered Evidence Brief under `@ReleaseGate`, while the mirrored Jira issue comment posts via `x-forge-oauth-user` under the invoking user's permissions.
3. **Provenance Integrity & 7-Day Purge:** Only items returned directly by Teamwork Graph GraphQL queries (`jiraWorkItemLinkedExternalDeployments` at `/graphql/twg` or `/gateway/api/graphql/twg`) or `graph:connector` ingestion are labeled **`[found via Teamwork Graph]`**; two-hop Confluence storage lookups (`Epic -> Confluence Page -> INC-77`) are honestly labeled **`[found via linked Confluence page]`**. Only sanitized policy findings reach Gemini (`LLM_MODE=gemini`), and full payloads purge from SQLite after 7 days (`DATA_RETENTION_DAYS=7`).

---

## Automated Evaluation Snapshot

Executed via `python scripts/run_evals.py` (**48/48 pytest tests passed; 39/39 automated P0 rows verified; 54/56 P1 rows = 96.4% verified**), `python scripts/benchmark_latency.py`, `npm run typecheck` (`tsc --noEmit`), and `scripts/smoke_check.ps1`:

> **Synthetic vs. Live Scope Note:** The `30/30` (`0/14` false `GO`) suite below is a **synthetic rule-consistency fixture benchmark** generated against Verdict Rules v1 specs—not a replacement for live Atlassian Cloud evaluation. Live evaluation across the 4 seeded releases plus ~10 real releases awaits your live Jira/Confluence Cloud deployment.

| Test Suite / Check | Coverage | Observed Result | Notes |
| :--- | :--- | :--- | :--- |
| `tests/test_health_and_fit.py` | RSA-2048 JWKS FIT verification, JWKS key rotation & `503` outage, clock skew, prod env validation | **10 / 10 PASSED** | Unsigned/expired -> `401`; tampered/wrong-aud/wrong-iss/HS256 -> `403`; JWKS rotation + outage handled cleanly. |
| `tests/test_a2a_and_verdict.py` | A2A `REL-101`, full Markdown A2A reply, ADF card, `INC-77` Confluence vs TWG tag, Change Note flip, Gemini repair | **6 / 6 PASSED** | `[found via linked Confluence page]` vs `[Teamwork Graph]`; idempotent opt-in follow-ups. |
| `tests/test_day3_to_6_hardening.py` | Confluence `<time>`, Rules v1, A2A v1.0, `/graphql/twg` + two-hop `INC-77`, Day 5 guards, Day 6 WAL + `/healthz` + shutdown recovery, Day 8 idempotent reset | **11 / 11 PASSED** | WAL SQLite + `ping()`, clean shutdown recovery, 6h purge loop, `RISKY -> GO` Change Note, SSE `X-Accel-Buffering: no`, idempotent seed reset. |
| `tests/test_day9_memorability_and_p1_suite.py` | Day 9 1080p card density, 3-line trust note, 1-line Slack copy, Hinglish/long-markdown/TZ/boundary edge cases, base64/bidi sanitization, 5-way concurrency, Forge manifest contract | **7 / 7 PASSED** | Tops off **54/56 (`96.4%`)** automated P1 rows against `>= 51/56` (`90%`) Day 9 freeze gate. |
| `tests/test_day10_live_seeder_parity.py` | Live CLI/UI `rg-demo-*` label parity, `Epic`/`Highest` clean-site fallbacks, repeat-run link/page idempotency | **1 / 1 PASSED** | Ensures zero duplicate issues/links when running Forge UI seeder + CLI Confluence seeder together. |
| `tests/test_labeled_benchmark_and_p0.py` | 30-release **synthetic** consistency benchmark, real callback SSE streaming, 10x determinism | **3 / 3 PASSED** | **`30/30` synthetic consistency**, **`0/14` synthetic false GO**, real multi-stage SSE, **`0` uncited claims**. |
| `tests/test_security_and_edge_cases.py` | Live 2-user ACLs (`403` vs `200`), eval-page/comment-hidden prompt injection, dependency retries (`429`/`500`/timeout), scale, kill switch | **10 / 10 PASSED** | HTML comment injection neutralized, zero OAuth tokens in logs, secondary timeouts degrade safely (`INSUFFICIENT EVIDENCE`). |
| `scripts/benchmark_latency.py` | Real TCP `uvicorn` (`20` `SendMessage` + `10` `SendStreamingMessage`, 20-issue scenario) | **PASSED** | Local HTTP/SSE overhead well within `5s` / `30s` / `60s` SLOs (`slos_met: true` under fixture + mock LLM; live Cloud/Gemini RTT adds at runtime). |
| `forge-app` TypeScript (`tsc --noEmit` & `@forge/manifest`/`@forge/lint` client-side) | `manifest.yml`, `src/connector/*`, `src/resolvers/*`, `src/frontend/*` | **PASSED** | `MANIFEST_VALID: true`, `0` lint errors, `0` warnings (`forge login` + `forge deploy` server check pending auth). |
| Live Smoke Probe (`uvicorn`) | `GET /health`, `GET /healthz`, unsigned `POST /a2a/json-rpc` | **3 / 3 PASSED** | `/health -> 200` (`<= 2s`), `/healthz -> 204`, unsigned A2A -> `401`. |

See [docs/eval_status_report.md](docs/eval_status_report.md) for the live-site and human-check items required before final Codegeist submission.

---

## Local Verification & Seeding

Run the 118-behavior eval runner & pytest suite:

```powershell
python scripts/run_evals.py
```

Run the live HTTP smoke check (plus pytest):

```powershell
pwsh -File scripts/smoke_check.ps1 -RunTests
```

Verify local demo & 30-release synthetic fixtures (or seed a live Atlassian Cloud site):

```powershell
python scripts/seed_atlassian_site.py --generate-labeled-only
```

Measure 20-issue HTTP + SSE latency SLOs:

```powershell
python scripts/benchmark_latency.py
```

---

## Live Deployment & Forge Distribution (Stay Live Through Feb 15, 2027)

1. **Deploy an Always-On HTTPS Backend (`backend/render.yaml` / `backend/Dockerfile`):**
   - Deploy `backend/` on an always-on tier (e.g., Render Starter `plan: starter` with persistent disk at `/data`, Fly volume, or Cloud Run `min-instances=1` — **do not** use a sleeping free tier, which misses the 60s SLA and breaks judging through Feb 15, 2027).
   - Set environment variables: `APP_ENV=production`, `PROVIDER_MODE=live`, `LLM_MODE=gemini`, `GEMINI_MODEL=gemini-2.5-flash`, `FORGE_APP_ID=<your-uuid-or-ari>`, `GEMINI_API_KEY=<your-key>`, `AUTO_CREATE_FOLLOWUPS=false`, `DAILY_SPEND_CAP_USD=5.0`, `DATA_RETENTION_DAYS=7`.
   - Point an external uptime monitor at `https://<your-backend-domain>/healthz` (expect `204 No Content`).
   - Verify live deployment + FIT auth enforcement:
     ```powershell
     pwsh -File scripts/smoke_check.ps1 -BaseUrl https://<your-backend-domain>
     ```
2. **Register & Deploy the Forge App (`forge-app/`):**
   - Set `remotes[0].baseUrl` in `forge-app/manifest.yml` to `https://<your-backend-domain>`.
   - Run `forge login`, `forge register` (populates `app.id`), then inside `forge-app/`:
     ```powershell
     npm run check
     forge deploy
     forge install
     ```
   - Enable sharing in **Atlassian Developer Console -> Distribution** to generate the clean-site install link, update [JUDGES.md](JUDGES.md), and test end-to-end on a fresh account (`go.atlassian.com/cloud-dev`).
