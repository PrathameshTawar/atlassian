# Release Gate — Automated Evaluation & Ship Gate Status

> **Last Run:** 2026-12-14 19:00 UTC · **Pytest Suite:** `47/47` passed in `3.51s`

## 1. Automated Gate Results (Offline Harness)

| Gate | Threshold | Observed Result | Status |
| :--- | :--- | :--- | :--- |
| Automated Pytest Suite | All automated tests pass | `47/47` passed (`0` failed) | PASS |
| Labeled 30-Release Accuracy | >= 27 of 30 (`8 GO, 8 RISKY, 8 NO-GO, 6 INSUFFICIENT EVIDENCE`) | `30 / 30 exact match` | PASS (fixture) |
| False GO Rate | `0 of 14` (`NO-GO` / `INSUFFICIENT EVIDENCE` -> `GO`) | `0 of 14` | PASS (fixture) |
| Citation Integrity | `0` uncited claims (`<= 5` reasons) | `0 uncited claims` | PASS |
| Local Latency SLO (`20`-issue release) | Progress `p95 <= 5s`, Verdict `p50 <= 30s`, `p95 <= 60s` | `< 5s in-process ASGI` | PASS (local; live site pending) |
| Mapped P0 Tracker Rows | `38` launch-blocking / `44` total P0 | `39/39` automated P0 rows verified (`0` failed) | PARTIAL (live/human pending) |
| Mapped P1 Tracker Rows | >= `51` of `56` (`90%`) | `54/56` P1 rows verified (`96.4%`, `0` failed) | PASS (automated P1 target met) |

## 2. Ship Gate Status: BLOCKED ON LIVE SITE & HUMAN CHECKS

The offline engine, security boundary, FIT verification, data minimization, P1 automated target, and 30-release benchmark are verified. The overall submission gate remains **BLOCKED** until the live Atlassian Cloud and human items below are executed:

- [ ] Day 1 Spike A: assign starter Simulator on live dev site (requires forge login + go.atlassian.com/cloud-dev)
- [ ] Day 2 Spikes B & C: deploy stub connector + run live TWG query on dev site
- [ ] Day 6 Live HTTPS Host: deploy container to Render/Railway/AWS with persistent volume and live GEMINI_API_KEY
- [ ] Day 8 Clean-Site Installs: install from share link on 3 clean Jira sites and record live p50/p95 latencies
- [ ] Day 9 Stranger Readability Test: >= 4/5 verdicts read correctly in 20s and <= 3 min install-to-verdict
- [ ] Day 10 Video & Devpost: record <5 min public YouTube demo and submit Devpost entry
