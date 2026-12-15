# Release Gate — Data Handling & Security Statement

This document summarizes what data leaves Atlassian Cloud when running **Release Gate**, how requests are authenticated and authorized, and how task records are retained and purged.

---

## 1. Request Authentication & Per-Tenant Authorization

- **Forge Invocation Token (FIT) Verification (`backend/app/security/fit_auth.py`):**
  Every remote request to `/a2a/json-rpc`, `/api/v1/evaluate`, `/api/v1/tasks/{task_id}`, `/api/v1/maintenance/purge`, and `/api/v1/demo/seed` requires `Authorization: Bearer <FIT>` signed by Atlassian and verified via JWKS (`FORGE_JWKS_URL`) checking `iss == "forge/invocation-token"`, `aud == FORGE_APP_ARI`, `exp`/`nbf` (`5s` clock-skew leeway), and allowed asymmetric algorithms (`RS256`–`RS512`).
  - Unsigned or expired tokens fail closed with **`401 Unauthorized`**.
  - Tampered signatures, wrong audience/issuer, or HS256 downgrade attempts fail closed with **`403 Forbidden`**.
- **User-Scoped Permissions Only (`x-forge-oauth-user`):**
  All Forge endpoints and remotes configure `auth.appUserToken.enabled: true` (`read:app-user-token`) in `forge-app/manifest.yml`. Live Jira, Confluence, and Teamwork Graph calls execute exclusively with the invoking user's OAuth token (`x-forge-oauth-user`), never with `appSystemToken` or org-wide admin credentials. Restricted items (`403`/`404`) are excluded before rule evaluation and before LLM narration, and any omitted restricted count triggers an explicit disclosure warning on the card.
- **Explicit Out-of-Scope Data Types:**
  Per Stage 1 and Forge Teamwork Graph connector constraints, Release Gate never ingests or processes emails, calendar entries, meeting recordings, HRIS records, financial records, or health/special-category personal data.

---

## 2. What Leaves Atlassian & What Reaches Gemini (`LLM_MODE=gemini`)

1. **Before Leaving Atlassian:** All Jira summaries, descriptions, comments, Confluence runbook excerpts, and eval tables are processed in code first:
   - Hidden Unicode (`\u200b`–`\u200f`, bidi overrides `\u202a`–`\u202e`) and HTML-comment-hidden directives (`<!-- ... -->`) are stripped/neutralized (`backend/app/security/sanitizer.py`).
   - Prompt-injection directives, base64-encoded override strings, fake inline JSON verdicts, `javascript:` / `data:text/html` links, credentialed userinfo URLs, and private/metadata IPs (`169.254.169.254`, `127.0.0.1`, RFC1918, `.internal`) are blocked or redacted.
   - Numeric Confluence evaluation values are parsed deterministically in Python (`backend/app/clients/confluence_parser.py`), and deterministic rules (`backend/app/engine/rules.py`) compute the verdict **before** calling Gemini.
2. **Sent to Google Gemini:** Only a minimal JSON payload containing `release_key`, the pre-decided `verdict` + `confidence`, the validated `reasons` (`evidence_id`, truncated safe summary, label, `found_via_graph`), and rule-generated `what_would_change` steps. Full issue descriptions beyond truncation limits, OAuth tokens, and restricted/inaccessible items are **never** sent to Gemini.
3. **Zero Uncited Claims Guardrail:** Output claims from Gemini are stripped of unverified issue keys/URLs/metrics via regex + allowed sets (`citation_validator.py` + `verdict_engine.py`), falling back automatically to deterministic templates on timeout, malformed JSON, or ungrounded percentages.

---

## 3. Storage, Privacy & 7-Day Automatic Purge (`backend/app/storage/task_store.py`)

- **Stored in SQLite (WAL mode):**
  - `a2a_tasks`: `task_id`, `context_id`, `release_key`, `state`, `evidence_ids_json`, serialized task `result_json`, and timestamps.
  - `release_history`: scoped by `(site_key, release_key)` to power re-run Change Notes (`NO-GO -> GO because <KEY> resolved`) without cross-tenant leakage.
  - `evaluation_audit`: `audit_id`, `release_key`, `verdict`, `model_name`, `latency_ms`, and an irreversible **SHA-256 prefix hash (`invoking_user_hash`)** instead of raw user emails/IDs.
  - `daily_spend` & `follow_up_tasks`: enforce daily spend caps (`DAILY_SPEND_CAP_USD`) and idempotent follow-up creation when opt-in `AUTO_CREATE_FOLLOWUPS=true`.
- **Automatic Retention Purge:**
  Both on startup (`create_app`) and every **6 hours** via background task (`_periodic_retention_purge`), plus manually via `POST /api/v1/maintenance/purge`, full `result_json` text payloads older than `DATA_RETENTION_DAYS` (default **`7` days**) are cleared (`SET result_json = NULL`) while preserving lightweight `task_id`, status, and `evidence_ids_json`.
- **Secret Hygiene:** OAuth headers (`x-forge-oauth-user`, `Authorization`), `FORGE_APP_ID`, and `GEMINI_API_KEY` are never written to application logs or persisted in `manifest.yml`.
