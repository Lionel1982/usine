"""Directive 8 brick: MCP tool risk policy and explicit-consent check."""

from __future__ import annotations

from types import SimpleNamespace

from usine import consent


def test_read_only_tools_are_low_risk_and_unknown_tools_default_to_low():
    for name in ("mcp.blender.look", "mcp.blender.get_scene_info", "mcp.blender.get_addon_status", "mcp.comfyui.get_system_stats"):
        v = consent.assess(name)
        assert v["level"] == "low" and v["requires_consent"] is False


def test_dangerous_or_mutating_tools_require_explicit_consent():
    for name in ("mcp.blender.execute_blender_code", "mcp.comfyui.install_custom_node", "mcp.comfyui.restart_comfyui", "mcp.comfyui.download_model", "mcp.comfyui.clear_vram", "mcp.comfyui.train_start", "mcp.comfyui.call_tool"):
        v = consent.assess(name)
        assert v["requires_consent"] is True and v["level"] in ("high", "medium") and v["reasons"]


def test_a_task_cannot_run_a_high_risk_tool_without_an_explicit_allow_decision():
    task = SimpleNamespace(params={})
    verdict = consent.may_run(task, "mcp.blender", "mcp.blender.execute_blender_code")
    assert verdict["requires_consent"] is True and verdict["allowed"] is False
    approved = SimpleNamespace(params={"decisions": [{"label": "Allow mcp.blender", "choice": 0}]})
    ok = consent.may_run(approved, "mcp.blender", "mcp.blender.execute_blender_code")
    assert ok["allowed"] is True and ok["approved"] is True
    # a decision for another component must not unlock this one
    other = SimpleNamespace(params={"decisions": [{"label": "Allow mcp.comfyui"}]})
    assert consent.may_run(other, "mcp.blender", "mcp.blender.execute_blender_code")["allowed"] is False
    # a low-risk read-only tool stays allowed without any decision
    assert consent.may_run(task, "mcp.blender", "mcp.blender.look")["allowed"] is True
