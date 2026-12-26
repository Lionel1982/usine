# Public production snapshot — 26 December 2026 (evening)

This page publishes the aggregate state of the reference Usine workspace. It is a measurement, not a success claim.

**Generated:** 2026-12-26 at 21:42 UTC from the local production database with `usine metrics`.
**Workspace:** the private reference workspace where the real productions run; raw artifacts and ticket contents stay private.

## Headline

| Measure | Value |
|---|---:|
| Tickets recorded | 376 |
| Technically `done` | 71 |
| Failed | 13 |
| Cancelled | 57 |
| Blueprint artifacts | 178 |
| Goal Ledgers | 287 |
| Evaluable Progress Ledgers | 177 |
| Required criteria satisfied | 52 / 734 (7.1 %) |
| Tickets with all required criteria satisfied | 0 |
| Tickets with upheld review blocks | 52 |
| **`production succeeded`** | **0** |

`done` records that the scheduled pipeline finished. A ticket counts as `production succeeded` only when a real deliverable exists, it is verified, every required criterion is proven with evidence, and the review is accepted without an outstanding block.

The outcome breakdown makes the distinction concrete:

| Outcome | Tickets |
|---|---:|
| Production failed (failed, empty deliverable, refused review, off brief) | 32 |
| Deliverable verified, brief not demonstrated | 16 |
| Deliverable produced, not verified | 35 |
| Execution finished, no deliverable | 1 |
| Production succeeded | 0 |

## Work and patterns observed

| Measure | Value |
|---|---:|
| Tasks recorded | 4,744 |
| Tasks succeeded / failed | 2,614 / 12 |
| Runs recorded | 10,264 |
| Prompt + output tokens recorded | 13,949,607 |
| Tickets following `plan_execute` | 49 (9 technically done) |
| Tickets following `supervisor` | 17 (6 technically done) |

These are observed associations and raw activity volumes, not a causal claim that one orchestration pattern produces better results.

## Bench

The real bench contains **53 end-to-end requests across 10 production families**: still images, 2D animation, 3D animation, audio/music, video, games, transmedia/data, adult content, adversarial cases and procedural 3D mechanisms.

At the 2026-12-26 22:42 local snapshot, its **technical** status was: 47 active, 5 `done`, 1 failed. A `done` bench request is not counted as an accepted production.

## What this snapshot proves — and what it does not

It proves that the platform handles a substantial volume of real work: hundreds of tickets, thousands of tasks and runs, explicit requirements and progress ledgers, and evidence-producing review stages.

It does **not** prove that the platform reliably produces good, conforming deliverables. On this snapshot, the strict conformance count is zero on every required-criteria ticket. Improving that number is the active engineering goal.

## What changed in the code snapshot

This evening's snapshot adds:

- `audio.analyze` and `audio.compare` — measured audio analysis instead of model guesses;
- `audio.stems` — Demucs stem separation;
- optional local voice cloning through `audio.voice` (explicit request only);
- `character.rig` — Mixamo-named skeleton and skin weights reused from Creation Studio;
- `image.inspect` — model-free checks for checkerboards, contact sheets, blur, background, alpha and sizes;
- step-detail and generation-time analytics;
- a delivery guard: a file offered for delivery must have a producing task.

The public test suite now collects **2,444 tests**. The GitHub Actions badge on the README is the source of truth for the latest run; the preceding public snapshot was green with 2,123 passed and 64 skipped.

Passing tests are not a substitute for an accepted production. Both signals are published because each answers a different question.
