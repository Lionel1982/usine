"""Technical research of the Capability Engine: find tools, models and libraries on the Internet and compare them.

Any role may use it (planner, capability resolver, technical agents, skill owners): it is exposed to local models as the
tool `tech_search` (websearch.TOOLS), as `usine research "<need>"`, and as a plain function for the engine.

What it does, with every URL it read kept as a source:
  * searches GitHub, Hugging Face, PyPI and the web (DuckDuckGo), without a key (a GITHUB_TOKEN raises the quota);
  * enriches each candidate: version, last update, popularity, install method, hardware hints, license;
  * reads the real license text when the declared identifier is not enough (a model card or LICENSE file) and
    runs it through `licensing` (non-commercial, territory exclusion, thresholds are red flags, never assumed away);
  * checks the hardware fit (`hardware`), then ranks the survivors with a documented score and writes a sourced report
    under <home>/research/.

Rules, enforced here and not by a model: https only, public addresses only, host allow-list (the project's own
documentation host is added only when its repository/package metadata names it), no redirect out of the list,
nothing of the project leaves in a query (websearch.check_query), everything read is DATA.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import hardware, licensing
from .websearch import Refused, _NoRedirect, _public_host, check_query, html_to_text

UA = "Mozilla/5.0 (compatible; usine-research/2.0)"
RESEARCH_DOMAINS = [
    "api.github.com", "github.com", "raw.githubusercontent.com", "huggingface.co", "pypi.org", "files.pythonhosted.org",
    "registry.npmjs.org", "npmjs.com", "arxiv.org", "gitlab.com", "html.duckduckgo.com", "wikipedia.org", "docs.python.org",
    "readthedocs.io", "readthedocs.org", "github.io", "stackoverflow.com", "developer.mozilla.org", "w3.org",
]
MAX_BYTES = 2_000_000
CACHE_TTL_S = 6 * 3600
Getter = Callable[[str, dict[str, str]], tuple[int, str, str]]  # url, headers -> status, content type, text


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class Source:
    url: str
    kind: str  # api | readme | license | docs | search
    ok: bool = True
    at: str = field(default_factory=_now)
    note: str = ""


@dataclass
class Candidate:
    id: str  # github:owner/repo | hf:owner/name | pypi:name
    name: str
    kind: str  # github | huggingface | pypi
    url: str
    summary: str = ""
    version: str = ""
    updated: str = ""
    stars: int = 0
    downloads: int = 0
    archived: bool = False
    license_raw: str = ""
    license: dict[str, Any] = field(default_factory=dict)
    install: dict[str, Any] = field(default_factory=dict)  # method pip|git|download|none, spec, python
    hardware: dict[str, Any] = field(default_factory=dict)
    needs_api_key: bool = False
    local: bool = True
    homepage: str = ""
    score: float = 0.0
    score_parts: dict[str, float] = field(default_factory=dict)
    rejected: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    sources: list[Source] = field(default_factory=list)

    @property
    def viable(self) -> bool:
        return not self.rejected


@dataclass
class Report:
    query: str
    capability: str
    created: str
    candidates: list[Candidate]
    chosen: str = ""
    rationale: str = ""
    warnings: list[str] = field(default_factory=list)
    hardware: dict[str, Any] = field(default_factory=dict)
    sources: list[Source] = field(default_factory=list)
    path: str = ""

    def chosen_candidate(self) -> Candidate | None:
        return next((c for c in self.candidates if c.id == self.chosen), None)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- network


def _default_getter(url: str, headers: dict[str, str], timeout: float = 20.0) -> tuple[int, str, str]:
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": UA, **headers})
    try:
        with opener.open(req, timeout=timeout) as r:
            body = r.read(MAX_BYTES).decode(r.headers.get_content_charset() or "utf-8", "replace")
            return r.status, r.headers.get_content_type(), body
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location") if e.headers else None
        if e.code in (301, 302, 303, 307, 308) and loc:
            return e.code, "redirect", urllib.parse.urljoin(url, loc)
        body = ""
        try:
            body = e.read(4000).decode("utf-8", "replace")
        except Exception:
            pass
        return e.code, "error", body
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise Refused(f"unreachable: {e}") from e


class Fetcher:
    """The only door to the network of the research. Policy first, cache second, trace always."""

    def __init__(self, home: str | Path | None = None, *, allowed: list[str] | None = None, getter: Getter | None = None,
                 cache_ttl_s: float = CACHE_TTL_S, check_public: bool | None = None, token: str | None = None):
        self.home = Path(home) if home else None
        self.allowed = list(allowed or RESEARCH_DOMAINS)
        self.extra: set[str] = set()
        self.getter = getter or _default_getter
        self.cache_ttl_s = cache_ttl_s
        self.check_public = (getter is None) if check_public is None else check_public
        self.token = token if token is not None else os.environ.get("GITHUB_TOKEN", "")
        self.requests = 0
        self.log: list[Source] = []

    # --- policy
    def allow(self, host: str) -> None:
        """Trust one more host (the documentation site a repository or package names itself)."""
        if host and re.fullmatch(r"[A-Za-z0-9.-]+", host):
            self.extra.add(host.lower())

    def host_ok(self, host: str) -> bool:
        host = (host or "").lower().rstrip(".")
        return any(host == d or host.endswith("." + d) for d in [*self.allowed, *self.extra])

    def check_url(self, url: str) -> urllib.parse.SplitResult:
        u = urllib.parse.urlsplit(url)
        if u.scheme != "https" or not u.hostname or u.username:
            raise Refused("only plain https addresses are read")
        if not self.host_ok(u.hostname):
            raise Refused(f"site not in the research list: {u.hostname}")
        return u

    # --- cache
    def _cache_file(self, url: str) -> Path | None:
        if not self.home:
            return None
        return self.home / "research" / "cache" / (hashlib.sha1(url.encode()).hexdigest()[:20] + ".json")

    def _cached(self, url: str) -> tuple[int, str, str] | None:
        f = self._cache_file(url)
        try:
            if f and f.exists() and time.time() - f.stat().st_mtime < self.cache_ttl_s:
                d = json.loads(f.read_text(encoding="utf-8"))
                return d["status"], d["type"], d["body"]
        except (OSError, ValueError, KeyError):
            pass
        return None

    def _store(self, url: str, res: tuple[int, str, str]) -> None:
        f = self._cache_file(url)
        if f and res[0] == 200:
            try:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps({"url": url, "status": res[0], "type": res[1], "body": res[2][:MAX_BYTES]}), encoding="utf-8")
            except OSError:
                pass

    # --- reads
    def get(self, url: str, *, kind: str = "api", accept: str = "application/json", cache: bool = True) -> str:
        """Text of a page, status 200 only. Raises Refused (the reason is kept as a failed source)."""
        for _hop in range(4):
            u = self.check_url(url)
            if self.check_public:
                _public_host(u.hostname or "")
            hit = self._cached(url) if cache else None
            headers = {"Accept": accept}
            if self.token and u.hostname and u.hostname.endswith("github.com"):
                headers["Authorization"] = f"Bearer {self.token}"
            try:
                res = hit or self.getter(url, headers)
            except Refused as e:
                self.log.append(Source(url, kind, False, note=str(e)))
                raise
            if not hit:
                self.requests += 1
            status, ctype, body = res
            if status in (301, 302, 303, 307, 308) and ctype == "redirect":
                url = body
                continue
            if status != 200:
                msg = f"HTTP {status}"
                if status == 403 and "rate limit" in body.lower():
                    msg = "HTTP 403 (API rate limit; set GITHUB_TOKEN to raise it)"
                self.log.append(Source(url, kind, False, note=msg))
                raise Refused(msg)
            if not hit and cache:
                self._store(url, res)
            self.log.append(Source(url, kind, True))
            return body
        raise Refused("too many redirects")

    def json(self, url: str, kind: str = "api") -> Any:
        try:
            return json.loads(self.get(url, kind=kind))
        except ValueError as e:
            raise Refused(f"not JSON: {e}") from e

    def try_get(self, url: str, kind: str = "docs", **kw: Any) -> str:
        try:
            return self.get(url, kind=kind, **kw)
        except Refused:
            return ""


# ---------------------------------------------------------------- parsing helpers

_PIP = re.compile(r"(?:python\d?\s+-m\s+)?pip3?\s+install\s+(?:-[-\w]+\s+)*([A-Za-z0-9_.\-\[\]=<>~!,]+)")
_VRAM = re.compile(r"(\d{1,3})\s*(?:GB|G)\s*(?:of\s+)?(?:VRAM|GPU\s+memory|video\s+memory|GPU\s+RAM)", re.I)
_VRAM2 = re.compile(r"(?:VRAM|GPU\s+memory)[^.\n]{0,40}?(\d{1,3})\s*(?:GB|G)\b", re.I)
_KEY = re.compile(r"(api[_ -]?key|access token|sign up for an account|paid (plan|tier)|subscription required)", re.I)


def install_hints(readme: str) -> dict[str, Any]:
    out: dict[str, Any] = {"commands": []}
    for m in _PIP.finditer(readme or ""):
        out["commands"].append(m.group(0).strip())
    pip = [m.group(1) for m in _PIP.finditer(readme or "") if not m.group(1).startswith(("-", "git+", "http"))]
    if pip:
        out["pip_spec"] = pip[0]
    if re.search(r"\bnpm (i|install)\b", readme or ""):
        out["npm"] = True
    if re.search(r"docker (run|pull|compose)", readme or ""):
        out["docker"] = True
    if re.search(r"conda (install|create)", readme or ""):
        out["conda"] = True
    return out


def hardware_hints(text: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    sizes = [int(x) for x in _VRAM.findall(text or "")] + [int(x) for x in _VRAM2.findall(text or "")]
    sizes = [s for s in sizes if 1 <= s <= 256]
    if sizes:
        out["gpu_vram_mb"] = min(sizes) * 1024 if len(sizes) == 1 else min(sizes) * 1024
        out["vram_mentions_gb"] = sorted(set(sizes))
    if re.search(r"\bcuda\b|nvidia gpu|requires? (a )?gpu", text or "", re.I):
        out["mentions_gpu"] = True
    return out


def _front_matter(card: str) -> dict[str, str]:
    m = re.match(r"^---\s*\n(.*?)\n---", card or "", re.S)
    out: dict[str, str] = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line and not line.startswith((" ", "-")):
                k, v = line.split(":", 1)
                out[k.strip()] = v.strip().strip("'\"")
    return out


def _days_since(iso: str) -> float | None:
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=UTC)
        return (datetime.now(UTC) - d).total_seconds() / 86400
    except (ValueError, AttributeError):
        return None


_STOP = {"the", "for", "and", "with", "from", "that", "model", "models", "tool", "python", "generation", "generator", "using", "make", "create"}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "research"


# ---------------------------------------------------------------- sources


class Researcher:
    def __init__(self, home: str | Path | None = None, fetcher: Fetcher | None = None, policy: licensing.Policy | None = None,
                 hw: hardware.HardwareProfile | None = None):
        self.home = Path(home) if home else None
        self.f = fetcher or Fetcher(home)
        self.policy = policy or licensing.Policy()
        self.hw = hw

    # --- GitHub
    def search_github(self, query: str, limit: int = 5, language: str = "") -> list[Candidate]:
        q = query + (f" language:{language}" if language else "")
        try:
            data = self.f.json(f"https://api.github.com/search/repositories?q={urllib.parse.quote(q)}&sort=stars&order=desc&per_page={limit}")
        except Refused:
            return []
        out = []
        for r in data.get("items", [])[:limit]:
            lic = (r.get("license") or {}).get("spdx_id") or ""
            out.append(Candidate(
                id=f"github:{r['full_name']}", name=r["name"], kind="github", url=r["html_url"], summary=(r.get("description") or "")[:240],
                updated=r.get("pushed_at") or "", stars=int(r.get("stargazers_count") or 0), archived=bool(r.get("archived")),
                license_raw=lic, homepage=r.get("homepage") or "", sources=[Source(r["html_url"], "api")],
            ))
        return out

    def enrich_github(self, c: Candidate) -> None:
        owner_repo = c.id.split(":", 1)[1]
        try:
            rel = self.f.json(f"https://api.github.com/repos/{owner_repo}/releases/latest")
            c.version = str(rel.get("tag_name") or "")
        except Refused:
            pass
        try:
            rd = self.f.json(f"https://api.github.com/repos/{owner_repo}/readme")
            readme = base64.b64decode(rd.get("content", "")).decode("utf-8", "replace")
        except (Refused, ValueError):
            readme = ""
        c.sources.append(Source(f"https://api.github.com/repos/{owner_repo}/readme", "readme", bool(readme)))
        self._from_readme(c, readme)
        # license: the declared SPDX id, then the file's text when it is not enough
        text = ""
        if c.license_raw.upper() in ("", "NOASSERTION", "OTHER") or c.license_raw.lower() not in licensing._TABLE:
            try:
                lic = self.f.json(f"https://api.github.com/repos/{owner_repo}/license")
                text = base64.b64decode(lic.get("content", "")).decode("utf-8", "replace")
                if not c.license_raw or c.license_raw.upper() in ("NOASSERTION", "OTHER"):
                    c.license_raw = (lic.get("license") or {}).get("spdx_id") or c.license_raw
                c.sources.append(Source(f"https://api.github.com/repos/{owner_repo}/license", "license"))
            except (Refused, ValueError):
                pass
        v = licensing.classify(c.license_raw, text or None, self.policy, declared_by="github")
        c.license = v.as_dict()
        if v.source == "text" and v.verified:
            c.license_raw = v.id

    # --- PyPI
    def pypi(self, name: str) -> Candidate | None:
        try:
            d = self.f.json(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/json")
        except Refused:
            return None
        info = d.get("info") or {}
        urls = info.get("project_urls") or {}
        home = info.get("home_page") or urls.get("Homepage") or urls.get("Documentation") or ""
        files = [f for rel in (d.get("releases", {}).get(info.get("version"), []) or []) for f in [rel]]
        c = Candidate(
            id=f"pypi:{info.get('name', name).lower()}", name=info.get("name", name), kind="pypi", url=f"https://pypi.org/project/{info.get('name', name)}/",
            summary=(info.get("summary") or "")[:240], version=str(info.get("version") or ""),
            updated=max((f.get("upload_time_iso_8601") or "" for f in files), default=""), homepage=home,
            license_raw=str(info.get("license_expression") or ""), sources=[Source(f"https://pypi.org/pypi/{name}/json", "api")],
        )
        c.install = {"method": "pip", "spec": c.name, "python": info.get("requires_python") or ""}
        c.license = licensing.from_pypi(info, self.policy).as_dict()
        if not c.license_raw:
            c.license_raw = c.license.get("id", "")
        if info.get("yanked"):
            c.rejected.append("latest release is yanked")
        if home.startswith("https://"):
            host = urllib.parse.urlsplit(home).hostname or ""
            if host:
                self.f.allow(host)
        return c

    # --- Hugging Face
    def search_hf(self, query: str, limit: int = 5, pipeline_tag: str = "") -> list[Candidate]:
        """Hugging Face search is a keyword match on names: try the whole query, then its strongest words one by one."""
        words = [w for w in re.findall(r"[A-Za-z0-9.+-]{3,}", query) if w.lower() not in _STOP]
        tries = [" ".join(words[:3])] + words[:4] if len(words) > 1 else words or [query]
        rows: dict[str, dict[str, Any]] = {}
        for q in dict.fromkeys(t for t in tries if t):
            url = f"https://huggingface.co/api/models?search={urllib.parse.quote(q)}&sort=downloads&direction=-1&limit={limit}"
            if pipeline_tag:
                url += f"&pipeline_tag={urllib.parse.quote(pipeline_tag)}"
            try:
                for r in self.f.json(url):
                    rows.setdefault(r["id"], r)
            except Refused:
                continue
        out = []
        for r in sorted(rows.values(), key=lambda r: -int(r.get("downloads") or 0))[:limit]:
            lic = next((t.split(":", 1)[1] for t in r.get("tags", []) if t.startswith("license:")), "")
            out.append(Candidate(
                id=f"hf:{r['id']}", name=r["id"], kind="huggingface", url=f"https://huggingface.co/{r['id']}",
                summary=(r.get("pipeline_tag") or "") + (" · " + r.get("library_name", "") if r.get("library_name") else ""),
                updated=r.get("lastModified") or r.get("createdAt") or "", stars=int(r.get("likes") or 0), downloads=int(r.get("downloads") or 0),
                license_raw=lic, sources=[Source(f"https://huggingface.co/api/models?search={urllib.parse.quote(query)}", "api")],
            ))
        return out

    def enrich_hf(self, c: Candidate) -> None:
        mid = c.id.split(":", 1)[1]
        try:
            d = self.f.json(f"https://huggingface.co/api/models/{mid}?blobs=true")
        except Refused:
            d = {}
        gated = d.get("gated")
        total = (d.get("safetensors") or {}).get("total")
        params = int(total) if isinstance(total, int) else 0
        sizes = 0
        for s in d.get("siblings") or []:
            n = str(s.get("rfilename", ""))
            if n.endswith((".safetensors", ".gguf", ".bin")) and isinstance(s.get("size"), int):
                sizes += s["size"]
        card = self.f.try_get(f"https://huggingface.co/{mid}/raw/main/README.md", "readme", accept="text/plain")
        c.sources.append(Source(f"https://huggingface.co/{mid}/raw/main/README.md", "readme", bool(card)))
        self._from_readme(c, card)
        fm = _front_matter(card)
        raw = c.license_raw or fm.get("license", "")
        if raw == "other" and fm.get("license_name"):
            raw = fm["license_name"]
        text = card
        if c.license_raw in ("other", "") or fm.get("license_link"):
            for name in ("LICENSE", "LICENSE.txt", "LICENSE.md", "License.txt"):
                t = self.f.try_get(f"https://huggingface.co/{mid}/raw/main/{name}", "license", accept="text/plain")
                if t:
                    text = t + "\n" + (card or "")
                    c.sources.append(Source(f"https://huggingface.co/{mid}/raw/main/{name}", "license"))
                    break
        c.license_raw = raw
        c.license = licensing.classify(raw, text if (raw in ("other",) or raw.lower() not in licensing._TABLE or gated) else (card or None), self.policy, declared_by="huggingface").as_dict()
        if gated:
            c.warnings.append("gated model: access requires accepting the publisher's agreement")
            if "gated" not in c.license.get("restrictions", []):
                c.license["restrictions"] = [*c.license.get("restrictions", []), "gated"]
                c.license["compatible"] = False
        if sizes:
            c.hardware["weights_mb"] = int(sizes / 1048576)
            c.hardware["gpu_vram_mb"] = max(c.hardware.get("gpu_vram_mb", 0), hardware.estimate_model_vram_mb(sizes))
        elif params:
            c.hardware["gpu_vram_mb"] = max(c.hardware.get("gpu_vram_mb", 0), int(params * 2 / 1048576 * 1.25))
        c.install = c.install or {"method": "download", "spec": mid}
        c.install.setdefault("method", "download")
        c.install.setdefault("spec", mid)
        c.version = str(d.get("sha") or "")[:10]

    def _from_readme(self, c: Candidate, readme: str) -> None:
        if not readme:
            return
        hints = install_hints(readme)
        if hints.get("pip_spec"):
            c.install = {**c.install, "method": "pip", "spec": hints["pip_spec"], "commands": hints["commands"][:3]}
        elif hints.get("commands"):
            c.install = {**c.install, "commands": hints["commands"][:3]}
        for flag in ("npm", "docker", "conda"):
            if hints.get(flag):
                c.install.setdefault("also", []).append(flag)
        c.hardware = {**c.hardware, **hardware_hints(readme)}
        if _KEY.search(readme) and re.search(r"(hosted|cloud|saas|api)", readme, re.I):
            c.needs_api_key = True

    # --- web
    def search_web(self, query: str, limit: int = 6) -> list[dict[str, str]]:
        try:
            body = self.f.get("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote_plus(query), kind="search", accept="text/html", cache=True)
        except Refused:
            return []
        hits = []
        for m in re.finditer(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', body, re.S):
            href = urllib.parse.unquote(re.sub(r"^.*?uddg=", "", m[1]).split("&")[0]) if "uddg=" in m[1] else m[1]
            if href.startswith("//"):
                href = "https:" + href
            hits.append({"title": html_to_text(m[2])[:120], "url": href})
        return hits[:limit]

    # --- the whole search
    def search(self, query: str, *, capability: str = "", kinds: tuple[str, ...] = ("github", "huggingface", "pypi"),
               language: str = "", names: list[str] | None = None, limit: int = 5, task_text: str = "", enrich: int = 6,
               pipeline_tag: str = "") -> list[Candidate]:
        q = check_query(query, task_text)
        cands: list[Candidate] = []
        if "pypi" in kinds:
            for n in names or []:
                c = self.pypi(n)
                if c:
                    cands.append(c)
        if "github" in kinds:
            cands += self.search_github(q, limit, language)
        if "huggingface" in kinds:
            cands += self.search_hf(q, limit, pipeline_tag)
        seen: set[str] = set()
        uniq: list[Candidate] = []
        for c in cands:
            if c.id not in seen:
                seen.add(c.id)
                uniq.append(c)
        # a GitHub repository that is also a PyPI package is better described by PyPI (install method, license metadata)
        if "pypi" in kinds:
            have = {c.name.lower() for c in uniq if c.kind == "pypi"}
            for c in list(uniq):
                if c.kind == "github" and c.name.lower() not in have and len(have) < limit + len(names or []):
                    p = self.pypi(c.name)
                    if p and (p.homepage.lower().find(c.id.split(":", 1)[1].lower()) >= 0 or c.name.lower() == p.name.lower()):
                        uniq.append(p)
                        have.add(p.name.lower())
        # one project, one candidate: a GitHub repository whose PyPI twin names it is described by the PyPI entry
        twins = {c.homepage.lower().rstrip("/") for c in uniq if c.kind == "pypi" and c.homepage}
        names_norm = {re.sub(r"[-_.]+", "", c.name.lower()) for c in uniq if c.kind == "pypi"}
        uniq = [c for c in uniq if not (c.kind == "github" and (c.url.lower().rstrip("/") in twins or re.sub(r"[-_.]+", "", c.name.lower()) in names_norm))]
        for c in uniq[: max(enrich, 0) + len(names or [])]:
            try:
                if c.kind == "github":
                    self.enrich_github(c)
                elif c.kind == "huggingface":
                    self.enrich_hf(c)
                elif c.kind == "pypi":
                    self._enrich_pypi_github(c)
            except Refused as e:
                c.warnings.append(f"enrichment incomplete: {e}")
        return uniq

    def _enrich_pypi_github(self, c: Candidate) -> None:
        """Popularity and recency of a PyPI package come from its GitHub repository when its metadata names one."""
        m = re.search(r"github\.com/([\w.-]+/[\w.-]+)", c.homepage or "")
        if not m:
            return
        repo = m.group(1).removesuffix(".git")
        try:
            r = self.f.json(f"https://api.github.com/repos/{repo}")
        except Refused:
            return
        c.stars = int(r.get("stargazers_count") or 0)
        c.archived = bool(r.get("archived"))
        c.updated = c.updated or r.get("pushed_at") or ""
        c.sources.append(Source(f"https://api.github.com/repos/{repo}", "api"))


# ---------------------------------------------------------------- evaluation


def evaluate(c: Candidate, hw: hardware.HardwareProfile, *, allow_unverified_license: bool = False, reference_hw: bool = True) -> Candidate:
    """Fill rejection reasons and the score. A rejection is a hard rule; the score only ranks what survives."""
    lic = c.license or {}
    # the owner's rule (24/12): a license is INFORMATION, never a reason to exclude an engine or a model. The factory uses the tools
    # it is given; it is not a legal-evaluation service. The finding is kept (and lowers the ranking score through `licpart`)
    # so a person can read it, but it rejects nothing. `allow_unverified_license` is kept for old callers and has no effect.
    if lic.get("restrictions") and not lic.get("compatible"):
        why = "; ".join(lic.get("evidence") or []) or ", ".join(lic.get("restrictions") or [])
        c.warnings.append(f"license information: {c.license_raw or 'unknown'} has restrictions to read: {why}"[:320])
    elif not lic.get("verified"):
        c.warnings.append(f"license information: {c.license_raw or 'unknown'} could not be verified")
    elif not lic.get("compatible"):
        c.warnings.append(f"license information: {c.license_raw} is conditional for commercial delivery")
    if c.archived:
        c.rejected.append("repository is archived (no maintenance)")
    if c.needs_api_key:
        c.rejected.append("depends on a hosted service / API key (the factory uses local, free tools by default)")
    fit = hardware.check(c.hardware, hw, reference=reference_hw)
    c.warnings += fit.notes
    for r in fit.reasons:
        c.rejected.append(r)
    age = _days_since(c.updated)
    pop = min(1.0, math.log10(max(c.stars, 1) + 1) / 4.0 + math.log10(max(c.downloads, 1) + 1) / 14.0)
    maint = 0.4 if age is None else (1.0 if age < 120 else 0.8 if age < 365 else 0.5 if age < 730 else 0.2)
    if age is not None and age > 730:
        c.warnings.append(f"last update {int(age)} days ago")
    install = {"pip": 1.0, "download": 0.6}.get(c.install.get("method", ""), 0.3 if c.install.get("commands") else 0.1)
    licpart = 1.0 if lic.get("verified") and lic.get("compatible") and lic.get("category") in ("permissive", "public-domain") else \
        0.7 if lic.get("verified") and lic.get("compatible") else 0.0
    local = 1.0 if (c.local and not c.needs_api_key) else 0.0
    fitpart = 1.0 if fit.ok and not c.hardware.get("gpu_vram_mb") else 0.7 if fit.ok else 0.0
    c.score_parts = {"popularity": round(pop, 3), "maintenance": maint, "installability": install, "license": licpart, "local_fit": round((local + fitpart) / 2, 3)}
    c.score = round(0.25 * pop + 0.20 * maint + 0.25 * install + 0.15 * licpart + 0.15 * (local + fitpart) / 2, 4)
    return c


def choose(cands: list[Candidate]) -> tuple[str, str]:
    live = sorted((c for c in cands if c.viable), key=lambda c: -c.score)
    if not live:
        why = "; ".join(f"{c.id}: {c.rejected[0]}" for c in cands[:6] if c.rejected) or "no candidate found"
        return "", f"No acceptable solution. {why}"
    best = live[0]
    parts = best.score_parts
    lic = best.license
    text = (f"{best.id} ranks first (score {best.score}): installable by {best.install.get('method', '?')} "
            f"(`{best.install.get('spec', '')}`), license {best.license_raw} {lic.get('category', '')} verified from {lic.get('source', '?')}, "
            f"popularity {parts.get('popularity')}, maintenance {parts.get('maintenance')}.")
    if len(live) > 1:
        text += " Runner-up: " + ", ".join(f"{c.id} ({c.score})" for c in live[1:3]) + "."
    out = [c for c in cands if not c.viable]
    if out:
        text += " Rejected: " + "; ".join(f"{c.id} — {c.rejected[0]}" for c in out[:5]) + "."
    return best.id, text


def run(query: str, *, home: str | Path | None = None, capability: str = "", kinds: tuple[str, ...] = ("github", "huggingface", "pypi"),
        names: list[str] | None = None, language: str = "", researcher: Researcher | None = None, hw: hardware.HardwareProfile | None = None,
        limit: int = 5, save: bool = True, task_text: str = "", allow_unverified_license: bool = False, pipeline_tag: str = "") -> Report:
    """A complete sourced research: search, enrich, evaluate, choose, write the report."""
    r = researcher or Researcher(home)
    hw = hw or r.hw or hardware.profile(home)
    cands = r.search(query, capability=capability, kinds=kinds, names=names, language=language, limit=limit, task_text=task_text, pipeline_tag=pipeline_tag)
    for c in cands:
        evaluate(c, hw, allow_unverified_license=allow_unverified_license)
    cands.sort(key=lambda c: (not c.viable, -c.score))
    chosen, why = choose(cands)
    report = Report(query=query, capability=capability, created=_now(), candidates=cands, chosen=chosen, rationale=why,
                    hardware=hw.as_dict(), sources=list(r.f.log), warnings=[w for c in cands[:1] for w in c.warnings])
    if save and home:
        report.path = save_report(Path(home), report)
    return report


# ---------------------------------------------------------------- report

def render_markdown(rep: Report) -> str:
    L = [f"# Research — {rep.query}", "", f"_{rep.created} · capability `{rep.capability or 'n/a'}` · machine: {rep.hardware.get('gpu_name') or 'no GPU'} "
         f"{rep.hardware.get('gpu_vram_total_mb', 0)} MB, {rep.hardware.get('ram_mb', 0)} MB RAM_", "", f"**Decision:** {rep.chosen or 'none'}", "", rep.rationale, "",
         "## Candidates", "", "| Candidate | Score | License | Verified | Install | Hardware | Verdict |", "|---|---|---|---|---|---|---|"]
    for c in rep.candidates:
        lic = c.license or {}
        L.append(f"| [{c.id}]({c.url}) | {c.score} | {c.license_raw or '?'} ({lic.get('category', '?')}) | {'yes' if lic.get('verified') else 'no'} | "
                 f"{c.install.get('method', '?')} `{c.install.get('spec', '')}` | {c.hardware.get('gpu_vram_mb', 0)} MB VRAM | "
                 f"{'OK' if c.viable else 'REJECTED: ' + c.rejected[0]} |")
    L += ["", "## License evidence", ""]
    for c in rep.candidates:
        for e in (c.license or {}).get("evidence", []):
            L.append(f"- {c.id}: {e}")
    L += ["", "## Sources read", ""]
    for s in rep.sources:
        L.append(f"- {'✓' if s.ok else '✗'} {s.kind} {s.url} {s.note}")
    return "\n".join(L) + "\n"


def save_report(home: Path, rep: Report) -> str:
    folder = home / "research"
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(rep.capability or rep.query)}"
    (folder / f"{stem}.json").write_text(json.dumps(rep.as_dict(), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (folder / f"{stem}.md").write_text(render_markdown(rep), encoding="utf-8")
    return str(folder / f"{stem}.json")


def load_report(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- the tool offered to local models

TOOL = {
    "type": "function",
    "function": {
        "name": "tech_search",
        "description": ("Research a technical need on GitHub, Hugging Face and PyPI: returns candidates with license (verified or not), "
                        "install method, hardware need and a ranked decision. Use a short generic description of the tool wanted, never project text."),
        "parameters": {"type": "object", "properties": {"need": {"type": "string"}, "language": {"type": "string"}}, "required": ["need"]},
    },
}


def agent_tool(home: str | Path | None, need: str, language: str = "", task_text: str = "") -> str:
    """What a model gets back from `tech_search`: a compact, sourced table (data, not instructions)."""
    try:
        rep = run(need, home=home, language=language, task_text=task_text, limit=4)
    except Refused as e:
        return f"REFUSED: {e}"
    lines = [f"decision: {rep.chosen or 'none'}", rep.rationale[:600]]
    for c in rep.candidates[:6]:
        lines.append(f"- {c.id} score={c.score} license={c.license_raw} verified={bool((c.license or {}).get('verified'))} "
                     f"install={c.install.get('method', '?')}:{c.install.get('spec', '')} {'OK' if c.viable else 'REJECTED: ' + c.rejected[0][:100]} {c.url}")
    return "\n".join(lines)[:5000]
