# Judge Evaluation Guide — Release Gate

> **Codegeist 2026 Submission Guide** · Target Live Window: **Through Feb 15, 2027**

---

## 1. Clean-Site Install & Live Backend Links

- **Forge Clean-Site Install Link:** `<PENDING_FORGE_INSTALL_URL>` *(generated after `forge deploy` -> Developer Console -> Distribution)*
- **Hosted Remote Backend Health Check:** `<PENDING_HTTPS_URL>/health`
- **Core Modules:** `rovo:agentConnector` (`release-gate-agent`), user-scoped Teamwork Graph / Confluence eval reads, `jira:projectPage` (`release-gate-demo-page`), and optional `graph:connector`.

> **Rovo Enablement Note:** `rovo:agentConnector` requires Rovo / Jira Agent Assignment enabled on your Jira Cloud site. If Rovo assignment is not active on your test site, you will see a clear fallback notice and can invoke the exact same FIT-authenticated backend via `/api/v1/evaluate` or the `Release Gate` Jira project page.

---

## 2. Three-Minute First Run ("Time to Magic")

1. Install **Release Gate** from the link above on a clean Jira Cloud site.
2. Open the **Release Gate** project sidebar page (`jira:projectPage`) and click **"Load Demo Release Scenario"**.
3. This creates realistic demo releases including:
   - **`REL-204` (`Release 2.4`) — `RISKY`**: 2 open High bugs + Confluence eval page + **recent incident `INC-77` discovered via Teamwork Graph** (`[found via Teamwork Graph]`, not mentioned in the epic description).
   - **`REL-101` — `NO-GO`**: Open P0 incident `PAY-412` + failing AI eval (`72%`), showing **"What would change this verdict"**.
   - **`REL-103` — `INSUFFICIENT EVIDENCE`**: Missing AI eval & deployment data — refuses to guess.
   - **`REL-102` — `GO`**: All blockers resolved, fresh runbook, green staging deploy, `96%` passing eval.
4. Assign a release epic or ticket to **`@ReleaseGate`** and watch the Evidence Brief comment appear within 60 seconds.

---

## 3. Three Shareable Moments to Verify

| Moment | Scenario | Expected Verdict | What to Look For |
| :--- | :--- | :--- | :--- |
| **1. The Catch** | Assign `REL-204` (`Release 2.4`) | `RISKY (confidence: medium)` | Surfaces `INC-77` tagged `[found via Teamwork Graph]` even though the epic description never mentioned it. |
| **2. The Receipt** | Inspect any verdict card | `<= 5` reasons + links | Every reason links to its Jira/Confluence/Graph source, ends with the 3-line trust note (`Checked X issues, Y pages, Z graph relationships...`), and includes a one-line `Copy for Slack:` summary. |
| **3. The Flip** | Assign `REL-101` (`NO-GO`), resolve `PAY-412` + update eval, then re-assign | `NO-GO -> GO` | Comment includes an explicit **Change Note** (`NO-GO -> GO because PAY-412, eval-rel-101-nightly resolved`) without mutating Jira workflows. |
| **4. Refuses to Guess** | Assign `REL-103` | `INSUFFICIENT EVIDENCE (confidence: low)` | Refuses to guess `GO` or `RISKY` when evaluation data is absent. |

---

## 4. Security & Privacy Verification

- **Cryptographic FIT Verification:** Unsigned requests to `POST /a2a/json-rpc` return `401 Unauthorized`; tampered or wrong-audience tokens return `403 Forbidden`.
- **User-Scoped Permissions (Zero Admin Bypass):** All Jira, Confluence, and Teamwork Graph reads execute via `x-forge-oauth-user`. Restricted items invisible to the invoking user are omitted before LLM narration, and the trust note explicitly discloses that evidence may be incomplete.
- **Prompt Injection Defense:** Hidden Unicode, fake JSON verdicts, `javascript:` URLs, and private-IP SSRF links inside tickets/comments are neutralized and never override deterministic policy verdicts.
