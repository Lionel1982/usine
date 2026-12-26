"""Configuration: nothing machine-specific lives in the code.

Resolution order (later wins):
  1. built-in defaults below
  2. <home>/usine.toml
  3. environment variables USINE_<SECTION>__<KEY> (e.g. USINE_RESOURCES__GPU_VRAM_MB=12000)

<home> is $USINE_HOME, else ~/.usine. It holds the database, artifacts, components and logs.
Paths in the file may be relative: they are resolved against <home>.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from .contracts import Project


class ResourcesConfig(BaseModel):
    gpu_vram_mb: int | None = None  # None = detect (nvidia-smi); 0 = no GPU work scheduled
    cpu_slots: int = 4
    max_parallel_runs: int = 3


class OllamaConfig(BaseModel):
    url: str = "http://127.0.0.1:11434"
    num_ctx: int = 32768  # always explicit: Ollama silently truncates otherwise
    keep_alive: str = "5m"


class LlmConfig(BaseModel):
    """How models are called (rules learned by the old factory, see models.py)."""

    max_tokens: dict[str, int] = {"default": 3000, "coder": 16000, "planner": 8000}  # num_predict per role, always bounded
    token_floors: dict[str, int] = {}  # model -> minimum num_predict (tuned by the retrospective)
    think: dict[str, Any] = {"planner": "high"}  # role -> think value, sent to gpt-oss only
    think_all_models: bool = False
    sequences: dict[str, list[list[Any]]] = {}  # role -> [[model, attempts], ...], e.g. coder: 4 x gpt-oss:20b then 2 x qwen3-coder:30b
    routing: bool = True  # prefer the model that measurably succeeds best for the task category
    routing_min_attempts: int = 8
    routing_margin: float = 0.15
    log_calls: bool = True  # <home>/logs/llm_calls.jsonl
    structure: bool = True  # the model proposes the rubriques of a project and reads its delivered requests (structure.py)


class HostConfig(BaseModel):
    """Sharing the machine with Studio Creation (see host.py)."""

    yield_to_studio: bool = True  # no GPU work while ComfyUI has work queued or running
    comfy_url: str = "http://127.0.0.1:8188"
    gpu_lease_dir: str | None = None  # shared GPU lease folder (plan G, e.g. <WORKDIR>); None = off
    instance_port: int = 47232  # one factory loop per machine (the old factory holds 47231)
    tray: bool = True  # taskbar icon while the loop runs (Windows); its Exit entry stops the loop cleanly


class WebConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8765


class WebSearchConfig(BaseModel):
    """Web research of the local models (websearch.py). Edit allowed_domains here; the factory reads it at every call."""

    enabled: bool = True
    roles: list[str] = ["planner", "writer", "architect", "resolver", "coder"]  # roles that may look things up
    allowed_domains: list[str] = [
        "wikipedia.org", "docs.python.org", "developer.mozilla.org", "pypi.org", "readthedocs.io", "stackoverflow.com",
        "github.com", "raw.githubusercontent.com", "npmjs.com", "w3.org", "docs.pytest.org",
        "huggingface.co",  # model/dataset discovery for the capability engine
    ]
    max_requests: int = 6  # per ticket
    max_chars: int = 6000  # kept per page
    timeout_s: float = 15.0
    rounds: int = 4


class DiscordConfig(BaseModel):
    enabled: bool = False
    token_env: str = "USINE_DISCORD_TOKEN"  # the token itself is never stored in the file
    token_file: str | None = None  # or a .env file holding DISCORD_BOT_TOKEN=...
    channel_id: str | None = None  # a channel dedicated to Usine
    allowed_user_ids: list[str] = []


class ConnectionConfig(BaseModel):
    """Application contract checks (see connection.py)."""

    ttl_s: float = 300.0  # a project status older than this is re-checked before planning
    check_at_startup: bool = True  # `usine run` / `usine serve` check every project that has a contract


class WorkflowConfig(BaseModel):
    """Optional planner rules. Every switch defaults to today's behaviour."""

    templates: bool = False  # enforce templates.apply_template on plans that have implementation steps
    width_model: bool = False  # ask the model about the width of a long request without an enumeration


class PlanConfig(BaseModel):
    """[plan] section of usine.toml (or USINE_PLAN__MAX_TASKS)."""

    max_tasks: int = Field(default=15, ge=2)  # a plan over this size is too big for ONE child ticket: it is re-split once
    refresh_stale: bool = True  # 25/12: a ticket not yet started gets a new plan when the factory learned since it was planned


class AutonomyConfig(BaseModel):
    """Zéro attente (section [autonomy]) : une question restée sans réponse reçoit la recommandation après ce délai."""

    enabled: bool = True
    decision_delay_s: float = Field(default=300.0, ge=0)  # 0 = tout de suite


class CapabilityEngineConfig(BaseModel):
    """Capability Engine (section [capability_engine]): detect gaps, research, acquire and prove new skills on its own."""

    enabled: bool = True
    auto_acquire: bool = True  # free + local + verified-license + sandboxed + tested: no owner question
    acquire_in_plan: bool = True  # the planner waits for an acquisition of a missing capability it needs
    max_inline_s: float = Field(default=900.0, ge=30)  # longest wait of the planner for acquisitions
    enforce_plan: bool = True  # first plan that leaves out a usable mandatory capability is sent back once
    evidence_skills: bool = True  # SKILL.md cards for capabilities with measured production evidence
    min_runs_for_card: int = Field(default=5, ge=1)
    min_success_for_card: float = Field(default=0.6, ge=0, le=1)
    maintenance_interval_s: float = Field(default=600.0, ge=30)
    region: str = "EU"  # a license that excludes this territory blocks (licensing.Policy.region)


class ReviewConfig(BaseModel):
    """Détecteur de boucle du juge (section [review])."""

    loop_detect: bool = True
    loop_abandon_repeats: int = Field(default=2, ge=1)  # même défaut refusé N fois de suite: on arrête de refaire pareil


class MetaConfig(BaseModel):
    """Bornes de la boucle objectifs / preuves (section [meta] ou USINE_META__MAX_SUBGOALS)."""

    enabled: bool = True
    max_subgoals: int = Field(default=8, ge=1)
    max_depth: int = Field(default=2, ge=1)
    max_seconds: float = Field(default=14400.0, gt=0)  # budget temps du ticket, depuis la création du ledger
    max_gpu_seconds: float = Field(default=3600.0, ge=0)
    max_tokens: int = Field(default=600000, ge=0)
    max_corrections: int = Field(default=6, ge=0)
    repetition_limit: int = Field(default=2, ge=1)  # même signature ou même écart sans progrès
    max_evaluations: int = Field(default=40, ge=1)


class PreemptConfig(BaseModel):
    """A direct request takes the card from what runs (usine/preempt.py)."""

    enabled: bool = True
    grace_s: float = 20.0  # work ending within this is waited for instead of being cut


class MachineConfig(BaseModel):
    """Hard memory guard (section [machine] / USINE_MACHINE__*). When headroom is low no new run starts;
    at the critical threshold the running model call is interrupted (its task goes back to the queue)."""

    enabled: bool = True
    warn_available_mb: int = Field(default=3072, ge=256)
    critical_available_mb: int = Field(default=1024, ge=128)
    warn_commit_mb: int = Field(default=4096, ge=256)
    critical_commit_mb: int = Field(default=2048, ge=128)
    hysteresis_mb: int = Field(default=1024, ge=0)


class Settings(BaseModel):
    home: Path
    db_path: Path
    artifacts_dir: Path
    components_dirs: list[Path]
    resources: ResourcesConfig = Field(default_factory=ResourcesConfig)
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    web: WebConfig = Field(default_factory=WebConfig)
    websearch: WebSearchConfig = Field(default_factory=WebSearchConfig)
    host: HostConfig = Field(default_factory=HostConfig)
    llm: LlmConfig = Field(default_factory=LlmConfig)
    discord: DiscordConfig = Field(default_factory=DiscordConfig)
    connection: ConnectionConfig = Field(default_factory=ConnectionConfig)
    workflow: WorkflowConfig = Field(default_factory=WorkflowConfig)
    plan: PlanConfig = Field(default_factory=PlanConfig)
    meta: MetaConfig = Field(default_factory=MetaConfig)
    autonomy: AutonomyConfig = Field(default_factory=AutonomyConfig)
    capability_engine: CapabilityEngineConfig = Field(default_factory=CapabilityEngineConfig)
    review: ReviewConfig = Field(default_factory=ReviewConfig)
    preempt: PreemptConfig = Field(default_factory=PreemptConfig)
    machine: MachineConfig = Field(default_factory=MachineConfig)
    projects: list[Project] = []
    models: dict[str, str] = {}  # role -> model name, used by built-in components (planner, coder...)
    deliveries_dir: Path | None = None
    poll_interval_s: float = 1.0


DEFAULT_TOML = """\
# Usine configuration. Every path may be relative to this file's folder.

# components_dirs = ["components"]   # folders scanned for *.toml component manifests
# deliveries_dir = "deliveries"      # where finished results are exported

[resources]
# gpu_vram_mb = 16000    # detected automatically when absent; 0 disables GPU tasks
cpu_slots = 4
max_parallel_runs = 3

[ollama]
url = "http://127.0.0.1:11434"
num_ctx = 32768

[web]
host = "127.0.0.1"
port = 8765

[llm]
# max_tokens = { default = 3000, coder = 16000, planner = 8000 }   # always bounded (27/11: 30 min of blanks)
# token_floors = { "gpt-oss:20b" = 4000 }                         # per-model minimum, tuned by the retrospective
# think = { planner = "high" }                                    # sent to gpt-oss only
# sequences = { coder = [["gpt-oss:20b", 4], ["qwen3-coder:30b", 2]] }   # model per attempt (old factory setting)

[host]
yield_to_studio = true                 # no GPU work while ComfyUI (the Studio) has work queued or running
comfy_url = "http://127.0.0.1:8188"
# gpu_lease_dir = "<WORKDIR>"      # shared GPU lease with the Studio (plan G); off when absent

[discord]
enabled = false
token_env = "USINE_DISCORD_TOKEN"   # name of the environment variable holding the bot token
# token_file = "~/.claude/channels/discord/.env"   # or a .env file with DISCORD_BOT_TOKEN=...
# channel_id = "123456789012345678"                # a channel dedicated to Usine
# allowed_user_ids = ["123456789012345678"]

[models]                 # which local model plays which role for the built-in components
planner = "qwen3-coder:30b"
coder = "qwen3-coder:30b"
writer = "qwen3-coder:30b"


# [[projects]]
# id = "regnes"
# name = "Regnes"
# description = "Card game in JavaScript"
# root = "D:/work/regnes"
# mcp_servers = ["mcp.regnes"]
# [projects.settings]
# code_files = ["package.json", "src/*.js", "tests/*.js"]  # package.json: node needs "type": "module"
# test_command = ["node", "--test", "tests/regnes.test.js"]
# [projects.settings.repo]   # the old factory's ticket loop on this git repository (usine repo run regnes)
# dev_modeles = ["gpt-oss:20b", "qwen3-coder:30b"]
# harnais = "aider"           # or "claude" (Claude Code pointed at Ollama)
# aider = "<WORKDIR>/aider-venv/Scripts/aider.exe"
# branche_prefixe = "usine/"  # branches <prefix><ticket>, <prefix>integration, <prefix>dernier-vert
"""


def home_dir(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("USINE_HOME")
    return Path(env).expanduser().resolve() if env else (Path.home() / ".usine")


def load(home: str | Path | None = None) -> Settings:
    h = home_dir(home)
    raw: dict[str, Any] = {}
    f = h / "usine.toml"
    if f.exists():
        raw = tomllib.loads(f.read_text(encoding="utf-8-sig"))  # utf-8-sig: Notepad adds a BOM
    _apply_env(raw)

    def p(v: str | None, default: str) -> Path:
        q = Path(v or default).expanduser()
        return q if q.is_absolute() else (h / q)

    builtin = Path(__file__).parent / "components"
    dirs = [p(d, d) for d in raw.pop("components_dirs", ["components"])]
    return Settings(
        home=h,
        db_path=p(raw.pop("db_path", None), "usine.db"),
        artifacts_dir=p(raw.pop("artifacts_dir", None), "artifacts"),
        deliveries_dir=p(raw.pop("deliveries_dir", None), "deliveries"),
        components_dirs=[builtin, *dirs],
        **raw,
    )


def init_home(home: str | Path | None = None) -> Path:
    h = home_dir(home)
    (h / "components").mkdir(parents=True, exist_ok=True)
    (h / "artifacts").mkdir(exist_ok=True)
    f = h / "usine.toml"
    if not f.exists():
        f.write_text(DEFAULT_TOML, encoding="utf-8")
    return h


def _apply_env(raw: dict[str, Any]) -> None:
    for k, v in os.environ.items():
        if not k.startswith("USINE_") or "__" not in k:
            continue
        section, key = k[6:].lower().split("__", 1)
        raw.setdefault(section, {})[key] = _parse(v)


def _parse(v: str) -> Any:
    low = v.lower()
    if low in ("true", "false"):
        return low == "true"
    try:
        return int(v)
    except ValueError:
        try:
            return float(v)
        except ValueError:
            return v
