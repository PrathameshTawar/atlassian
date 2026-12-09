# Judge Evaluation Guide — Release Gate

> **Codegeist Submission Checklist** · Target Live Window: **Through Feb 15, 2027**

---

## 1. Clean-Site Install & Live Backend Links

- **Forge Clean-Site Install Link:** `<PENDING_FORGE_INSTALL_URL>` *(generated after `forge deploy` -> Developer Console -> Distribution)*
- **Hosted Remote Backend Health Check:** `<PENDING_HTTPS_URL>/health`
- **Forge Manifest Modules:** `rovo:agentConnector` (`release-gate-agent`), `graph:connector` (`release-gate-signals-connector`), `jira:projectPage` (`release-gate-demo-page`)

> **Rovo Enablement Note:** `rovo:agentConnector` requires Rovo / Jira Agent Assignment enabled on the target Jira Cloud site. If your test site does not yet have Rovo agent assignment active, you can evaluate releases directly via the Forge project page or `/api/v1/evaluate` endpoint backed by the exact same FIT authentication and policy engine.

---

## 2. 60-Second First Run ("Time to Magic")

1. Install **Release Gate** on a Jira Cloud site using the install link above.
2. Open any Jira Software project and click **Release Gate** in the left project sidebar (`jira:projectPage`).
3. Click **"Load Demo Release Scenario"** once. This seeds 3 realistic releases into the project and syncs external deployment + AI evaluation records into Atlassian Teamwork Graph:
   - **`REL-101`** — Blocked (`NO-GO`): Open P0 incident + failing external AI eval (`72%`) ingested via `graph:connector` (not mentioned in the Jira issue description).
   - **`REL-102`** — Clean (`GO`): All linked work resolved, fresh runbook, green staging deploy, passing AI eval (`96%`).
   - **`REL-103`** — Missing Evidence (`RISKY`): Sparse release with zero linked tickets, runbooks, deployments, or AI evals.
4. Click the generated deep link to **`REL-101`** and assign the issue to **`@ReleaseGate`**.

---

## 3. Three Live Scenarios to Verify

| Scenario | Action | Expected Verdict | What to Look For |
| :--- | :--- | :--- | :--- |
| **1. Blocked ("Caught It")** | Assign `REL-101` to `@ReleaseGate` | `NO-GO` | ADF Evidence Card cites both Jira P0 incident (`PAY-412`) and the Teamwork Graph AI eval failure (`72%`), and creates owner-assigned follow-up tasks. |
| **2. Clean Release** | Assign `REL-102` to `@ReleaseGate` | `GO` | Green banner, 4 passing check rows with clickable citations, zero follow-up tasks created. |
| **3. Missing Evidence** | Assign `REL-103` to `@ReleaseGate` | `RISKY` | Distinguishes missing evidence from hard failures; zero fabricated ticket keys or metrics. |
| **Bonus: Flip to Green** | Resolve the blocker(s) on `REL-101`, re-assign `@ReleaseGate` | `GO` (re-evaluated) | Re-run updates the verdict without duplicating previously filed follow-up tasks. |

---

## 4. Security & Privacy Verification

- **Cryptographic FIT Enforcement:** Unsigned calls to `POST /a2a/json-rpc` fail with `401 Unauthorized`; tampered/wrong-audience tokens fail with `403 Forbidden`.
- **User-Scoped Permissions:** All reads use `appUserToken` (`x-forge-oauth-user`), never an admin/system token bypass. Restricted projects or Confluence pages invisible to the invoking user are excluded before LLM summarization.
- **Prompt Injection Defense:** Hidden Unicode, fake JSON verdicts, `javascript:` URLs, and private-IP SSRF links inside ticket bodies/comments are stripped and never override deterministic release gate verdicts.
