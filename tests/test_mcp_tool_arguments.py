"""Regression: MCP tools planned with arguments in task.params receive them; metadata is not forwarded."""

from __future__ import annotations

from types import SimpleNamespace

from usine import consent
from usine.adapters import mcp
from usine.contracts import CapabilitySpec


class SchemaStore:
    def __init__(self, allowed):
        self.allowed = allowed

    def meta_get(self, key, default=None):
        return self.allowed if key == "mcp.consent.allow" else default


def _manifest():
    spec = CapabilitySpec(name="mcp.blender.generate_image", inputs={"type": "object", "properties": {"prompt": {"type": "string"}, "name": {"type": "string"}}})
    return SimpleNamespace(id="mcp.blender", capabilities=[spec])


def test_task_params_are_merged_only_for_schema_keys():
    ctx = SimpleNamespace(task=SimpleNamespace(capability="mcp.blender.generate_image"), inputs={},
                          params={"prompt": "un observatoire sur un îlot", "blueprint_id": "bp_x", "decisions": [{"label": "Allow mcp.blender"}]})
    args = mcp.tool_arguments(_manifest(), ctx)
    assert args == {"prompt": "un observatoire sur un îlot"}


def test_explicit_inputs_are_not_overwritten_by_params():
    ctx = SimpleNamespace(task=SimpleNamespace(capability="mcp.blender.generate_image"), inputs={"prompt": "depuis inputs"},
                          params={"prompt": "depuis params", "blueprint_id": "bp_x"})
    assert mcp.tool_arguments(_manifest(), ctx) == {"prompt": "depuis inputs"}


def test_ticket_trust_list_authorizes_blender_without_any_decision():
    task = SimpleNamespace(params={})
    store = SchemaStore({"ticket": ["mcp.blender"]})
    verdict = consent.may_run(task, "mcp.blender", "mcp.blender.generate_image", store=store, ticket_id="ticket")
    assert verdict["requires_consent"] is True and verdict["approved"] is True and verdict["allowed"] is True
    other_ticket = consent.may_run(task, "mcp.blender", "mcp.blender.generate_image", store=store, ticket_id="tkt_other")
    assert other_ticket["allowed"] is False
    other_component = consent.may_run(task, "mcp.imagekit", "mcp.imagekit.generate_image", store=store, ticket_id="ticket")
    assert other_component["allowed"] is False


def test_plain_text_mcp_errors_are_recognized_as_failures():
    assert mcp.tool_error_text("Error: No 3D generator is enabled. In Blender's MCP sidebar ...")
    assert mcp.tool_error_text("Poly Pizza is switched off. Ask the user to tick it in the sidebar.")
    assert mcp.tool_error_text("Error: prompt is required")
    assert mcp.tool_error_text("Through camera 'Camera'. Framed 1 objects, 2 x 2 x 2 m across.") is None
    assert mcp.tool_error_text("Assets generated: 3 files") is None
