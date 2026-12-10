# Release Gate — Engineering & Spike Decisions Log

> Maintained daily per Section 7 of [BUILD_PLAN.md](BUILD_PLAN.md).

---

## Day 1 — Thu Dec 10, 2026 (Setup & Spike A Baseline)
- **Toolchain Verified:** Node `v24.21.0`, npm `12.2.0`, `@forge/cli 14.2.0`, `cloudflared 2026.12.0`, `secretspec 0.21.0`, `yq 4.54.3` (`npm run tools:check` passing).
- **Starter Repo (`_spikes/explore-forge-remote-agent`):** Built and passed **64/64 tests** locally (using Git Bash `--script-shell` on Windows).
- **Manifest & Payload Learnings:** Placed `streaming` under `protocols.agent2Agent.jsonRpcTransport` in `forge-app/manifest.yml` and supported `data.invocationContext.workItem` + `$case` parts in `backend/app/models/a2a.py`.

## Day 2 — Idempotent Seeding & Rovo-Off Fallback
- **Seeders (`forge-app/src/resolvers/demoSeeder.ts`, `scripts/seed_atlassian_site.py`):** Implemented idempotent label-checked seeding for the 4 core releases (`2.3 Clean`, `2.4 Risky`, `2.5 Blocked`, `2.6 No Eval`) + `INC-77` + Confluence HTML eval tables, plus CLI fixture checks for the 30-release labeled benchmark.
- **Rovo Fallback (`forge-app/src/frontend/projectPage.tsx`):** Added clear Rovo-off notice and direct `evaluateFallback` (`invokeRemote`) trigger so sites without Rovo agent assignment can still test the full FIT-authenticated verdict flow.
- **Spikes A / B / C (Live Site):** Remain `PENDING` until user executes `forge login`, creates a `go.atlassian.com/cloud-dev` site, and supplies `FORGE_SITE` / `GEMINI_API_KEY`.

## Days 3–4 — Verdict Rules v1, A2A v1.0 Protocol, Confluence Parser & Live Reads
- **A2A v1.0 & `apiBaseUrl` Compatibility (`backend/app/main.py`, `backend/app/clients/atlassian.py`, `backend/app/security/fit_auth.py`):** Aligned `SendMessage` (`{"task": ...}` wrapper, `ROLE_AGENT`), `SendStreamingMessage` (`StreamResponse`), and `CancelTask` / `tasks/cancel` with `@a2a-js/sdk` v1.0 (`explore-forge-remote-agent`), fixed double `/ex/jira/{cloudId}` prefixing when `fit.app.apiBaseUrl` / `apiBaseURL` already carries `/ex/jira/{cloudId}`, and derived live tenant browse URLs from Jira's `issue.self` field (`test_day3_a2a_v1_live_provider_rules_only_and_cancel` passing).
- **Verdict Rules v1 (`backend/app/engine/rules.py`):** First-match-wins deterministic ordering (`NO-GO` -> `INSUFFICIENT EVIDENCE` -> `RISKY` -> `GO`) with configurable thresholds (`high_bug_risky_threshold=2`, `incident_window_hours=72`, `eval_stale_days=14`, `runbook_stale_days=90`). Context-only incidents (`> 72h`, e.g., `INC-77` resolved 6 days ago) are cited without altering verdict class.
- **Confluence Eval Parser (`backend/app/clients/confluence_parser.py`):** Pure-stdlib XHTML table parser supporting Confluence `<time datetime="..."/>` date macros, ratio-to-percentage row normalization, and `extract_jira_keys_from_confluence_storage`.
- **Teamwork Graph Hydration & Two-Hop `INC-77` Path (`backend/app/clients/atlassian.py`, `backend/app/models/evidence.py`, `scripts/seed_atlassian_site.py`):** `LiveAtlassianProvider` hydrates curated `jiraWorkItemLinkedExternalDeployments` nodes/edges into `DeploymentEvidence` (`from_teamwork_graph=True`) and traverses `Epic -> Confluence Page -> Incident` to discover `INC-77` via two hops; `AIEvalEvidence` defaults `from_teamwork_graph=False` so items are tagged `[found via Teamwork Graph]` only when returned by Graph/2-hop discovery (`test_day4_teamwork_graph_curated_query_two_hop_inc77_and_confluence_time_macro` passing).

## Days 5–6 — Narration Guards, Citation Validator, Multi-Site History & Minimization
- **Citation Validator & Gemini Guards (`backend/app/engine/citation_validator.py`, `backend/app/engine/verdict_engine.py`):** Drops any reason whose `evidence_id` or URL is absent from retrieved evidence (`0` uncited claims) and falls back to the deterministic template whenever Gemini times out, fails schema validation, or emits ungrounded percentages/unauthorized URLs.
- **Change Notes, SSE Flushing & Multi-Site History (`backend/app/engine/rules.py`, `backend/app/storage/task_store.py`, `backend/app/main.py`):** Tracks `active_finding_keys` scoped by `(cloudId, release_key)` so `NO-GO -> GO`, `RISKY -> GO`, and `INSUFFICIENT EVIDENCE -> GO` flips emit isolated Change Notes without cross-tenant leakage; SSE `StreamingResponse` sets `Cache-Control: no-cache` and `X-Accel-Buffering: no`.
- **Data Minimization, WAL Persistence & Hosting Guards (`backend/app/storage/task_store.py`, `backend/app/main.py`, `backend/Dockerfile`, `backend/render.yaml`):** Enabled SQLite WAL mode + `5000ms` busy timeout + `ping()`, DB-verified `/health` and `/healthz` (`503` fail-closed), periodic 6-hour retention purge loop, graceful shutdown recovery of in-flight `TASK_STATE_WORKING` tasks, reverse-proxy uvicorn flags (`--proxy-headers`, `--timeout-keep-alive 75`), and explicit Day 6 guardrails in `render.yaml` / `.env.example` (`test_day6_hosting_healthz_wal_and_graceful_shutdown_recovery` passing). Live Render/Railway/AWS deployment awaits your secret env vars (`FORGE_APP_ID`, `GEMINI_API_KEY`).

## Days 7–10 — Eval Suite, 1080p Card Polish & Submission Docs
- **Eval Runner (`backend/evals/behaviors_118.json`, `scripts/run_evals.py`):** Tracks automated P0/P1 checks against the 118-behavior spreadsheet and emits `docs/eval_status_report.md`.
- **Devpost Draft (`docs/DEVPOST_SUBMISSION.md`):** Prepared Section 6 submission copy, bonus tag write-ups, and data-handling statement. `rovo:mcp` remains deferred per Section 5 Cut Order.
