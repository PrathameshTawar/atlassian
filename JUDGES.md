# Judge Evaluation Guide — Release Gate

> **Codegeist 2026 Submission Guide** · Target Live Window: **Through Feb 15, 2027**

---

## 1. Clean-Site Install & Live Backend Links

- **Forge Clean-Site Install Link:** `<PENDING_FORGE_INSTALL_URL>` *(generated after `forge deploy` -> Developer Console -> Distribution)*
- **Hosted Remote Backend Health Check:** `<PENDING_HTTPS_URL>/health`
- **Core Modules:** `rovo:agentConnector` (`release-gate-agent`), user-scoped Teamwork Graph / Confluence eval reads, `jira:projectPage` (`release-gate-demo-page`), and optional `graph:connector`.

> **Rovo Enablement Note:** `rovo:agentConnector` requires Rovo / Jira Agent Assignment enabled on your Jira Cloud site. If `@ReleaseGate` does not appear in your Assignee picker on a test site, open the **Release Gate** project sidebar page and click **Run Direct Release Gate Check**—it calls the exact same FIT-authenticated remote backend (`/api/v1/evaluate`).

---

## 2. Three-Minute First Run ("Time to Magic")

1. Install **Release Gate** from the link above on a clean Jira Cloud site.
2. Open any Jira project's **Release Gate** sidebar page (`jira:projectPage`) and click **"Load Demo Release Scenario"** (idempotent—safe to click repeatedly).
3. This creates/verifies the 4 core demo releases:
   - **`Release 2.4` (`REL-204`) — `RISKY`**: 2 open High bugs + 16-day-old Confluence eval page + **historical incident `INC-77` (resolved 6 days ago) surfaced via Teamwork Graph** (`[found via Teamwork Graph]`).
   - **`Release 2.5` (`REL-101` / `REL-205`) — `NO-GO`**: Open Blocker/P0 + failing eval (`72%`), showing **"What would change this verdict"**.
   - **`Release 2.6` (`REL-103`) — `INSUFFICIENT EVIDENCE`**: Missing eval report — refuses to guess.
   - **`Release 2.3` (`REL-203` / `REL-102`) — `GO`**: All 8 linked items `Done`, fresh passing Confluence eval table.
4. Assign **`Release 2.4`** to **`@ReleaseGate`** (or run directly from the project page) and inspect the posted Evidence Brief card within 60 seconds.

---

## 3. Three Shareable Moments to Verify

| Moment | Scenario | Expected Verdict | What to Look For |
| :--- | :--- | :--- | :--- |
| **1. The Catch** | Assign `Release 2.4` (`REL-204`) | `RISKY (confidence: medium)` | Surfaces `INC-77` tagged `[found via Teamwork Graph]` even though the epic description never mentioned it. |
| **2. The Receipt** | Inspect any verdict card | `<= 5` reasons + links | Every reason links to its Jira/Confluence/Graph source, ends with the 3-line trust note (`Checked X issues, Y pages, Z graph relationships...`), and includes a one-line `Copy for Slack:` summary. |
| **3. The Flip** | Assign `REL-101` (`NO-GO`), resolve `PAY-412` + update eval, then re-assign | `NO-GO -> GO` | Comment includes an explicit **Change Note** (`NO-GO -> GO because PAY-412, eval-rel-101-nightly resolved`) without mutating Jira workflows. |
| **4. Refuses to Guess** | Assign `REL-103` | `INSUFFICIENT EVIDENCE (confidence: low)` | Refuses to guess `GO` or `RISKY` when evaluation data is missing. |

---

## 4. Security & Privacy Verification

- **Cryptographic FIT Verification:** Unsigned requests to `POST /a2a/json-rpc` return `401 Unauthorized`; tampered or wrong-audience tokens return `403 Forbidden`.
- **User-Scoped Permissions (Zero Admin Bypass):** All Jira, Confluence, and Teamwork Graph reads execute via `x-forge-oauth-user`. Restricted items invisible to the invoking user are omitted before LLM narration, and the trust note explicitly discloses that evidence may be incomplete.
- **Prompt Injection & Data Minimization:** Hidden Unicode, fake JSON verdicts, `javascript:` URLs, and private-IP SSRF links are neutralized. Full verdict payloads purge automatically after 7 days while preserving task state and evidence IDs.
