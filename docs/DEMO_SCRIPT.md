# Release Gate — 3-Minute Codegeist 2026 Demo Script

> **Target Runtime:** ~3:15 (strictly `< 5:00`) · **Resolution:** `1080p` (`1920x1080`)  
> **Video Rules Check:** Use real Jira Cloud + Forge footage, public YouTube upload, and **zero third-party trademarks or copyrighted background music**.

---

## Pre-Recording Setup (`60 seconds`)

1. Open your clean Jira Cloud test project (`https://<your-site>.atlassian.net/jira/your-work`).
2. Seed Jira + Confluence scenarios ahead of time so all four release epics + `INC-77` + Confluence eval tables are ready:
   - Click **Load Demo Release Scenario** inside the **Release Gate** Jira project page (`jira:projectPage`).
   - Optionally run `python scripts/seed_atlassian_site.py --site https://<your-site>.atlassian.net --project <PROJ> --space <SPACE>` so `Release 2.4` links to a 16-day-old Confluence eval table referencing `INC-77` (without `INC-77` linked directly on the Jira epic).
3. Keep two browser tabs ready:
   - Tab 1: Jira Project Sidebar -> **Release Gate** (and `Release 2.5` + `Release 2.4` epics)
   - Tab 2: Your code editor showing `forge-app/manifest.yml` (`rovo:agentConnector` + `graph:connector`) and `backend/app/security/fit_auth.py` (for the 35-second architecture segment)
4. Measure your one real manual baseline beforehand (e.g., timing yourself checking child bugs, Confluence eval page, and incident history across tabs) and plug that real number into `[MEASURED_MANUAL_MINUTES]` below.

---

## Shot-by-Shot Recording Plan

| Time | On Screen | Narration / Key Points | Judging / Bonus Coverage |
| :--- | :--- | :--- | :--- |
| **0:00–0:25** | Open the pinned Jira epic (`Release 2.5` or `Release 2.4`) showing multiple linked issues across Jira & Confluence. | *"Every release week, checking Jira blockers, Confluence eval pages, and past incidents by hand takes `[MEASURED_MANUAL_MINUTES]` minutes across tabs. Release Gate turns that check into a cited go or no-go in under 60 seconds."* | **Problem & Potential Impact** |
| **0:25–1:05** | Assign `[PINNED] Try me: assign this to Release Gate — Release 2.5 (Blocked NO-GO)` to **`@ReleaseGate`** (or click **Run Direct Release Gate Check** in Rovo-off fallback). Show the A2A reply (`@ReleaseGate` Markdown Evidence Brief) plus the posted 1080p ADF card comment. | *"I assign the release to Release Gate like a teammate. Notice it is assignable natively via Rovo `rovo:agentConnector`. Within seconds, it returns a full cited Evidence Brief: **NO-GO**, top 3 cited reasons with clickable Jira links, **What would change this verdict**, a 1-line `Copy for Slack:` line, and a 3-line trust footer."* | **Bonus: Best Agents (30–40s)** + **Design** |
| **1:05–1:40** | Resolve the child Highest/Blocker bug (`Close` -> `Done`), re-assign `Release 2.5` to `@ReleaseGate`, and zoom in on the banner's **Change Note** flipping `NO-GO -> GO`. | *"Watch what happens when I resolve the blocker and re-run: Release Gate compares against persisted per-site state and posts an explicit **Change Note** explaining why the verdict flipped—while remaining comment-only by default so humans decide."* | **Moment: The Flip** |
| **1:40–2:20** | Assign **`Release 2.4 (RISKY)`**. Open the **Why** section showing `INC-77` tagged **`[found via linked Confluence page]`** plus the **Staging Deployment (Graph)** row tagged **`[Teamwork Graph]`** (from `jiraWorkItemLinkedExternalDeployments`). Briefly show `Release 2.4`'s Jira issue links. | *"Next, Release 2.4 returns **RISKY**. Release Gate traverses the linked Confluence eval page via two-hop REST (`INC-77`, labeled honestly `[found via linked Confluence page]`) AND queries Teamwork Graph GraphQL (`jiraWorkItemLinkedExternalDeployments` + optional `graph:connector`) labeled `[Teamwork Graph]`, with `0` uncited claims."* | **Bonus: Best Teamwork Graph Integration (35–40s)** + **Moment: The Catch** |
| **2:20–2:45** | Assign **`Release 2.6 (No Eval)`** -> **`INSUFFICIENT EVIDENCE`**. Briefly switch to **Tab 2** (`manifest.yml`, `fit_auth.py`) and show [eval_status_report.md](eval_status_report.md). | *"When evaluation data is missing on Release 2.6, Release Gate refuses to guess—returning `INSUFFICIENT EVIDENCE`. Under the hood: deterministic rules decide the verdict; Gemini only narrates sanitized evidence; every call validates Atlassian FIT tokens via JWKS and reads exclusively with `x-forge-oauth-user` (zero admin bypass)."* | **Technical Implementation & Innovation** |
| **2:45–3:15** | Show live-site results across the 4 seeded + ~10 real releases alongside [eval_status_report.md](eval_status_report.md) (`48/48` pytest, synthetic self-consistency `30/30` with `0/14` false GO, `54/56` P1) and clean-site **Load Demo Release Scenario**. | *"Verified across `[RECORDED_LIVE_SITE_RUNS]` real releases plus our 48-check offline security & synthetic rule-consistency suite, and deployable in minutes from the clean-site install link. Compare `[MEASURED_MANUAL_MINUTES]` by hand against under 60 seconds."* | **Impact & Close** |
