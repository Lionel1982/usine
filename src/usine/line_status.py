"""Public maturity of Usine production lines.

`STABLE` is a deliberately narrow label: a line is STABLE only when it has a public, replayed end-to-end
transcript, an integration test that checks its final result, a deterministic fingerprint and a measured
success rate over N published runs. Everything else is `EXPERIMENTAL`, whatever its feature coverage.

The maturity table is code (not only a document) so the dashboard, CLI and documentation can be checked
against the same source of truth. The public explanation lives in docs/production-lines.md.
"""

from __future__ import annotations

STABLE = "STABLE"
EXPERIMENTAL = "EXPERIMENTAL"

PRODUCTION_LINES: dict[str, dict[str, str]] = {
    "reference.markdownkit": {
        "status": STABLE,
        "domain": "software — deterministic reference line",
        "entrypoint": "examples/reference-run/scenario.py",
        "run": "python examples/reference-run/run_reference.py --out build/reference-run --check",
        "measurement": "examples/reference-run/measurement.json",
        "transcript": "examples/reference-run/reference-run.md",
        "note": "Deterministic local reference components only: proves orchestration, decision, real tests, review, packaging and audit; no LLM/GPU claim.",
    },
    "software.llm": {
        "status": EXPERIMENTAL,
        "domain": "software — model-driven code / tests / review",
        "note": "Depends on local or external models; no published success rate over a fixed N-run sample yet.",
    },
    "media.image": {
        "status": EXPERIMENTAL,
        "domain": "images (ComfyUI)",
        "note": "Hardware-dependent; no published success rate over a fixed N-run sample yet.",
    },
    "media.video": {
        "status": EXPERIMENTAL,
        "domain": "video (ComfyUI)",
        "note": "Hardware-dependent; no published success rate over a fixed N-run sample yet.",
    },
    "media.workflow": {
        "status": EXPERIMENTAL,
        "domain": "3D / named ComfyUI workflows",
        "note": "Depends on installed workflows and GPU; no published success rate over a fixed N-run sample yet.",
    },
    "cards": {
        "status": EXPERIMENTAL,
        "domain": "card-game expansions",
        "note": "Needs a connected card-game project and models; no published success rate over a fixed N-run sample yet.",
    },
    "data-app": {
        "status": EXPERIMENTAL,
        "domain": "CSV to dashboard application",
        "note": "Model-driven recipe; no published success rate over a fixed N-run sample yet.",
    },
    "application.evolution": {
        "status": EXPERIMENTAL,
        "domain": "application code factory tickets",
        "note": "Long-running code factory; no published success rate over a fixed N-run sample yet.",
    },
}


def status_of(line: str) -> str:
    """STABLE only for lines explicitly listed as STABLE; unknown lines are EXPERIMENTAL."""
    return PRODUCTION_LINES.get(line, {}).get("status", EXPERIMENTAL)


def stable_lines() -> list[str]:
    return sorted(name for name, row in PRODUCTION_LINES.items() if row["status"] == STABLE)
