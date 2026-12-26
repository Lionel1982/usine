"""Capability Engine: license checker, hardware compatibility and technical research (no network: a scripted fetcher)."""

import base64
import json

import pytest

from usine import hardware, licensing, techresearch
from usine.websearch import Refused

TENCENT = ("TENCENT HUNYUAN COMMUNITY LICENSE AGREEMENT\nTHIS LICENSE AGREEMENT DOES NOT APPLY IN THE EUROPEAN UNION, UNITED KINGDOM AND SOUTH KOREA "
           "AND IS EXPRESSLY LIMITED TO THE TERRITORY, AS DEFINED BELOW.\nYou may not use the model to harm anyone.")
BSD = ("Copyright (c) 2011, Someone\nRedistribution and use in source and binary forms, with or without modification, are permitted provided that "
       "the following conditions are met:\n* Neither the name of the copyright holder nor the names of its contributors may be used.")


def test_known_spdx_ids_are_verified_and_unknown_ones_are_not():
    mit = licensing.classify("MIT")
    assert mit.verified and mit.compatible and mit.category == "permissive"
    assert licensing.classify("Apache-2.0").compatible
    unknown = licensing.classify("NOASSERTION")
    assert not unknown.verified and not unknown.compatible
    assert not licensing.classify("").compatible
    assert not licensing.classify("CC-BY-NC-4.0").compatible and licensing.classify("CC-BY-NC-4.0").commercial_use == "no"


def test_license_text_decides_not_the_name():
    v = licensing.classify("other", TENCENT)
    assert not v.compatible and "territory" in v.restrictions
    assert any("EUROPEAN UNION" in e for e in v.evidence)
    # the same text is harmless for an owner outside the excluded territories
    assert "territory" not in licensing.classify("other", TENCENT, licensing.Policy(region="US")).restrictions
    # a license recognised from its wording is verified, the identifier said nothing
    bsd = licensing.classify("NOASSERTION", BSD)
    assert bsd.verified and bsd.compatible and bsd.id == "BSD-3-Clause" and bsd.source == "text"
    # unrecognised long text without red flag is still not accepted alone
    assert not licensing.classify("custom", "Some company terms. " * 40).compatible


def test_copyleft_is_conditional_not_forbidden():
    gpl = licensing.classify("GPL-3.0")
    assert gpl.verified and gpl.compatible and gpl.commercial_use == "conditional"
    assert not licensing.classify("GPL-3.0", policy=licensing.Policy(allow_copyleft_tools=False)).compatible


def test_pypi_metadata_license_sources():
    assert licensing.from_pypi({"license_expression": "MIT"}).compatible
    assert licensing.from_pypi({"classifiers": ["License :: OSI Approved :: BSD License"]}).compatible
    assert not licensing.from_pypi({"license": ""}).verified


def test_hardware_fit_against_the_card():
    hw = hardware.HardwareProfile("win", "3.11", 8, 32000, "RTX 5070 Ti", 16303, 2800, 500000, True, {"git": True})
    assert hardware.check({"gpu_vram_mb": 8000}, hw).ok
    big = hardware.check({"gpu_vram_mb": 58000}, hw)
    assert not big.ok and "58000" in big.reasons[0]
    assert any("waits for the card" in n for n in hardware.check({"gpu_vram_mb": 8000}, hw).notes)
    nogpu = hardware.HardwareProfile("win", "3.11", 8, 32000)
    assert not hardware.check({"gpu_vram_mb": 4000}, nogpu).ok and hardware.check({"gpu_vram_mb": 4000}, nogpu, reference=True).ok
    assert not hardware.check({"tools": ["blender"]}, hw).ok


# ---------------------------------------------------------------- research with a scripted network


def _b64(t):
    return base64.b64encode(t.encode()).decode()


ROUTES = {
    "https://api.github.com/search/repositories": {"items": [
        {"full_name": "acme/qrtool", "name": "qrtool", "html_url": "https://github.com/acme/qrtool", "description": "qr", "stargazers_count": 900,
         "pushed_at": "2026-12-01T00:00:00Z", "archived": False, "license": {"spdx_id": "MIT"}, "homepage": ""},
        {"full_name": "old/oldqr", "name": "oldqr", "html_url": "https://github.com/old/oldqr", "description": "old", "stargazers_count": 5000,
         "pushed_at": "2019-01-01T00:00:00Z", "archived": True, "license": {"spdx_id": "NOASSERTION"}, "homepage": ""}]},
    "https://api.github.com/repos/acme/qrtool/readme": {"content": _b64("pip install qrtool\nWorks on CPU.")},
    "https://api.github.com/repos/old/oldqr/readme": {"content": _b64("old")},
    "https://api.github.com/repos/old/oldqr/license": {"content": _b64("Custom terms. Not for commercial use."), "license": {"spdx_id": "NOASSERTION"}},
    "https://huggingface.co/api/models?search=": [
        {"id": "tencent/Hunyuan3D-X", "downloads": 100000, "likes": 900, "tags": ["license:other"], "pipeline_tag": "image-to-3d"},
        {"id": "microsoft/TRELLIS-x", "downloads": 80000, "likes": 700, "tags": ["license:mit"], "pipeline_tag": "image-to-3d"}],
    "https://huggingface.co/api/models/tencent/Hunyuan3D-X": {"siblings": [{"rfilename": "w.safetensors", "size": 20_000_000_000}]},
    "https://huggingface.co/tencent/Hunyuan3D-X/raw/main/LICENSE": TENCENT,
    "https://huggingface.co/api/models/microsoft/TRELLIS-x": {"siblings": [{"rfilename": "w.safetensors", "size": 4_000_000_000}]},
    "https://pypi.org/pypi/qrtool/json": {"info": {"name": "qrtool", "version": "1.2", "summary": "qr", "license_expression": "MIT", "requires_python": ">=3.9",
                                                    "project_urls": {"Homepage": "https://github.com/acme/qrtool"}}, "releases": {"1.2": [{"upload_time_iso_8601": "2026-12-01T00:00:00Z"}]}},
}


def fake_getter(calls):
    def get(url, headers):
        calls.append(url)
        for prefix, body in ROUTES.items():
            if url.startswith(prefix):
                text = body if isinstance(body, str) else json.dumps(body)
                return 200, "text/plain" if isinstance(body, str) else "application/json", text
        return 404, "error", "not found"
    return get


def test_research_compares_reads_licenses_and_explains(tmp_path):
    calls = []
    r = techresearch.Researcher(tmp_path, techresearch.Fetcher(tmp_path, getter=fake_getter(calls)))
    hw = hardware.HardwareProfile("win", "3.11", 8, 32000, "RTX", 16303, 3000, 500000, True, {})
    rep = techresearch.run("qr tool", home=tmp_path, capability="image.qrcode", names=["qrtool"], researcher=r, hw=hw, kinds=("github", "pypi"))
    ids = [c.id for c in rep.candidates]
    assert "pypi:qrtool" in ids and "github:acme/qrtool" not in ids  # one project, one candidate (PyPI describes it)
    old = next(c for c in rep.candidates if c.id == "github:old/oldqr")
    assert not old.viable and any("archived" in x for x in old.rejected)
    assert not any("license" in x for x in old.rejected) and any("license information" in x for x in old.warnings)  # information only
    assert rep.chosen == "pypi:qrtool" and "ranks first" in rep.rationale and "oldqr" in rep.rationale
    saved = json.loads(open(rep.path, encoding="utf-8").read())
    assert saved["chosen"] == "pypi:qrtool" and any(s["url"].startswith("https://pypi.org") for s in saved["sources"])
    assert (tmp_path / "research").glob("*.md")


def test_research_rejects_a_model_whose_license_excludes_the_territory_or_does_not_fit(tmp_path):
    r = techresearch.Researcher(tmp_path, techresearch.Fetcher(tmp_path, getter=fake_getter([])))
    hw = hardware.HardwareProfile("win", "3.11", 8, 32000, "RTX", 16303, 3000, 500000, True, {})
    rep = techresearch.run("image to 3d", home=tmp_path, capability="3d.generate", kinds=("huggingface",), researcher=r, hw=hw)
    hunyuan = next(c for c in rep.candidates if c.id == "hf:tencent/Hunyuan3D-X")
    assert not hunyuan.viable  # it does not fit the card; its license is information, not the reason
    assert not any("EUROPEAN UNION" in x for x in hunyuan.rejected)
    assert any("EUROPEAN UNION" in x for x in hunyuan.warnings)  # the finding is kept for the person
    assert any("VRAM" in x for x in hunyuan.rejected)  # 20 GB of weights does not fit 16 GB
    assert rep.chosen == "hf:microsoft/TRELLIS-x"


def test_fetcher_enforces_the_policy_and_uses_its_cache(tmp_path):
    calls = []
    f = techresearch.Fetcher(tmp_path, getter=fake_getter(calls))
    with pytest.raises(Refused):
        f.get("http://pypi.org/pypi/x/json")  # not https
    with pytest.raises(Refused):
        f.get("https://evil.example.com/x")  # not in the list
    f.get("https://pypi.org/pypi/qrtool/json")
    f.get("https://pypi.org/pypi/qrtool/json")
    assert calls.count("https://pypi.org/pypi/qrtool/json") == 1  # second read comes from the cache
    f.allow("docs.qrtool.dev")
    f.check_url("https://docs.qrtool.dev/x")


def test_research_queries_never_carry_the_project(tmp_path):
    r = techresearch.Researcher(tmp_path, techresearch.Fetcher(tmp_path, getter=fake_getter([])))
    with pytest.raises(Refused):
        r.search("sk-abcdefghijklmnopqrstuvwxyz1234567890 qr")
    with pytest.raises(Refused):
        r.search("D:\\data\\work qr")


def test_tool_offered_to_models_returns_a_sourced_table(tmp_path, monkeypatch):
    r = techresearch.Researcher(tmp_path, techresearch.Fetcher(tmp_path, getter=fake_getter([])))
    monkeypatch.setattr(techresearch, "Researcher", lambda home=None, **k: r)
    text = techresearch.agent_tool(tmp_path, "qr tool python")
    assert "decision:" in text and "license=" in text
