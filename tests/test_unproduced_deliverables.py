"""26/12 (B03D06 cabin): the plan packaged cabane.mp4 but nothing rendered a video. A file named by the package needs a producer."""
from usine.builtins.planner import _unproduced_deliverables


def _plan(files, render=False):
    tasks = [
        {"id": "a", "capability": "software.generate", "title": "Script Blender", "params": {"prompt": "export cabane.glb and cabane.blend"}},
        {"id": "b", "capability": "mcp.blender.execute_blender_code", "title": "Exporter",
         "params": {"code": "bpy.ops.export_scene.gltf(filepath='cabane.glb'); bpy.ops.wm.save_as_mainfile(filepath='cabane.blend')"}},
        {"id": "c", "capability": "software.generate", "title": "Créer le README", "params": {}},
        {"id": "p", "capability": "deliver.package", "title": "Packager", "params": {"files": files}},
    ]
    if render:
        tasks.insert(2, {"id": "r", "capability": "mcp.blender.execute_blender_code", "title": "Rendu",
                         "params": {"code": "scene.render.filepath = 'cabane.mp4'"}})
    return tasks


def test_a_video_nobody_renders_is_reported():
    out = _unproduced_deliverables(_plan(["cabane.blend", "cabane.glb", "cabane.mp4", "README.md"]))
    assert out == [("Packager", "cabane.mp4")]


def test_files_with_a_producer_pass_and_the_readme_is_the_factorys():
    assert _unproduced_deliverables(_plan(["cabane.blend", "cabane.glb", "README.md"])) == []
    assert _unproduced_deliverables(_plan(["cabane.blend", "cabane.glb", "cabane.mp4", "README.md"], render=True)) == []


def test_a_package_without_a_file_list_is_left_alone():
    assert _unproduced_deliverables([{"id": "p", "capability": "deliver.package", "title": "P", "params": {"include": ["result"]}}]) == []
