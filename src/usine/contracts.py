"""Core contracts of the platform.

Vocabulary (one word, one meaning):

- Request   : free-form expression of a need ("I want a new card series for Regnes").
- Ticket    : a global goal derived from a request. It evolves (spec, unknowns, plan revisions).
- Task      : one executable operation inside a ticket, node of a dynamic dependency graph.
- Run       : one concrete attempt of a task by one component.
- Artifact  : a versioned result produced by a run (file, text, image, audio, patch...).
- Component : anything able to execute a capability (model, agent, app, workflow, MCP server,
              service, script). Described by a manifest; executed through an adapter.
- Decision  : a question that only a human can answer. It blocks only the tasks that need it.
- Event     : append-only record of everything that happens. Shared by the web dashboard and Discord.

All contracts are plain Pydantic models, serialisable to JSON, with no behaviour beyond validation.
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# --------------------------------------------------------------------------- ids and time

_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"  # Crockford base32, lower case


def new_id(prefix: str) -> str:
    """Sortable unique id: <prefix>_<10 chars of time><8 random chars>."""
    ms = int(time.time() * 1000)
    t = ""
    for _ in range(10):
        t = _ALPHABET[ms & 31] + t
        ms >>= 5
    r = "".join(_ALPHABET[b & 31] for b in os.urandom(8))
    return f"{prefix}_{t}{r}"


def now() -> datetime:
    return datetime.now(UTC)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, use_enum_values=False)


# --------------------------------------------------------------------------- statuses


class RequestStatus(StrEnum):
    NEW = "new"
    ANALYZING = "analyzing"
    PLANNED = "planned"  # at least one ticket exists
    CLOSED = "closed"
    CANCELLED = "cancelled"


class TicketStatus(StrEnum):
    DRAFT = "draft"  # spec being written, not executable yet
    ACTIVE = "active"
    PAUSED = "paused"  # suspended by a human, nothing new starts
    WAITING_DECISION = "waiting_decision"  # nothing can progress until a human answers
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"  # a person cancelled a step and nothing else can move: not a failure, resumable


class TaskStatus(StrEnum):
    PENDING = "pending"  # dependencies not satisfied yet
    READY = "ready"  # can start as soon as a component and resources are available
    RUNNING = "running"
    WAITING_DECISION = "waiting_decision"
    SUCCEEDED = "succeeded"
    FAILED = "failed"  # attempts exhausted
    BLOCKED = "blocked"  # a dependency failed or was cancelled
    CANCELLED = "cancelled"


TASK_FINAL = frozenset({TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED})


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    INTERRUPTED = "interrupted"  # process died; does not count against the task budget
    NEEDS_DECISION = "needs_decision"  # the component stopped to ask a human; not counted either
    CANCELLED = "cancelled"


class DecisionStatus(StrEnum):
    OPEN = "open"
    ANSWERED = "answered"
    WITHDRAWN = "withdrawn"


class PermissionLevel(StrEnum):
    """Same three levels as the current factory: green runs alone, orange is logged and
    reviewable, red needs a human decision before each run."""

    GREEN = "green"
    ORANGE = "orange"
    RED = "red"


class ComponentKind(StrEnum):
    MODEL = "model"
    AGENT = "agent"
    APP = "app"
    WORKFLOW = "workflow"
    MCP_SERVER = "mcp_server"
    SERVICE = "service"
    SCRIPT = "script"


# --------------------------------------------------------------------------- resources


class ResourceRequirements(Contract):
    """What a task or a component needs while it runs. Units are explicit in the names."""

    gpu_vram_mb: int = Field(default=0, ge=0)
    cpu_slots: int = Field(default=1, ge=0)
    exclusive: list[str] = []  # named locks, e.g. "comfyui", "repo:creation-studio"
    network: bool = False

    def merge(self, other: ResourceRequirements) -> ResourceRequirements:
        return ResourceRequirements(
            gpu_vram_mb=max(self.gpu_vram_mb, other.gpu_vram_mb),
            cpu_slots=max(self.cpu_slots, other.cpu_slots),
            exclusive=sorted(set(self.exclusive) | set(other.exclusive)),
            network=self.network or other.network,
        )


# --------------------------------------------------------------------------- request / ticket


class Request(Contract):
    id: str = Field(default_factory=lambda: new_id("req"))
    text: str = Field(min_length=1)
    project_id: str | None = None
    author: str = "human"
    source: Literal["web", "discord", "cli", "api"] = "cli"
    attachments: list[str] = []
    status: RequestStatus = RequestStatus.NEW
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)


MAX_TICKET_DEPTH = 3  # hard limit of the ticket hierarchy (root = 0)


class Ticket(Contract):
    id: str = Field(default_factory=lambda: new_id("tkt"))
    request_id: str | None = None
    project_id: str | None = None
    title: str = Field(min_length=1)
    goal: str = ""
    spec: str = ""  # markdown, rewritten as the ticket evolves
    unknowns: list[str] = []  # open questions identified while specifying
    acceptance: list[str] = []  # measurable criteria for "done"
    status: TicketStatus = TicketStatus.DRAFT
    priority: int = Field(default=5, ge=0, le=9)  # 0 = most urgent
    flow: Literal["app_live", "app_code", "project", "factory"] = "project"  # usine/flows.py
    kind: Literal["", "bug", "modification", "nouveaute"] = ""  # 17/12: the nature of the request, picked by the user
    revision: int = Field(default=1, ge=1)  # bumped on every spec or plan change
    origin: str = ""  # id of the external item this ticket was imported from (backlog id, e.g. "E138"); indexed
    # Master backlog metadata. These fields deliberately live on the existing ticket
    # contract so planning, execution and the backlog use one source of truth.
    epic_id: str | None = None  # stable master-backlog epic identifier, e.g. "EPIC-A"
    external_source: str = ""  # originating system or URL, when the ticket was imported
    evidence: list[str] = []  # artifact/event identifiers proving progress or completion
    decision_history: list[dict[str, Any]] = []  # append-only quality/planning decisions
    # hierarchy (docs/spec-ticket-hierarchy-and-decompose.md, section 3.1)
    parent_id: str | None = None  # ticket that created this one; indexed
    depends_on_tickets: list[str] = []  # sibling tickets that must be DONE before this one starts
    depth: int = Field(default=0, ge=0, le=MAX_TICKET_DEPTH)  # distance from the root ticket
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)

    @field_validator("depends_on_tickets")
    @classmethod
    def _no_duplicate_ticket_dependency(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("duplicate ticket dependency")
        return v

    @model_validator(mode="after")
    def _no_self_reference(self) -> Ticket:
        if self.id in self.depends_on_tickets:
            raise ValueError("a ticket cannot depend on itself")
        if self.parent_id is not None and self.parent_id == self.id:
            raise ValueError("a ticket cannot be its own parent")
        return self


# --------------------------------------------------------------------------- task / run


class InputRef(Contract):
    """Late-bound input: resolved when the task starts, from the outputs of another task."""

    from_task: str
    key: str | None = None  # None = the whole outputs dict


class Task(Contract):
    id: str = Field(default_factory=lambda: new_id("tsk"))
    ticket_id: str
    title: str = Field(min_length=1)
    capability: str = Field(pattern=r"^[a-z0-9_]+(\.[a-z0-9_]+)*$")  # e.g. "text.generate", "image.generate"
    inputs: dict[str, Any] = {}  # values may be InputRef dicts {"from_task": ..., "key": ...}
    params: dict[str, Any] = {}
    # Executable contract chosen by the planner for this edge in the production graph.
    # Shape: {inputs: {required: [...]}, outputs: {required: [...]}, quality: {...}}.
    # It is deliberately on the task: the same capability may be used in different chains.
    contract: dict[str, Any] = {}
    # Hierarchical planning metadata (optional for legacy recipes/tasks).
    subgoal_id: str = ""
    justification: str = ""
    criterion_ids: list[str] = []
    success_criteria: list[str] = []
    expected_outputs: list[str] = []
    evidence: list[str] = []
    depends_on: list[str] = []
    status: TaskStatus = TaskStatus.PENDING
    status_reason: str = ""
    priority: int = Field(default=5, ge=0, le=9)
    requirements: ResourceRequirements = Field(default_factory=ResourceRequirements)
    component_hint: str | None = None  # preferred component id, if any
    excluded_components: list[str] = []  # components already tried and failed
    max_attempts: int = Field(default=3, ge=1)
    attempts: int = Field(default=0, ge=0)
    outputs: dict[str, Any] = {}
    artifact_ids: list[str] = []
    created_by: str = "planner"  # "planner", "human", "task:<id>"
    origin_task_id: str | None = None  # the step that created this one (decomposer, planner, repair); None = top level
    # Chronology/traceability: 0/1 = original plan, >1 = later meta-planner improvement wave.
    # proposal_id links an improvement production task to the Judge's arbitrated proposal.
    wave: int = 0
    proposal_id: str = ""
    delivery_version: int | None = None
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)

    @field_validator("depends_on")
    @classmethod
    def _no_self_duplicates(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("duplicate dependency")
        return v

    @model_validator(mode="after")
    def _no_self_dependency(self) -> Task:
        if self.id in self.depends_on:
            raise ValueError("a task cannot depend on itself")
        return self


class Run(Contract):
    id: str = Field(default_factory=lambda: new_id("run"))
    task_id: str
    ticket_id: str
    component_id: str
    component_version: str = ""
    model: str = ""  # model actually selected for this attempt (e.g. local LLM name)
    loaded_skills: list[str] = []  # approved skills actually loaded into a prompt during this attempt
    input_artifacts: list[dict[str, Any]] = []  # typed snapshot of artifacts this attempt consumed
    execution_kind: str = ""  # script, agent, service, planner; copied from the manifest
    selection_reason: str = ""  # why this component was chosen: shown in the dashboard
    status: RunStatus = RunStatus.RUNNING
    started_at: datetime = Field(default_factory=now)
    ended_at: datetime | None = None
    error: str = ""
    metrics: dict[str, float] = {}  # duration_s, tokens, vram_peak_mb...
    artifact_ids: list[str] = []
    log_tail: str = ""


# --------------------------------------------------------------------------- artifacts


class Artifact(Contract):
    id: str = Field(default_factory=lambda: new_id("art"))
    ticket_id: str | None = None
    task_id: str | None = None
    run_id: str | None = None
    name: str = Field(min_length=1)  # logical name, stable across versions ("cards.json")
    kind: Literal["text", "json", "image", "audio", "video", "code_patch", "file", "dataset", "report"] = "file"
    path: str = ""  # relative to the artifact store root
    mime: str = "application/octet-stream"
    sha256: str = ""
    size_bytes: int = 0
    version: int = Field(default=1, ge=1)
    previous_id: str | None = None
    metadata: dict[str, Any] = {}
    created_at: datetime = Field(default_factory=now)


# --------------------------------------------------------------------------- decisions


class DecisionOption(Contract):
    label: str = Field(min_length=1)
    consequence: str = ""


class Decision(Contract):
    id: str = Field(default_factory=lambda: new_id("dec"))
    ticket_id: str
    task_id: str | None = None
    question: str = Field(min_length=3)
    options: list[DecisionOption] = Field(min_length=2)
    recommended: int | None = None
    status: DecisionStatus = DecisionStatus.OPEN
    answer: int | None = None
    answer_text: str = ""
    answered_by: str = ""
    created_at: datetime = Field(default_factory=now)
    answered_at: datetime | None = None

    @model_validator(mode="after")
    def _indexes(self) -> Decision:
        for idx in (self.recommended, self.answer):
            if idx is not None and not 0 <= idx < len(self.options):
                raise ValueError("option index out of range")
        return self


# --------------------------------------------------------------------------- components


class CapabilitySpec(Contract):
    name: str = Field(pattern=r"^[a-z0-9_]+(\.[a-z0-9_]+)*$")
    description: str = ""
    inputs: dict[str, Any] = {}  # JSON schema (properties) of accepted inputs
    outputs: dict[str, Any] = {}  # JSON schema (properties) of produced outputs
    handles: list[str] = []  # defect kinds this capability can correct locally
    quality: float = Field(default=0.5, ge=0, le=1)  # declared prior, replaced by observed stats
    dependencies: list[str] = []  # capabilities/inputs that must be available before planning it
    constraints: list[str] = []  # known limits, costs or safety conditions


class ExecutionSpec(Contract):
    adapter: str = Field(min_length=1)  # "ollama", "python", "subprocess", "mcp", "http", "comfyui"...
    config: dict[str, Any] = {}
    timeout_s: int = Field(default=1800, ge=1)


class ComponentManifest(Contract):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.:/-]*$")
    name: str = ""
    version: str = "0"
    kind: ComponentKind
    description: str = ""
    capabilities: list[CapabilitySpec] = Field(min_length=1)
    requirements: ResourceRequirements = Field(default_factory=ResourceRequirements)
    dependencies: list[str] = []  # other component ids, or system requirements ("ollama", "node")
    execution: ExecutionSpec
    permission: PermissionLevel = PermissionLevel.GREEN
    scopes: list[str] = []  # what it may touch: "fs:read:<project>", "fs:write:<artifacts>", "net"
    platforms: list[str] = []  # empty = any; else "windows", "linux", "darwin"
    # "checkpoint": an interrupted run goes on from what is already done; "restart": the step is made again from its start
    resume: Literal["restart", "checkpoint"] = "restart"
    enabled: bool = True
    tags: list[str] = []


class ComponentStats(Contract):
    """Observed performance per (component, capability). Filled from runs, never declared."""

    component_id: str
    capability: str
    runs: int = 0
    successes: int = 0
    failures: int = 0
    total_duration_s: float = 0.0
    quality_total: float = 0.0
    quality_samples: int = 0
    last_parameters: dict[str, Any] = {}
    last_error: str = ""
    last_run_at: datetime | None = None

    @property
    def success_rate(self) -> float:
        return self.successes / self.runs if self.runs else 0.0

    @property
    def observed_quality(self) -> float | None:
        return self.quality_total / self.quality_samples if self.quality_samples else None


# --------------------------------------------------------------------------- projects


class ProjectContract(Contract):
    """What a connected application promises to the factory (docs/spec-application-contract.md).

    Defaults are chosen so that an empty contract is valid; a project without any contract block is
    'unmanaged' (today's behaviour). `kind` selects a capability family (usine/contracts_data/*.toml).
    """

    kind: str = ""  # "" = no family
    required: list[str] = []  # capability names; empty = family default
    optional: list[str] = []
    health_check: str = ""  # capability name; empty = family default
    root_probe: bool = True  # the server must report (project.info) the folder it reads


class Project(Contract):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    name: str
    description: str = ""
    root: str = ""  # path on this machine, set by configuration, never in code
    mcp_servers: list[str] = []  # component ids of MCP servers giving context on this project
    tags: list[str] = []
    settings: dict[str, Any] = {}  # free-form project facts used by recipes ("{project:code_files}")
    contract: ProjectContract | None = None  # None = unmanaged (not checked)


# --------------------------------------------------------------------------- events


class Event(Contract):
    id: int | None = None  # assigned by the store (monotonic)
    prev_hash: str = ""  # SHA-256 of the previous chained event ('' before the chain starts / legacy events)
    hash: str = ""  # SHA-256 audit chain link (Directive 8): tamper-evident append-only trail
    ts: datetime = Field(default_factory=now)
    type: str = Field(pattern=r"^[a-z_]+(\.[a-z_]+)+$")  # "task.status", "decision.opened", "message.posted"
    source: str = "engine"  # "engine", "web", "discord", "cli", "component:<id>"
    request_id: str | None = None
    ticket_id: str | None = None
    task_id: str | None = None
    run_id: str | None = None
    decision_id: str | None = None
    project_id: str | None = None
    summary: str = ""  # one human-readable line
    data: dict[str, Any] = {}
