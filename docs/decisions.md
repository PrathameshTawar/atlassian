# Release Gate — Engineering & Spike Decisions Log

> Maintained daily per Section 7 of [BUILD_PLAN.md](BUILD_PLAN.md).

---

## Day 1 — Thu Dec 10, 2026 (Setup & Spike A)

### Environment & Toolchain Check
- **Node.js:** `v24.21.0` (`npm 12.2.0`) — meets Node 24 requirement.
- **Python Backend:** `Python 3.14.7`, FastAPI remote service + 25 offline pytest checks (`30/30` labeled benchmark, `0/14` false GO) and `scripts/smoke_check.ps1` passing locally.
- **Missing Day 1 CLIs (to install on host):** `@forge/cli`, `cloudflared`, `secretspec`, `yq`.
- **Forge MCP Server URL:** `https://mcp.atlassian.com/v1/forge/mcp`.
- **Atlassian Cloud Dev Site & Devpost:** Pending user registration (`codegeist2026.devpost.com` and `go.atlassian.com/cloud-dev`) and `forge login`.

### Spike Status

| Spike | Target | Status | Decision / Fallback |
| :--- | :--- | :--- | :--- |
| **A** | `atlassian-labs/explore-forge-remote-agent` Simulator assigned in Jira | `PENDING` | Fallback: `rovo:agent` + actions |
| **B** | Stub `graph:connector` (`write:object:jira`, `read:object:jira`, `delete:object:jira`) | `PENDING` | Fallback: skip connector write; graph reads alone qualify |
| **C** | Curated/persisted Teamwork Graph query from remote (`forge-twg-remote-example`) | `PENDING` | Fallback: two-hop path (`epic > Confluence page > incident`) |

### Backlog Queued for Upcoming Days (No Day-1 Scope Creep)
- **Day 3 (`Verdict Rules v1` alignment in `backend/app/engine/rules.py`):**
  1. Enforce `Sev1 incident opened in last 72h -> NO-GO` and `Sev2 incident opened in last 72h -> RISKY`.
  2. Require `>= 2 open High bugs` (rather than `>= 1`) for `RISKY` while keeping context items older than `72h` (e.g., `INC-77` resolved `6` days ago) cited without overriding the verdict class.
  3. Add unit tests for the exact 4 seed releases (`2.3 Clean` with 8 Done issues, `2.4 Risky` with 2 open High bugs + 16d eval + `INC-77`, `2.5 Blocked`, `2.6 No eval`).
- **Day 4 (`Confluence Eval Table Parser` in `backend/app/clients/atlassian.py`):**
  - Parse Jira remote links + Confluence page table (`metric, value, threshold, date`) deterministically in code.
- **Day 6 (`Data Minimization` in `backend/app/storage/task_store.py`):**
  - Purge stored full text after 7 days while retaining task state and evidence IDs, and add per-site rate limiting.
