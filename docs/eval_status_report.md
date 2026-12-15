# Release Gate — Automated Evaluation & Ship Gate Status

> **Last Run:** 2026-12-15 12:23 UTC · **Pytest Suite:** `48/48` passed in `3.32s`

## 1. Automated Gate Results (Offline Harness)

| Gate | Threshold | Observed Result | Status |
| :--- | :--- | :--- | :--- |
| Automated Pytest Suite | All automated tests pass | `48/48` passed (`0` failed) | PASS |
| Synthetic 30-Release Rule Consistency (Fixture) | >= 27 of 30 synthetic consistency (`8 GO, 8 RISKY, 8 NO-GO, 6 INSUFFICIENT EVIDENCE`) | `30 / 30 synthetic rule consistency` | PASS (synthetic fixture; live runs pending) |
| Synthetic False GO Rate (Fixture) | `0 of 14` synthetic (`NO-GO` / `INSUFFICIENT EVIDENCE` -> `GO`) | `0 of 14 synthetic false GO` | PASS (synthetic fixture; live runs pending) |
| Citation Integrity | `0` uncited claims (`<= 5` reasons) | `0 uncited claims` | PASS |
| Local Latency SLO (`20`-issue release) | Progress `p95 <= 5s`, Verdict `p50 <= 30s`, `p95 <= 60s` | `< 5s in-process ASGI` | PASS (local; live site pending) |
| Mapped P0 Tracker Rows | `38` launch-blocking / `44` total P0 | `39/39` automated P0 rows verified (`0` failed) | PARTIAL (live/human pending) |
| Mapped P1 Tracker Rows | >= `51` of `56` (`90%`) | `54/56` P1 rows verified (`96.4%`, `0` failed) | PASS (automated P1 target met) |

## 2. Ship Gate Status: BLOCKED ON LIVE SITE & HUMAN CHECKS

The offline engine, security boundary, FIT verification, data minimization, P1 automated target, and 30-release benchmark are verified. The overall submission gate remains **BLOCKED** until the live Atlassian Cloud and human items below are executed:

- [ ] Day 1–2 Spikes A, B & C: deploy remote + Forge app on live dev site, verify /graphql/twg & FIT JWKS & A2A reply vs. comment attribution
- [ ] Day 6 Live HTTPS Host: deploy always-on container (Render Starter + /data disk or Cloud Run min-instances=1) + live GEMINI_API_KEY + /healthz uptime monitor
- [ ] Day 8 Live Accuracy & Clean-Site Installs: run 4 seeded + ~10 real releases on live sites and install via Distribution link on 3 clean sites
- [ ] Day 9 Stranger Readability Test: >= 4/5 verdicts read correctly in 20s and <= 3 min install-to-verdict
- [ ] Day 10 Video & Devpost: fill baseline minutes/live links, record <5 min public YouTube demo, and submit Devpost entry
