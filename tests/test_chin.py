from usine import review
from usine.builtins import refine3d


def test_the_judge_looks_at_the_chin_row_and_blocks_a_dark_chin():
    assert "row chin" in review.LIMB_COUNT and "dark chin" in review.LIMB_COUNT


def test_a_dark_chin_complaint_asks_for_the_chin_repair_and_only_then():
    facts = {"base_colour_texture": True, "uv": True, "normals": True}
    assert "chin" in refine3d.ops_for(facts, [{}], "Dark patch under the chin: skin filled with the hair colour")
    assert "chin" in refine3d.ops_for(facts, [{}], "zone sombre sous le menton")
    assert "chin" not in refine3d.ops_for(facts, [{}, {}], "mains fusionnees")
    assert "chin" in refine3d.ALL_OPS