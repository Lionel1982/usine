"""PRIO-EPIC-L-001 / LAB-001 bridge: refresh evidence of an observed mission after ledger repair."""

from __future__ import annotations

from usine import agent_profiles


def _obs(ticket_id: str, *, success: bool):
    return {
        "ticket_id": ticket_id, "title": "Mission observée", "ticket_status": "done",
        "criteria": [
            {"id": "crit_01", "text": "Le résultat principal", "status": "satisfied" if success else "unsatisfied", "required": True},
            {"id": "crit_02", "text": "Le contrôle secondaire", "status": "satisfied" if success else "unsatisfied", "required": True},
        ],
        "criteria_all_satisfied": success, "review_blocks": [] if success else [{"text": "défaut retenu"}],
        "tasks": [], "gaps": [] if success else ["review_block:défaut"],
    }


def test_refresh_mission_replaces_stale_evidence_without_adding_a_mission(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_orchestrateur", profession_id="orchestrateur",
                                 title="Orchestrateur", mandate="Orchestrer une production")
    first = agent_profiles.record_mission(tmp_path, "agent_orchestrateur", _obs("tkt_1", success=True))
    old_count = len(first["profile"]["missions"])
    refreshed = agent_profiles.refresh_mission(tmp_path, "agent_orchestrateur", _obs("tkt_1", success=False))
    assert refreshed is not None and refreshed["revision"] >= 3
    assert len(refreshed["missions"]) == old_count
    mission = refreshed["missions"][0]
    assert mission["success"] is False and mission["criteria_satisfied"] == 0 and mission["criteria_total"] == 2
    assert mission["review_blocks"] == 1 and mission["evidence_refreshed"] is True
    assert refreshed["change"]["kind"] == "mission_evidence_refreshed"
    assert refreshed["methods"] == []  # refresh never promotes mastery
