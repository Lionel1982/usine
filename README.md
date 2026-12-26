# Usine

[![Tests](https://github.com/Lionel1982/usine/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/Lionel1982/usine/actions/workflows/tests.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Status: early alpha](https://img.shields.io/badge/status-0.1.0.dev0-orange)](CHANGELOG.md)

**A local-first production platform for AI. One request in, a planned, inspected, versioned result out.**

Usine is not another chat wrapper or prompt collection. It is the **factory floor around AI models**: it turns a plain-language request into a Product Blueprint and an executable task graph, routes each step to a model, script, application or MCP tool, records every run and artifact, subjects the result to technical and expert review, and keeps what worked for the next mission.

> **Stage: early alpha (`0.1.0.dev0`).** The orchestration, evidence and learning machinery is real. Reliable end-to-end conformance on open-ended products is still the hard problem we are working on. We publish the gaps as well as the wins.

## Why Usine is different

| Most AI tooling | Usine |
|---|---|
| Starts and ends with a conversation | Starts from a **Product Blueprint**, explicit assets and measurable criteria |
| One model, one prompt | Chooses among **models, agents, Python components, applications, ComfyUI workflows and MCP tools** |
| "It produced a file" | Tracks **artifacts, versions, owners, runs and evidence** |
| Self-reported success | A separate review panel, domain experts, tests and visual checks can block delivery |
| Chat history as memory | Versioned **agent profiles, method hypotheses and attributed missions** |
| Hidden cloud assumptions | **Local-first**, Windows-friendly, with a CLI, REST/SSE API and web dashboard |

### The questions Usine is built to answer

1. **What are we building?** — Product Blueprint, assets and requirements.
2. **What is missing?** — Goal Ledger and Progress Ledger.
3. **Who can do this step?** — capability registry and provider routing.
4. **What actually happened?** — task graph, runs and events.
5. **Is the result good enough?** — criteria, tests and independent review.
6. **What should be reused?** — evidence-backed lessons and method validation.

## Architecture at a glance

```mermaid
flowchart LR
    A[Request] --> B[Product Blueprint]
    B --> C[Planner]
    C --> D[Task graph]
    D --> E[Orchestrator]
    E --> F[Models · agents · scripts · MCP tools]
    F --> G[Versioned artifacts]
    G --> H[Tests · visual checks · expert review]
    H -->|accepted| I[Delivery]
    H -->|redo| C
    H -->|evidence| J[Learning loop]
    J --> C
```

The central loop is deliberately boring: **plan → execute → inspect → learn**. The interesting part is everything required to make that loop trustworthy.

### What is in the box

- **Orchestration core** — requests, tickets, dynamic task graphs, dependencies, scheduler, retries, preemption and pause/resume.
- **Capability routing** — capability registry, provider selection, availability checks, skill documents and a capability resolver for gaps.
- **Production adapters** — local Ollama models, Python components, subprocess tools, ComfyUI workflows, Blender helpers, image / audio / video / 3D / software pipelines.
- **MCP integration** — stdio and streamable HTTP transports, discovered tools exposed as Usine components.
- **Evidence and review** — deterministic checks, visual inspectors, expert panel, judge verdicts and `review.verdict`.
- **Artifacts and delivery** — immutable content-addressed versions, manifest, delivery archive and Playwright-backed web exports.
- **Learning layer** — versioned agent profiles, attributed missions, failure lessons as hypotheses, improvement proposals and controlled method validation.
- **Operations** — CLI, web dashboard, REST/SSE API, metrics export, hardware and GPU lease awareness, resource preemption.

## Run it locally

Requirements: **Python 3.11+** on Windows, macOS or Linux. External models and GPU services are only needed by the components that use them.

```powershell
git clone https://github.com/Lionel1982/usine.git
cd usine

python -m venv .venv
.venv\Scripts\activate
python -m pip install -e ".[dev]"

usine init
usine doctor
usine serve --demo
```

Open **http://127.0.0.1:8765**.

`usine serve --demo` uses simulated components so you can explore the dashboard without a model. It is a tour of the interface, not a claim of real production. Use your local model and provider configuration for actual runs.

Run the test suite:

```powershell
pytest -q
ruff check src tests
```

## Public scoreboard — 26 December 2026 (evening)

We separate **execution** from **success**.

- `done` means the pipeline finished.
- **`production succeeded`** means: a real deliverable exists, it was verified, all required criteria are proven with evidence, and the review is accepted with no outstanding block.

Here is the honest public snapshot from the local reference workspace:

| Signal | Value | Read it as |
|---|---:|---|
| Test suite — GitHub Actions, Windows, Python 3.11 | **2,375 passed, 69 skipped** | 2,444 tests collected; the snapshot builds and tests cleanly |
| Production tickets recorded | **376** | Real missions, not marketing demos |
| Technically `done` tickets | 71 | Execution finished; not a conformance claim |
| Goal Ledgers / evaluable Progress Ledgers | 287 / 177 | An explicit requirement and progress trail exists |
| Required criteria satisfied | **52 / 734 (7.1 %)** | Where the hard quality gap is |
| Tickets with all required criteria satisfied | **0** | This is the North Star |
| `production succeeded` | **0** | The only number we will not round up |
| Recorded tasks / runs | 4,744 / 10,264 | This is a working production system, with real logs |
| End-to-end bench coverage | 53 requests across 10 families | Images, 2D/3D, audio, video, games, data, adversarial and 3D-sculpt cases |
| Component manifests in the public snapshot | 47 | Models, agents, reviewers, tools and adapters |

**The active problem is no longer "can it orchestrate?" It is "can it finish a real production and prove it is good?"**

That gap is the project. It is also why this is an interesting place to contribute.

See the [public production snapshot](docs/public-snapshot-2026-12-26.md) for definitions, provenance and caveats.

### New in this evening's snapshot

- **Audio analysis and comparison** — `audio.analyze` and `audio.compare` measure real files instead of guessing.
- **Stem separation** — `audio.stems` via local Demucs.
- **Local voice cloning** — optional `audio.voice` engine, explicit request only, with licensing conditions documented.
- **Character rigging** — Mixamo-named skeleton and skin weights reused from Creation Studio.
- **Model-free image checks** — checkerboard, sheet, blur, background, alpha and size diagnostics.
- **Step detail and timing analytics** — see what a step really does and where generation time goes.
- **Deliverable guard** — a file offered for delivery must have a producing task.

## What we are building next

- **A true reference production** — concept art → turnaround → multi-view 3D generation → GLB → inspection → accepted delivery.
- **Eyes for every medium** — inspectors for 3D geometry, animation, video continuity, gameplay, UX and audio, not just file existence.
- **A coherent acceptance chain** — `produced → inspected → validated → accepted`, bound to artifact hashes and evidence.
- **Learning that survives contact with reality** — methods become reusable only after independent missions or controlled witness tasks show an improvement.
- **Capability acquisition** — detect a missing tool, research it, check the licence and hardware, install it in isolation, test it on a real case, then register it.
- **Fair scheduling** — keep a long GPU job from starving a whole bench; bounded retries and visible reasons for every wait.

## Documentation

- [Getting started](docs/getting-started.md)
- [Architecture](docs/architecture.md)
- [Component contract](docs/component-contract.md)
- [Capability engine](docs/capability-engine.md)
- [Orchestration patterns](docs/orchestration-patterns.md)
- [MCP and connecting an application](docs/connect-an-application.md)
- [Security](docs/security.md)
- [Skills](docs/skills.md)
- [Memory](docs/memory.md)

## Contribute

Usine is early enough that a focused contribution can shape how the whole field approaches verifiable AI production.

High-leverage areas right now:

- domain inspectors and test harnesses (3D, video, games, UX, audio);
- local generation workflows and provider adapters;
- evidence, evaluation and acceptance semantics;
- hard, reproducible production cases for the bench;
- developer experience, documentation and community tooling.

Open an issue to discuss a provider, a failure mode or a design question. Pull requests are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md). If you are building agent systems and care more about **verified outputs** than demos, follow the repository and share what you would use Usine for.

## License

Apache License 2.0 — see [LICENSE](LICENSE).

---

**En bref** — Usine transforme une demande en plan exécutable, fait travailler modèles, scripts et outils MCP, conserve chaque artefact et chaque preuve, puis fait relire le résultat avant de le livrer. Le projet est jeune, local-first, et publie ses chiffres avec honnêteté : 2 123 tests au vert, 310 tickets réels, et encore 0 production entièrement vérifiée. C'est justement ce dernier verrou que nous ouvrons.