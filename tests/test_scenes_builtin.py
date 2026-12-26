from pathlib import Path


def test_component_manifest_is_loadable():
    d = Path(__import__("usine").__file__).parent / "components"
    assert (d / "builtin.scene-reader.toml").is_file()
    import importlib

    assert callable(importlib.import_module("usine.builtins.scenes").read)
