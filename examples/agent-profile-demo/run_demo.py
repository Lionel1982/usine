"""Deterministic EPIC-L demonstration on a temporary home.

This proves the evidence/status/versioning rules, not an LLM production. The mission
observations are synthetic fixtures shaped like observe_ticket() output. A real demonstration
must feed observations from actual isolated tickets and local models.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from usine import agent_profiles  # noqa: E402

AGENT = "agent_example"


def observation(ticket_id: str, *, method: str | None, success: bool = True) -> dict:
    return {
        "ticket_id": ticket_id, "title": f"Mission interactive {ticket_id}",
        "ticket_status": "done" if success else "failed",
        "criteria": [{"id": "crit_flow", "text": "Le parcours est jouable et vérifié", "status": "satisfied" if success else "unsatisfied", "required": True}],
        "criteria_all_satisfied": success, "review_blocks": [],
        "request_id": "req_" + ticket_id,
        "evidence_ids": ["art_" + ticket_id], "artifact_ids": ["art_" + ticket_id],
        "tasks": [{
            "id": "tsk_" + ticket_id, "title": "Assembler les scènes et l'énigme", "capability": "software.generate",
            "status": "succeeded" if success else "failed",
            "params": {"agent_id": AGENT, "agent_methods": [method] if method else [], "skills": []},
            "skills": [], "agent_methods": [method] if method else [],
        }],
    }


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="usine-agent-profile-demo-") as folder:
        home = Path(folder)
        p = agent_profiles.create_initial(
            home, AGENT, profession_id="example_game",
            title="Concepteur de jeux interactifs",
            mandate="Transformer une demande en jeu jouable, inspecté et livré",
            specialties=["interactive"],
            required_capabilities=["media.image", "software.generate", "software.verify", "deliver.package"],
        )
        print("1. Fiche initiale :", f"v{p['revision']}", p["status"], "— aucune méthode validée")
        observed = observation("mission-observation", method=None)
        agent_profiles.record_mission(home, AGENT, observed)
        print("2. Première mission réellement observée : aucun savoir-faire promu")
        p = agent_profiles.propose_from_observation(home, AGENT, observed)
        method_id = p["methods"][0]["method_id"]
        print("3. L'Usine dérive une hypothèse de la trace réussie :", f"v{p['revision']}", p["status"], method_id)
        for index, ticket in enumerate(("mission-formation-1", "mission-formation-2", "mission-confirmation"), 1):
            result = agent_profiles.record_mission(home, AGENT, observation(ticket, method=method_id))
            claim = result["profile"]["methods"][0]
            print(f"4.{index} {ticket} :", f"v{result['profile']['revision']}", claim["status"], f"({len(claim['evidence'])} preuves)")
        print("5. Contexte transmis au Planner :")
        print(agent_profiles.profile_brief(agent_profiles.load_profile(home, AGENT)))
        print("6. Historique append-only :", ", ".join(f"v{v['revision']}:{v['status']}" for v in agent_profiles.history(home, AGENT)))
        print("7. Retour arrière vers v5 (validated) :")
        rb = agent_profiles.rollback(home, AGENT, 5, by="owner", reason="démonstration")
        print(f"   v{rb['revision']} {rb['status']} — historique conservé : {len(agent_profiles.history(home, AGENT))} révisions")
        print(json.dumps(rb["change"], ensure_ascii=False))


if __name__ == "__main__":
    main()
