# Judge Evaluation Guide — Release Gate

> **Codegeist 2026 Submission Guide** · Target Live Window: **Through Feb 15, 2027**

---

## 1. Clean Test Site - Clean-Site Install & Live Backend Links

- **Registered Forge App:** `easy flow` (`ari:cloud:ecosystem::app/3adf8328-9869-43f4-991e-c41b0516ae69`)
- **Forge Clean-Site Install Link:** https://developer.atlassian.com/console/install/3adf8328-9869-43f4-991e-c41b0516ae69?signature=AYABePVhh0S%2Bif59cu1sjtqVBNYAAAADAAdhd3Mta21zAEthcm46YXdzOmttczp1cy13ZXN0LTI6NzA5NTg3ODM1MjQzOmtleS83MDVlZDY3MC1mNTdjLTQxYjUtOWY5Yi1lM2YyZGNjMTQ2ZTcAuAECAQB4CxqLTo9l4lqXuFjNim1xJM%2Bp%2F3TVP9xHS2BrU5DRRucBJzke4ebCMwiaqY2dnT3boAAAAH4wfAYJKoZIhvcNAQcGoG8wbQIBADBoBgkqhkiG9w0BBwEwHgYJYIZIAWUDBAEuMBEEDJFzOQpJ9qS116Ks2QIBEIA738xx7KirbMtVflt0ujrTJVOFUINEL%2BXolatc8GupxH4S%2FNO15w%2BJrta8U3BkHat1JrGVNWEaNveMCu8AB2F3cy1rbXMAS2Fybjphd3M6a21zOmV1LXdlc3QtMTo3MDk1ODc4MzUyNDM6a2V5LzQ2MzBjZTZiLTAwYzMtNGRlMi04NzdiLTYyN2UyMDYwZTVjYwC4AQICAHi9bVMAkme4qVQX1fQHo6ePw3H40A7cGfz7yrmSfBWMXgEWwuqi6vQRtCuQqAqqtOZzAAAAfjB8BgkqhkiG9w0BBwagbzBtAgEAMGgGCSqGSIb3DQEHATAeBglghkgBZQMEAS4wEQQMjOZ4rxJfPfV7U0owAgEQgDsrzl8WHLn3cGHAMtW0wPQqnIypOAbjtwDL1glWvQH4VrUXTQ%2BjI%2FaxCZtLM462%2BdEbMgwsdlG1pv4TNAAHYXdzLWttcwBLYXJuOmF3czprbXM6dXMtZWFzdC0xOjcwOTU4NzgzNTI0MzprZXkvNmMxMjBiYTAtNGNkNS00OTg1LWI4MmUtNDBhMDQ5NTJjYzU3ALgBAgIAeDYASx0XCjkny4iLV6vz%2BKtEGSGT6kdt0QRpkn6D%2FlVEASqMCXEG7Pg%2FDfThEb0IM04AAAB%2BMHwGCSqGSIb3DQEHBqBvMG0CAQAwaAYJKoZIhvcNAQcBMB4GCWCGSAFlAwQBLjARBAwxl9xp23yMX5XzQ4cCARCAO4dQ3qREKF7TVTTZmmNVoBjON35Ds1J5KrLECNVJolV30TPt4pZI0Y7IEbCgV7QWvYfm%2BU%2FblFOsEslCAgAAAAAMAAAQAAAAAAAAAAAAAAAAAIzl0UaXjncHeUI8KXtB8BP%2F%2F%2F%2F%2FAAAAAQAAAAAAAAAAAAAAAQAAADLSCHbqbHIp7zuJ%2Bi9P3OHUJLuKB15F%2BeHcVqbEx95JswMtSTfjJxNUM6FyOSMIFrQ3npQjflWWA41FbhEL%2FtYUWrI%3D&product=jira
- **Hosted Remote Backend Health Check:** https://atlassian-218l.onrender.com/healthz
- **Core Modules:** `rovo:agentConnector` (`release-gate-agent`), user-scoped Teamwork Graph / Confluence eval reads, `jira:projectPage` (`release-gate-demo-page`), and optional `graph:connector`.

> **Rovo Enablement Note:** `rovo:agentConnector` requires Rovo / Jira Agent Assignment enabled on your Jira Cloud site. Release Gate automatically checks assignable agents in your project (`checkRovoStatus`). If `@ReleaseGate` does not appear, an explicit warning appears on the **Release Gate** project page and **Run Direct Release Gate Check** runs the exact same FIT-authenticated remote pipeline (`/api/v1/evaluate`) and posts the verdict comment directly.

---

## 2. Three-Minute First Run ("Time to Magic")

1. **Install:** Open the Forge install link above on a clean Jira Cloud site and authorize permissions.
2. **Open Project Sidebar:** Open any Jira project (for example `KAN`, `SCRUM`, or `REL`) -> left sidebar **Release Gate**.
3. **Load Demo Data (Idempotent):** Click **"Load Demo Release Scenario"**. It safely creates (or reuses on repeat clicks) the 4 demo release epics—starting with the pinned starter issue **`[PINNED] Try me: assign this to Release Gate — Release 2.5 (Blocked NO-GO)`**—plus linked High/Blocker bugs and `INC-77` in your current project (`<PROJ>-*`):
   - **Release 2.5 — Pinned Starter (`NO-GO` immediately):** Pre-linked open Highest/Blocker bug plus a first-run hint comment. Works immediately with zero external Confluence setup.
   - **Release 2.6 — Missing Eval (`INSUFFICIENT EVIDENCE` immediately):** Pre-linked child work item without an eval page — refuses to guess.
   - **Release 2.4 — Risky + Graph Catch (`RISKY` with Confluence eval + `INC-77`):** 2 open High bugs + 16-day-old Confluence eval table + two-hop historical `INC-77` reference.
   - **Release 2.3 — Clean (`GO` with Confluence eval):** Done child issue + fresh passing Confluence eval table.
4. *(Optional full Confluence + two-hop `INC-77` setup on a site with Confluence active):*
   ```powershell
   $env:ATLASSIAN_EMAIL = "<your-email>"
   $env:ATLASSIAN_API_TOKEN = "<your-api-token>"
   python scripts/seed_atlassian_site.py --site https://<your-site>.atlassian.net --project <PROJ> --space <SPACE>
   ```
5. **Run Release Gate & Check Card Layout:** Open the **Pinned Starter Issue** (`Release 2.5`) or another demo release, assign it to **`@ReleaseGate`** (or click **Run Direct Release Gate Check** in the Rovo-off fallback panel), and confirm within 60 seconds:
   - Notice `@ReleaseGate` posts the full Markdown Evidence Brief in the Rovo A2A reply (`status.message`), while the mirrored Jira ADF issue comment posts under your user permissions (`x-forge-oauth-user`).
   - Badge panel + top **3** cited reasons fit on one 1080p screen above the fold.
   - Strict 1-line `Copy for Slack:` summary renders cleanly at the bottom.
   - Explicit 3-line trust note (`What it read`, `What it never touched`, `What leaves Atlassian`).

---

## 3. Shareable Moments to Verify

| Moment | Scenario | Expected Verdict | What to Look For |
| :--- | :--- | :--- | :--- |
| **1. Blocked Hold** | Assign Release 2.5 (`NO-GO`) | `NO-GO (confidence: high)` | Flags the open Highest/Blocker bug with clickable Jira URL and **"What would change this verdict"**. |
| **2. Refuses to Guess** | Assign Release 2.6 | `INSUFFICIENT EVIDENCE (confidence: low)` | Explicitly refuses to guess `GO` or `RISKY` when evaluation data is absent. |
| **3. Two-Hop & Graph Catch** | Assign Release 2.4 (with Confluence eval seeded) | `RISKY (confidence: medium)` | Surfaces `INC-77` tagged **`[found via linked Confluence page]`** (Confluence -> Incident REST lookup) plus any linked CI/CD deployment returned by Teamwork Graph (`[Teamwork Graph]`). |
| **4. The Flip** | Resolve the blocker on Release 2.5 + re-assign | `NO-GO -> GO` | Comment opens with an explicit **Change Note** (`NO-GO -> GO because <KEY> resolved`) without mutating Jira workflow states. |

---

## 4. Security & Privacy Verification

- **Cryptographic FIT Verification:** Unsigned requests to `POST /a2a/json-rpc` return `401 Unauthorized`; tampered, wrong-audience, wrong-issuer, or disallowed-algorithm tokens return `403 Forbidden`.
- **User-Scoped Permissions (Zero Admin Bypass):** All Jira, Confluence, and Teamwork Graph reads execute via `x-forge-oauth-user` (`appUserToken`). Restricted issues/pages (`403`) invisible to the invoking user are omitted before LLM narration, and the trust note explicitly discloses incomplete access.
- **Prompt Injection & Data Minimization:** HTML-comment-hidden directives (`<!-- ... -->`), hidden Unicode, fake JSON verdicts, `javascript:` URLs, and private-IP SSRF links are neutralized. Full verdict payloads purge automatically after 7 days while preserving task state and `evidence_id`s.
