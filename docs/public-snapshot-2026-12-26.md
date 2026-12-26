# Public production snapshot — 26 December 2026

This page publishes the aggregate state of the reference Usine workspace. It is a measurement, not a success claim.

**Generated:** 2026-12-26 at 14:40 UTC from the local production database with `usine metrics`.
**Workspace:** the private reference workspace where the real productions run; raw artifacts and ticket contents stay private.

## Headline

| Measure | Value |
|---|---:|
| Tickets recorded | 310 |
| Technically `done` | 70 |
| Failed | 9 |
| Cancelled | 57 |
| Paused | 21 |
| Blueprint artifacts | 114 |
| Goal Ledgers | 216 |
| Evaluable Progress Ledgers | 113 |
| Required criteria satisfied | 52 / 602 (8.6 %) |
| Tickets with all required criteria satisfied | 0 |
| Tickets with upheld review blocks | 50 |
| **`production succeeded`** | **0** |

`done` records that the scheduled pipeline finished. A ticket counts as `production succeeded` only when a real deliverable exists, it is verified, every required criterion is proven with evidence, and the review is accepted without an outstanding block.

The outcome breakdown makes the distinction concrete:

| Outcome | Tickets |
|---|---:|
| Production failed (failed, empty deliverable, refused review, off brief) | 27 |
| Deliverable verified, brief not demonstrated | 16 |
| Deliverable produced, not verified | 35 |
| Execution finished, no deliverable | 1 |
| Production succeeded | 0 |

## Work and patterns observed

| Measure | Value |
|---|---:|
| Tasks recorded | 3,667 |
| Tasks succeeded / failed | 2,332 / 12 |
| Runs recorded | 9,959 |
| Prompt + output tokens recorded | 11,929,418 |
| Tickets following `plan_execute` | 38 (8 technically done) |
| Tickets following `supervisor` | 17 (6 technically done) |

These are observed associations and raw activity volumes, not a causal claim that one orchestration pattern produces better results.

## Bench

The real bench contains **53 end-to-end requests across 10 production families**: still images, 2D animation, 3D animation, audio/music, video, games, transmedia/data, adult content, adversarial cases and procedural 3D mechanisms.

At the 2026-12-26 15:40 local snapshot, its **technical** status was: 47 active, 5 `done`, 1 failed. A `done` bench request is not counted as an accepted production.

## What this snapshot proves — and what it does not

It proves that the platform handles a substantial volume of real work: hundreds of tickets, thousands of tasks and runs, explicit requirements and progress ledgers, and evidence-producing review stages.

It does **not** prove that the platform reliably produces good, conforming deliverables. On this snapshot, the strict conformance count is zero on every required-criteria ticket. Improving that number is the active engineering goal.

## Code and tests

The public code snapshot that accompanies this page passed the GitHub Actions Windows / Python 3.11 workflow:

**2,123 passed, 64 skipped, 0 failed** (run 51940266398, commit `a8a53da`).

The test suite covers orchestration, artifacts, review, adapters, CLI and web surfaces with local fixtures. Passing tests are not a substitute for an accepted production; both signals are published because each answers a different question.
