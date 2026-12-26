"""License Checker of the Capability Engine.

A license is never taken as compatible because its name sounds friendly. The verdict says WHY and from WHAT:

  * `verified`  the SPDX identifier is in the table below, or the license text was read and no red flag was found;
  * `unverified` only a claimed name/identifier that the table does not know (e.g. "other", "NOASSERTION"), no text;
  * `restricted` a red flag (non-commercial, research only, territory exclusion, user thresholds, use restrictions).

`compatible` is true only for a verified verdict without restriction for the declared use. Everything else needs a human
decision, and the engine records the reason instead of installing.

Territory: the factory's owner works from France. A license that excludes the European Union is therefore blocking
(`policy.region`). This is a text scan, not legal advice: the matching sentence is returned so a person can read it.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

# SPDX id (lower case) -> (category, commercial use, note)
_TABLE: dict[str, tuple[str, str, str]] = {
    "mit": ("permissive", "yes", ""),
    "mit-0": ("permissive", "yes", ""),
    "apache-2.0": ("permissive", "yes", "patent grant, keep the NOTICE"),
    "bsd-2-clause": ("permissive", "yes", ""),
    "bsd-3-clause": ("permissive", "yes", ""),
    "bsd-3-clause-clear": ("permissive", "yes", "no patent grant"),
    "0bsd": ("permissive", "yes", ""),
    "isc": ("permissive", "yes", ""),
    "unlicense": ("public-domain", "yes", ""),
    "cc0-1.0": ("public-domain", "yes", ""),
    "zlib": ("permissive", "yes", ""),
    "psf-2.0": ("permissive", "yes", ""),
    "python-2.0": ("permissive", "yes", ""),
    "hpnd": ("permissive", "yes", ""),
    "mpl-2.0": ("weak-copyleft", "yes", "file-level copyleft: modifications to MPL files are shared"),
    "lgpl-2.1": ("weak-copyleft", "yes", "keep it a separate library/process"),
    "lgpl-2.1-only": ("weak-copyleft", "yes", "keep it a separate library/process"),
    "lgpl-2.1-or-later": ("weak-copyleft", "yes", "keep it a separate library/process"),
    "lgpl-3.0": ("weak-copyleft", "yes", "keep it a separate library/process"),
    "lgpl-3.0-only": ("weak-copyleft", "yes", "keep it a separate library/process"),
    "lgpl-3.0-or-later": ("weak-copyleft", "yes", "keep it a separate library/process"),
    "gpl-2.0": ("strong-copyleft", "conditional", "used as a separate process only; never linked into delivered code"),
    "gpl-2.0-only": ("strong-copyleft", "conditional", "used as a separate process only; never linked into delivered code"),
    "gpl-2.0-or-later": ("strong-copyleft", "conditional", "used as a separate process only; never linked into delivered code"),
    "gpl-3.0": ("strong-copyleft", "conditional", "used as a separate process only; never linked into delivered code"),
    "gpl-3.0-only": ("strong-copyleft", "conditional", "used as a separate process only; never linked into delivered code"),
    "gpl-3.0-or-later": ("strong-copyleft", "conditional", "used as a separate process only; never linked into delivered code"),
    "agpl-3.0": ("network-copyleft", "conditional", "network use triggers source sharing: local tool use only"),
    "agpl-3.0-only": ("network-copyleft", "conditional", "network use triggers source sharing: local tool use only"),
    "agpl-3.0-or-later": ("network-copyleft", "conditional", "network use triggers source sharing: local tool use only"),
    "cc-by-4.0": ("permissive", "yes", "attribution"),
    "cc-by-sa-4.0": ("share-alike", "conditional", "derivatives must be shared alike"),
    "openrail": ("use-restricted", "conditional", "use-based restrictions apply: read them"),
    "openrail++": ("use-restricted", "conditional", "use-based restrictions apply: read them"),
    "creativeml-openrail-m": ("use-restricted", "conditional", "use-based restrictions apply: read them"),
    "bigscience-openrail-m": ("use-restricted", "conditional", "use-based restrictions apply: read them"),
}
_NC = re.compile(r"^(cc-by-nc|cc-by-nc-sa|cc-by-nc-nd|cc-by-nd)", re.I)
_UNKNOWN_IDS = {"", "other", "noassertion", "unknown", "none", "null", "custom", "see license", "see license file"}

_RED_FLAGS: list[tuple[str, re.Pattern[str], str]] = [
    ("non-commercial", re.compile(r"non[- ]?commercial|not for commercial|for research (purposes )?only|academic (use|purposes) only|research (use )?only", re.I), "commercial use is excluded"),
    ("territory", re.compile(r"(does not apply|shall not apply|not (be )?(licensed|available)|excluded?|prohibit\w*)[^.]{0,160}(european union|\bEU\b|united kingdom|south korea|\bkorea\b|china|russia)", re.I), "a territory is excluded"),
    ("territory", re.compile(r"(european union|\bEU\b|united kingdom|south korea)[^.]{0,80}(does not apply|shall not apply|not licensed|excluded|prohibited|not (be )?available)", re.I), "a territory is excluded"),
    ("user-threshold", re.compile(r"(more than|exceed\w*|over)\s+[\d,\.]+\s*(million\s+)?monthly active users", re.I), "a user-count threshold triggers another license"),
    ("revenue-threshold", re.compile(r"(annual|yearly) (gross )?revenue[^.]{0,60}(exceed|more than|over|above)", re.I), "a revenue threshold triggers a commercial license"),
    ("use-restrictions", re.compile(r"(acceptable use policy|use[- ]based restrictions|you (may|shall) not use (the )?(model|software)[^.]{0,40}to)", re.I), "use-based restrictions apply"),
    ("no-redistribution", re.compile(r"(may not|shall not|must not|not)\s+(be\s+)?(redistribut|sublicens|re-distribut)\w*", re.I), "redistribution is limited"),
    ("gated", re.compile(r"(request access|gated|agree to share your (contact )?information|access to this (model|repository) is restricted)", re.I), "access requires an agreement"),
]


@dataclass
class LicenseVerdict:
    id: str  # SPDX-like identifier or the claimed name
    category: str  # permissive, public-domain, weak-copyleft, strong-copyleft, network-copyleft, use-restricted, share-alike, non-commercial, unknown
    commercial_use: str  # yes | conditional | no | unknown
    verified: bool
    compatible: bool
    source: str  # spdx | text | declared | none
    restrictions: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)  # sentences that triggered a red flag
    notes: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Policy:
    region: str = "EU"  # where the owner works: territory exclusions of this region block
    commercial: bool = True  # the factory delivers to clients: commercial use must be allowed
    allow_copyleft_tools: bool = True  # (A)GPL tools run as separate local processes are acceptable, never as linked code


_REGION_WORDS = {
    "EU": ("european union", "eu", "france", "europe"),
    "FR": ("european union", "eu", "france", "europe"),
    "UK": ("united kingdom", "uk"),
    "KR": ("south korea", "korea"),
}


def _sentence_around(text: str, m: re.Match[str]) -> str:
    start = max(text.rfind(".", 0, m.start()), text.rfind("\n", 0, m.start())) + 1
    ends = [i for i in (text.find(".", m.end()), text.find("\n", m.end())) if i != -1]
    end = min(ends) + 1 if ends else len(text)
    return " ".join(text[start:end].split())[:300]


def scan_text(text: str, policy: Policy | None = None) -> tuple[list[str], list[str]]:
    """Red flags found in a license/model-card text: (restriction names, evidence sentences)."""
    policy = policy or Policy()
    flags: list[str] = []
    evidence: list[str] = []
    for name, rx, why in _RED_FLAGS:
        for m in rx.finditer(text or ""):
            sentence = _sentence_around(text, m)
            if name == "territory":
                low = sentence.lower()
                if not any(w in low for w in _REGION_WORDS.get(policy.region.upper(), (policy.region.lower(),))):
                    continue  # another territory is excluded: not the owner's
            if name == "no-redistribution" and ("commercial" not in text.lower() and "model" not in text.lower()):
                continue
            if name not in flags:
                flags.append(name)
            if sentence not in evidence:
                evidence.append(f"{why}: {sentence}")
            break
    return flags, evidence[:6]


def classify(identifier: str | None, text: str | None = None, policy: Policy | None = None, *, declared_by: str = "") -> LicenseVerdict:
    """Verdict for a declared license name/SPDX id and, when available, the license/model-card text."""
    policy = policy or Policy()
    raw = (identifier or "").strip()
    key = raw.lower().replace(" ", "-")
    flags: list[str] = []
    evidence: list[str] = []
    if text:
        flags, evidence = scan_text(text, policy)
    if _NC.match(key):
        flags = ["non-commercial", *[f for f in flags if f != "non-commercial"]]
        evidence = [f"identifier {raw} excludes commercial use", *evidence]
    base = _TABLE.get(key)
    from_text = False
    if base is None and text and not flags:
        guess = identify_text(text)
        if guess and guess.lower() in _TABLE:
            key, raw, base, from_text = guess.lower(), guess if not raw or raw.lower() in _UNKNOWN_IDS else f"{raw} ({guess})", _TABLE[guess.lower()], True
    if base and not flags:
        category, commercial, note = base
        compatible = commercial == "yes" or (commercial == "conditional" and category in ("strong-copyleft", "network-copyleft") and policy.allow_copyleft_tools)
        if category == "use-restricted":
            compatible = False  # its use restrictions have to be read by a person
        return LicenseVerdict(raw, category, commercial, True, compatible, "text" if from_text else "spdx", [note] if note and commercial != "yes" else [], [], note)
    if flags:
        category = "non-commercial" if "non-commercial" in flags else ("use-restricted" if flags else "unknown")
        commercial = "no" if "non-commercial" in flags or "territory" in flags else "conditional"
        return LicenseVerdict(raw or "custom", category, commercial, bool(text), False, "text" if text else "declared", flags, evidence,
                              "red flag(s) found: a person must read the license before use")
    if raw.lower() in _UNKNOWN_IDS or key not in _TABLE:
        if text and len(text) > 400:
            # A text was read and no red flag matched, but an unknown license is never auto-accepted.
            return LicenseVerdict(raw or "custom", "unknown", "unknown", False, False, "text", ["unrecognised license"], [],
                                  "custom license text read without a recognised red flag: still needs a person")
        return LicenseVerdict(raw or "unknown", "unknown", "unknown", False, False, "none" if not raw else "declared", ["no verifiable license"], [],
                              f"license not verified{(' (' + declared_by + ')') if declared_by else ''}")
    return LicenseVerdict(raw, "unknown", "unknown", False, False, "declared", ["unrecognised license"], [], "")


def identify_text(text: str) -> str:
    """SPDX id recognised from the wording of a license file ('' when none is recognised with confidence)."""
    t = " ".join((text or "").lower().split())
    if "apache license" in t and "version 2.0" in t:
        return "Apache-2.0"
    if "mozilla public license" in t and "2.0" in t:
        return "MPL-2.0"
    if "gnu affero general public license" in t:
        return "AGPL-3.0"
    if "gnu lesser general public license" in t:
        return "LGPL-3.0" if "version 3" in t else "LGPL-2.1"
    if "gnu general public license" in t:
        return "GPL-3.0" if "version 3" in t else "GPL-2.0"
    if "this is free and unencumbered software released into the public domain" in t:
        return "Unlicense"
    if "permission is hereby granted, free of charge, to any person obtaining a copy" in t:
        return "MIT"
    if "permission to use, copy, modify, and/or distribute this software for any purpose with or without fee" in t:
        return "ISC"
    if "redistribution and use in source and binary forms" in t:
        return "BSD-3-Clause" if "neither the name" in t or ("the name of the" in t and "may not be used" in t) else "BSD-2-Clause"
    return ""


def from_pypi(info: dict[str, Any], policy: Policy | None = None) -> LicenseVerdict:
    """PyPI metadata: license_expression (PEP 639) > license classifier > license field (may be a whole text)."""
    expr = str(info.get("license_expression") or "").strip()
    if expr:
        return classify(expr, None, policy, declared_by="pypi")
    for c in info.get("classifiers") or []:
        c = str(c)
        if c.startswith("License :: OSI Approved ::"):
            name = c.split("::")[-1].strip()
            return classify(_classifier_to_spdx(name), None, policy, declared_by="pypi classifier")
    lic = str(info.get("license") or "").strip()
    if lic:
        return classify(_classifier_to_spdx(lic) if len(lic) < 80 else "", lic if len(lic) >= 80 else None, policy, declared_by="pypi")
    return classify("", None, policy, declared_by="pypi")


_CLASSIFIER = {
    "mit license": "MIT", "mit": "MIT", "bsd license": "BSD-3-Clause", "bsd": "BSD-3-Clause", "bsd-3-clause": "BSD-3-Clause",
    "bsd-2-clause": "BSD-2-Clause", "apache software license": "Apache-2.0", "apache 2.0": "Apache-2.0", "apache-2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0", "isc license (iscl)": "ISC", "isc": "ISC", "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "gnu general public license v3 (gplv3)": "GPL-3.0", "gnu general public license v3 or later (gpl-3.0-or-later)": "GPL-3.0-or-later",
    "gnu general public license v2 (gplv2)": "GPL-2.0", "gnu lesser general public license v3 (lgplv3)": "LGPL-3.0",
    "gnu lesser general public license v2 or later (lgplv2+)": "LGPL-2.1-or-later", "gnu affero general public license v3": "AGPL-3.0",
    "python software foundation license": "PSF-2.0", "the unlicense (unlicense)": "Unlicense", "zlib/libpng license": "Zlib",
}


def _classifier_to_spdx(name: str) -> str:
    return _CLASSIFIER.get(name.strip().lower(), name.strip())
