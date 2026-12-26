"""Ticket contracts (P0, the owner's spec of 11/12): a ticket is an executable contract checked by Pydantic.

Port of the old factory's contrats.py. Ticket keys stay in French (id, titre, statut, spec, fichiers, controles...)
so the old tickets.json loads unchanged; validation messages are verbatim.

  objective = titre + spec; scope = fichiers (allowed) + FORBIDDEN (never); measurable acceptance = at least one test
  in the checks; verification = the checks; constraints = the factory budget.
The model may choose how to work, it cannot redefine success: an OPEN ticket without a test or a scope is not launched.
Closed tickets (fait, abandonne...) keep their old fields: only the shape is checked.

Old names: erreurs -> errors, contrat -> contract, INTERDITS -> FORBIDDEN, STATUTS -> STATUSES, OUVERTS -> OPEN,
LOCAUX (computed from the studio root at import) -> the ``local`` argument.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from . import permissions as PE

TEST_RE = re.compile(r"((?:[\w-]+/)*tests/[\w.-]+\.mjs|projets/[\w/-]+/test_\w+\.py)")
STATUSES = ("a_faire", "en_cours", "bloque", "a_valider", "fait", "abandonne", "decoupe")
OPEN = ("a_faire", "en_cours", "bloque")
FORBIDDEN = [
    "agents/**",
    "data/**",
    ".git/**",
    "node_modules/**",
    "package.json",
    "package-lock.json",
    "**/.env*",
    "**/*secret*",
    "**/*.key",
    "**/*.pem",
]


class Check(BaseModel):
    model_config = ConfigDict(extra="allow")
    cmd: str = Field(min_length=1)
    gpu: bool = False
    delai: int | None = None
    hors_suite: bool = False


class Ticket(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str = Field(pattern=r"^[A-Z]+\d+$")
    titre: str = Field(min_length=3)
    statut: Literal[STATUSES]  # type: ignore[valid-type]
    spec: str = ""
    fichiers: list[str] = []
    controles: list[str | Check] = []
    priorite: int = 5
    essais: int = Field(default=0, ge=0)
    apres: list[str] = []

    @field_validator("fichiers")
    @classmethod
    def relative_paths(cls, files):
        for f in files:
            if not f or f.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", f) or ".." in f.replace("\\", "/").split("/"):
                raise ValueError(f"chemin hors du dépôt : {f!r}")
        return files

    @model_validator(mode="after")
    def open_ticket_contract(self, info):
        if self.statut not in OPEN:
            return self
        ctx = getattr(info, "context", None) or {}
        test_re = ctx.get("test_re") or TEST_RE
        pb = []
        if not self.fichiers:
            pb.append("périmètre vide : aucun fichier autorisé")
        cmds = [c if isinstance(c, str) else c.cmd for c in self.controles]
        if not any(test_re.search(c) for c in cmds):
            pb.append("aucun critère d'acceptation mesurable : aucun test dans les contrôles")
        if len(self.spec.strip()) < 20:
            pb.append("objectif trop vague : spec de moins de 20 caractères")
        pb += PE.refusals(cmds, ctx.get("rules"), ctx.get("local") or ())  # P3: a red check, or orange without a rule, does not start
        if pb:
            raise ValueError(" ; ".join(pb))
        return self


def errors(t: dict, rules=None, local=(), test_re: re.Pattern | None = None) -> list[str]:
    """[] when the ticket honours its contract, otherwise the problems in plain words.
    rules = preset orange rules (old conf "permissions_orange"); local = tools in node_modules/.bin."""
    try:
        Ticket.model_validate(
            {k: v for k, v in t.items() if not k.startswith("_")}, context={"rules": rules, "local": set(local), "test_re": test_re}
        )
        return []
    except ValidationError as e:
        return [
            (".".join(str(x) for x in er["loc"]) + " : " if er["loc"] else "") + er["msg"].replace("Value error, ", "") for er in e.errors()
        ]


def contract(t: dict, conf: dict | None = None, local=(), test_re: re.Pattern | None = None) -> dict:
    """ "Task contract" view of a ticket (for the developer brief and the proof report)."""
    conf = conf or {}
    test_re = test_re or TEST_RE
    cmds = [c if isinstance(c, str) else c.get("cmd", "") for c in t.get("controles", [])]
    return {
        "id": t.get("id"),
        "objectif": t.get("titre"),
        "description": t.get("spec", ""),
        "perimetre": {"autorises": list(t.get("fichiers", [])), "interdits": FORBIDDEN},
        "acceptation": [m.group(1) for c in cmds for m in [test_re.search(c)] if m],
        "verification": cmds,
        "permissions": [PE.level(c, conf.get("permissions_orange"), local)[0] for c in cmds],
        "contraintes": {"essais_max": conf.get("max_essais", 6), "minutes_max": conf.get("budget_min", 45), "reseau": False},
        "livraison": {"tests_obligatoires": True, "diff_git_obligatoire": True, "rapport_obligatoire": True},
    }
