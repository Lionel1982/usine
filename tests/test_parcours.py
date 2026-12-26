import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from usine import parcours
from usine.app import build
from usine.config import load
from usine.contracts import (
    Artifact,
    CapabilitySpec,
    ComponentKind,
    ComponentManifest,
    ExecutionSpec,
    ResourceRequirements,
    Task,
    TaskStatus,
    Ticket,
    TicketStatus,
)
from usine.store import Store
from usine.web import Api, make_handler


def _hw(ram_mb=16000, gpu_mb=0, gpu_name=""):
    return {
        "os": "Windows 11", "python": "3.11.9", "cpu_count": 8, "ram_mb": ram_mb,
        "gpu_name": gpu_name, "gpu_vram_total_mb": gpu_mb, "gpu_vram_free_mb": gpu_mb,
        "disk_free_mb": 200_000, "cuda": bool(gpu_mb), "tools": {"git": True},
    }


def _manifest(cid, capabilities, *, gpu_mb=0, version="1"):
    return ComponentManifest(
        id=cid, name=cid, version=version, kind=ComponentKind.SCRIPT,
        capabilities=[CapabilitySpec(name=cap) for cap in capabilities],
        requirements=ResourceRequirements(gpu_vram_mb=gpu_mb),
        execution=ExecutionSpec(adapter="python", config={"callable": cid}),
    )


class _Availability:
    def __init__(self, ok, detail):
        self.ok, self.detail = ok, detail


class _Registry:
    def __init__(self, manifests, checks, disabled=()):
        self.components = {manifest.id: manifest for manifest in manifests}
        self.checks = checks
        self.disabled = set(disabled)
        self.checked_ids = []

    def is_enabled(self, cid):
        return cid not in self.disabled

    def availability(self, cid, force=False):
        self.checked_ids.append(cid)
        ok, detail = self.checks.get(cid, (True, "prêt"))
        return _Availability(ok, detail)


def _registry(*, brain=True, software=True, image_gpu_mb=8000, audio=False, image_ok=True):
    return _Registry(
        [
            _manifest("test.planner", ["plan.request"]),
            _manifest("test.software", ["software.generate"]),
            _manifest("test.image", ["media.image"], gpu_mb=image_gpu_mb),
            _manifest("test.audio", ["audio.sfx"]),
        ],
        {
            "test.planner": (brain, "planificateur prêt" if brain else "aucun modèle de langage local"),
            "test.software": (software, "python prêt" if software else "python absent"),
            "test.image": (image_ok, "ComfyUI prêt" if image_ok else "ComfyUI non démarré"),
            "test.audio": (audio, "moteur audio prêt" if audio else "moteur audio absent"),
        },
    )


@pytest.fixture
def store():
    value = Store(":memory:")
    yield value
    value.close()


def _scan(store, tmp_path, registry, hw=None):
    return parcours.scan(tmp_path, store, registry, hardware_profile=hw or _hw(gpu_mb=16000, gpu_name="GPU de test"))


def _produce(store, title, capabilities, *, artifact_name="result/output.txt"):
    ticket = Ticket(title=title, status=TicketStatus.DONE)
    store.put(ticket)
    for capability in capabilities:
        store.put(Task(ticket_id=ticket.id, title=title, capability=capability, status=TaskStatus.SUCCEEDED))
    store.put(Artifact(ticket_id=ticket.id, name=artifact_name, kind="file", path=artifact_name, size_bytes=12))
    return ticket


def test_before_scan_nothing_is_declared_ready(tmp_path, store):
    registry = _registry()
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=_hw(gpu_mb=16000))
    assert state["scan_required"] is True and state["inventory_checked_at"] is None
    assert all(domain["state"] == "non_verifie" for domain in state["domains"])
    assert state["next_action"] == {"kind": "scan", "label": "Analyser mon environnement"}
    assert state["first_result"] is None
    assert registry.checked_ids == []  # lire l'Accueil ne sonde pas les fournisseurs


def test_scan_verifies_real_providers_and_persists_a_signed_inventory(tmp_path, store):
    registry = _registry()
    state = _scan(store, tmp_path, registry)
    by_id = {domain["id"]: domain for domain in state["domains"]}
    assert state["scan_required"] is False and state["inventory_checked_at"]
    assert by_id["software"]["state"] == "disponible"
    assert by_id["software"]["provider"] == "test.software"
    assert by_id["software"]["starter"]["line"] == "code"
    assert by_id["images"]["state"] == "disponible"
    assert by_id["audio"]["state"] == "a_connecter"
    assert "moteur audio absent" in by_id["audio"]["reason"]
    assert by_id["documents"]["state"] == "a_decouvrir"
    assert state["brain"]["ready"] is True
    # L'analyse vérifie les fournisseurs des routes et du planificateur, pas tout le registre.
    assert sorted(registry.checked_ids) == ["test.audio", "test.image", "test.planner", "test.software"]
    # La signature est celle du registre ; ajouter un composant rend l'analyse à revérifier.
    registry.components["test.new"] = _manifest("test.new", ["media.image"])
    stale = parcours.get_state(tmp_path, store, registry, hardware_profile=_hw(gpu_mb=16000))
    assert stale["scan_required"] is True and stale["inventory_stale"] is True
    assert stale["inventory_previous_at"] == state["inventory_checked_at"]


def test_choice_pause_resume_and_next_action_are_grounded_in_availability(tmp_path, store):
    registry = _registry()
    _scan(store, tmp_path, registry)
    state = parcours.choose(tmp_path, store, registry, domain_id="software", hardware_profile=_hw(16000))
    assert state["chosen_domain"]["id"] == "software"
    assert state["next_action"]["kind"] == "start" and state["next_action"]["domain_id"] == "software"
    chapter3 = next(chapter for chapter in state["chapters"] if chapter["id"] == "premiere-realisation")
    assert next(step for step in chapter3["steps"] if step["id"] == "domain_ready")["state"] == "fait"
    assert next(chapter for chapter in state["chapters"] if chapter["id"] == "decouvrir")["status"] == "termine"

    paused = parcours.choose(tmp_path, store, registry, action="reporter", hardware_profile=_hw(16000))
    assert paused["deferred_at"]
    resumed = parcours.choose(tmp_path, store, registry, action="reprendre", hardware_profile=_hw(16000))
    assert resumed["deferred_at"] is None and resumed["chosen_domain"]["id"] == "software"

    # Choisir une piste non prête ne déclare pas une capacité : la prochaine action renvoie vers l'existant.
    audio = parcours.choose(tmp_path, store, registry, domain_id="audio", hardware_profile=_hw(16000))
    assert audio["chosen_domain"]["state"] == "a_connecter"
    assert audio["next_action"]["kind"] == "setup_capability"
    assert audio["next_action"]["href"] == "#/components"
    with pytest.raises(ValueError):
        parcours.choose(tmp_path, store, registry, domain_id="inventee")


def test_a_large_model_is_not_proposed_on_a_machine_that_cannot_run_it(tmp_path, store):
    registry = _registry(image_gpu_mb=12000)
    small = _hw(ram_mb=8000, gpu_mb=4000, gpu_name="Petite carte")
    state = _scan(store, tmp_path, registry, small)
    by_id = {domain["id"]: domain for domain in state["domains"]}
    assert by_id["images"]["state"] == "incompatible"
    assert "12000 Mo" in by_id["images"]["reason"] and "4000 Mo" in by_id["images"]["reason"]
    assert by_id["software"]["state"] == "disponible"  # aucune dépendance GPU déclarée
    assert state["next_action"]["kind"] == "choose"
    chosen = parcours.choose(tmp_path, store, registry, domain_id="images", hardware_profile=small)
    assert chosen["next_action"]["kind"] == "setup_capability"
    assert "Hors de portée" not in chosen["next_action"]["reason"]  # la carte explique le vrai motif


def test_without_a_planner_the_first_action_is_the_language_model_even_if_a_producer_is_ready(tmp_path, store):
    registry = _registry(brain=False)
    state = _scan(store, tmp_path, registry)
    assert state["brain"]["ready"] is False
    assert state["next_action"]["kind"] == "setup_brain" and state["next_action"]["href"] == "#/models"
    assert next(chapter for chapter in state["chapters"] if chapter["id"] == "cerveau")["status"] == "en_cours"
    # Une piste reste visible et honnête, mais aucune mission n'est présentée comme lançable.
    assert state["chosen_domain"] is None
    chosen = parcours.choose(tmp_path, store, registry, domain_id="software")
    assert chosen["next_action"]["kind"] == "setup_brain"


def test_an_existing_real_result_completes_the_first_mission_without_being_redone(tmp_path, store):
    registry = _registry()
    _scan(store, tmp_path, registry)
    ticket = Ticket(title="Premier document produit", status=TicketStatus.DONE)
    store.put(ticket)
    artifact = Artifact(ticket_id=ticket.id, name="result/page.html", kind="text", path="result/page.html", size_bytes=12)
    store.put(artifact)
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=_hw(16000))
    assert state["first_result"]["ticket_id"] == ticket.id
    assert state["first_result"]["artifact_name"] == "result/page.html"
    assert state["next_action"]["kind"] == "done"
    chapter3 = next(chapter for chapter in state["chapters"] if chapter["id"] == "premiere-realisation")
    assert chapter3["status"] == "termine"
    assert all(step["state"] == "fait" for step in chapter3["steps"])

    # Une pièce jointe ou un ticket encore actif ne constitue pas un premier résultat.
    other = Ticket(title="En cours", status=TicketStatus.ACTIVE)
    store.put(other)
    store.put(Artifact(ticket_id=other.id, name="result/partial.html", kind="text", path="result/partial.html", size_bytes=2))
    store.put(Artifact(ticket_id=ticket.id, name="inputs/source.pdf", kind="file", path="inputs/source.pdf", size_bytes=2))
    again = parcours.get_state(tmp_path, store, registry, hardware_profile=_hw(16000))
    assert again["first_result"]["ticket_id"] == ticket.id



def test_a_first_result_does_not_hide_the_unfinished_capability_scan(tmp_path, store):
    """26/12 (Atelier): with a real first result but no inventory scan, next_action was done and the Analyser button
    disappeared while chapter 1 still showed Verifier les capacites cles as a_faire."""
    registry = _registry()
    ticket = Ticket(title="Premier resultat", status=TicketStatus.DONE)
    store.put(ticket)
    store.put(Artifact(ticket_id=ticket.id, name="result/page.html", kind="text", path="result/page.html", size_bytes=12))
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=_hw(16000))
    assert state["scan_required"] is True and state["first_result"]["ticket_id"] == ticket.id
    assert state["next_action"]["kind"] == "scan"
    ch1 = next(c for c in state["chapters"] if c["id"] == "decouvrir")
    assert next(st for st in ch1["steps"] if st["id"] == "scan")["state"] == "a_faire"
    # Once the real scan is done, the result remains the acquired first realisation (next action done).
    after = parcours.scan(tmp_path, store, registry, hardware_profile=_hw(16000))
    assert after["scan_required"] is False and after["next_action"]["kind"] == "done"

def test_six_chapter_story_and_operational_usine_stage_stay_separate(tmp_path, store):
    registry = _registry()
    hw = _hw(gpu_mb=16000, gpu_name="GPU de test")
    _scan(store, tmp_path, registry, hw)
    parcours.choose(tmp_path, store, registry, domain_id="software", hardware_profile=hw)
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    chapters = {chapter["id"]: chapter for chapter in state["chapters"]}
    assert len(chapters) == 6
    assert all(chapters[key]["status"] == "a_venir" for key in ("approfondir", "explorer", "orchestrer"))
    assert chapters["explorer"]["optional"] is True and chapters["orchestrer"]["optional"] is True
    assert state["stage"]["number"] == 3 and state["stage"]["total"] == 7
    assert state["stage"]["ready_domains"] == 2 and state["stage"]["brain_ready"] is True
    assert state["progress"]["usine"]["ready_domains"] == 2
    assert state["progress"]["user"]["chapters_done"] == 2  # chapitres 1 et 2 : lire, choisir, cerveau prêt

    first = _produce(store, "Première image", ["media.image"], artifact_name="result/atelier.png")
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    assert state["result_count"] == 1 and state["domains_with_results"] == ["images"]
    assert {chapter["id"]: chapter["status"] for chapter in state["chapters"]}["approfondir"] == "en_cours"
    assert state["stage"]["number"] == 3 and state["stage"]["next"]["number"] == 4
    assert state["results"][0]["ticket_id"] == first.id

    _produce(store, "Deuxième image", ["media.image"], artifact_name="result/atelier-2.png")
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    chapters = {chapter["id"]: chapter for chapter in state["chapters"]}
    assert chapters["approfondir"]["status"] == "termine" and state["domain_results"]["images"] == 2
    assert next(item for item in state["achievements"] if item["id"] == "deux")["unlocked"] is True
    # Les résultats personnels changent les chapitres, jamais le stade opérationnel de l'Usine.
    assert state["stage"]["number"] == 3 and state["stage"]["next"]["value"] == 2

    _produce(store, "Un programme utile", ["software.generate"], artifact_name="result/programme.py")
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    chapters = {chapter["id"]: chapter for chapter in state["chapters"]}
    assert chapters["explorer"]["status"] == "termine" and state["stage"]["number"] == 3
    assert next(item for item in state["achievements"] if item["id"] == "polyvalent")["unlocked"] is True
    assert chapters["orchestrer"]["status"] == "en_cours"

    _produce(store, "Affiche et site", ["media.image", "software.generate"], artifact_name="result/livraison.zip")
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    chapters = {chapter["id"]: chapter for chapter in state["chapters"]}
    assert chapters["orchestrer"]["status"] == "termine" and state["stage"]["number"] == 3
    assert next(item for item in state["achievements"] if item["id"] == "orchestre")["unlocked"] is True
    assert state["story"]["chapters_done"] == 6


def test_usine_stage_moves_only_when_a_real_capability_becomes_operational(tmp_path, store):
    registry = _registry(audio=False)
    hw = _hw(gpu_mb=16000, gpu_name="GPU de test")
    _scan(store, tmp_path, registry, hw)
    parcours.choose(tmp_path, store, registry, domain_id="software", hardware_profile=hw)
    _produce(store, "Un résultat personnel", ["media.image"])
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    assert state["stage"]["number"] == 3  # software + images : deux familles réellement prêtes
    assert state["progress"]["user"]["chapters_done"] >= 3

    # Le moteur audio répond maintenant : une troisième famille opérationnelle ouvre le palier 4.
    registry.checks["test.audio"] = (True, "moteur audio prêt")
    state = _scan(store, tmp_path, registry, hw)
    assert state["stage"]["number"] == 4
    assert state["stage"]["ready_domains"] == 3
    assert state["stage"]["label"] == "Atelier polyvalent"
    assert state["progress"]["usine"]["operational_tools"] >= 3
    with_source = state["stage"]["note"]
    assert "ne dépend que des capacités" in with_source


def test_progress_buckets_stay_separate_and_clicks_or_results_never_move_the_atelier_stage(tmp_path, store):
    registry = _registry(audio=False)
    hw = _hw(gpu_mb=16000, gpu_name="GPU de test")
    before = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    assert set(before["progress"]) == {"user", "usine", "agents"}
    assert before["progress"]["agents"]["source"] == "/api/equipe"
    assert before["stage"]["number"] == 1 and before["stage"]["ready_domains"] == 0

    # Choix, pause et mission sont des gestes de l'utilisateur : aucun ne déclare une capacité opérationnelle.
    parcours.choose(tmp_path, store, registry, domain_id="software", hardware_profile=hw)
    parcours.choose(tmp_path, store, registry, action="reporter", hardware_profile=hw)
    parcours.quest_create(
        tmp_path, store, registry, title="Une image pour l’atelier", domain_id="images", hardware_profile=hw,
    )
    after_clicks = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    assert after_clicks["stage"]["number"] == 1
    assert after_clicks["progress"]["usine"] == before["progress"]["usine"]

    # Un résultat personnel change la progression utilisateur, jamais le stade opérationnel de l'Usine.
    _produce(store, "Image personnelle", ["media.image"], artifact_name="result/image.png")
    after_result = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    assert after_result["stage"]["number"] == 1
    assert after_result["progress"]["usine"] == before["progress"]["usine"]
    assert after_result["progress"]["user"]["chapters_done"] >= 1

    # Seul un inventaire signé de capacités et d'outils réellement opérationnels fait avancer l'Atelier.
    scanned = _scan(store, tmp_path, registry, hw)
    assert scanned["stage"]["number"] == 3
    assert scanned["progress"]["usine"]["ready_domains"] == 2
    assert scanned["progress"]["usine"]["operational_tools"] >= 2
    assert scanned["progress"]["usine"] != before["progress"]["usine"]


def test_personal_quests_only_progress_on_new_real_results_from_their_domain(tmp_path, store):
    registry = _registry()
    hw = _hw(gpu_mb=16000, gpu_name="GPU de test")
    _scan(store, tmp_path, registry, hw)
    state = parcours.quest_create(
        tmp_path, store, registry, title="Créer une image pour l’atelier", domain_id="images",
        target_results=1, hardware_profile=hw,
    )
    quest = next(item for item in state["quests"] if item["title"] == "Créer une image pour l’atelier")
    assert quest["status"] == "en_cours" and quest["progress"] == {"done": 0, "target": 1, "percent": 0}
    assert state["quest_summary"]["active"] == 1

    _produce(store, "Un programme qui ne répond pas à la mission", ["software.generate"])
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    quest = next(item for item in state["quests"] if item["id"] == quest["id"])
    assert quest["status"] == "en_cours" and quest["progress"]["done"] == 0

    image_ticket = _produce(store, "Affiche de l’atelier", ["media.image"], artifact_name="result/affiche.png")
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    quest = next(item for item in state["quests"] if item["id"] == quest["id"])
    assert quest["status"] == "terminee" and quest["progress"]["percent"] == 100
    assert quest["evidence"][0]["ticket_id"] == image_ticket.id

    state = parcours.quest_create(
        tmp_path, store, registry, title="Deux images supplémentaires", domain_id="images",
        target_results=2, hardware_profile=hw,
    )
    second = next(item for item in state["quests"] if item["title"] == "Deux images supplémentaires")
    assert second["progress"]["target"] == 2
    # Le résultat déjà présent avant l'ouverture de la mission ne compte pas.
    assert second["progress"]["done"] == 0
    _produce(store, "Variation 1", ["media.image"])
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    second = next(item for item in state["quests"] if item["id"] == second["id"])
    assert second["status"] == "en_cours" and second["progress"]["done"] == 1
    _produce(store, "Variation 2", ["media.image"])
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    second = next(item for item in state["quests"] if item["id"] == second["id"])
    assert second["status"] == "terminee" and second["progress"]["done"] == 2

    state = parcours.quest_action(tmp_path, store, registry, second["id"], "abandonner", hardware_profile=hw)
    assert next(item for item in state["quests"] if item["id"] == second["id"])["status"] == "abandonnee"
    state = parcours.quest_action(tmp_path, store, registry, second["id"], "reprendre", hardware_profile=hw)
    assert next(item for item in state["quests"] if item["id"] == second["id"])["status"] == "terminee"
    before = len(state["quests"])
    parcours.quest_create(
        tmp_path, store, registry, title="Deux images supplémentaires", domain_id="images",
        target_results=2, hardware_profile=hw,
    )
    assert len(parcours.get_state(tmp_path, store, registry, hardware_profile=hw)["quests"]) == before
    with pytest.raises(ValueError):
        parcours.quest_create(tmp_path, store, registry, title="", domain_id="images")
    with pytest.raises(ValueError):
        parcours.quest_action(tmp_path, store, registry, second["id"], "exploser", hardware_profile=hw)


def test_quest_suggestions_can_be_accepted_or_refused_and_never_require_a_provider_not_ready(tmp_path, store):
    registry = _registry()
    hw = _hw(gpu_mb=16000, gpu_name="GPU de test")
    _scan(store, tmp_path, registry, hw)
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    ids = {item["id"] for item in state["suggestions"]}
    assert {"sug_software", "sug_images"} <= ids
    assert "sug_audio" not in ids  # le moteur audio est « à connecter », pas prêt

    state = parcours.quest_suggestion_action(tmp_path, store, registry, "sug_images", "refuser", hardware_profile=hw)
    assert "sug_images" not in {item["id"] for item in state["suggestions"]}
    assert not any(quest["domain_id"] == "images" for quest in state["quests"])
    # Le refus est mémorisé : la suggestion ne revient pas à la lecture suivante.
    again = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    assert "sug_images" not in {item["id"] for item in again["suggestions"]}

    state = parcours.quest_suggestion_action(tmp_path, store, registry, "sug_software", "accepter", hardware_profile=hw)
    quest = next(item for item in state["quests"] if item["domain_id"] == "software")
    assert quest["source"] == "suggestion" and quest["status"] == "en_cours"
    assert "sug_software" not in {item["id"] for item in state["suggestions"]}
    _produce(store, "Programme proposé par la suggestion", ["software.generate"])
    state = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    assert next(item for item in state["quests"] if item["id"] == quest["id"])["status"] == "terminee"
    with pytest.raises(ValueError):
        parcours.quest_suggestion_action(tmp_path, store, registry, "sug_images", "accepter", hardware_profile=hw)


def _strings_of(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        out = []
        for key, item in value.items():
            out.extend(_strings_of(key))
            out.extend(_strings_of(item))
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            out.extend(_strings_of(item))
        return out
    return []


def _assert_howto(howto):
    assert isinstance(howto, dict)
    assert howto["steps"] and all(isinstance(step, str) and step.strip() for step in howto["steps"])
    primary = howto["primary"]
    assert primary["label"] and primary["kind"] in {"choose", "prefill", "open", "link"}
    assert isinstance(howto["validation"], str) and howto["validation"].strip()
    assert howto["current_step"] is None or isinstance(howto["current_step"], int)
    if howto["blocked"] is not None:
        assert howto["blocked"]["reason"].strip() and howto["blocked"]["unblock"].strip()
    for text in _strings_of(howto):
        assert "quete" not in text.lower() and "quête" not in text.lower()


def test_howto_is_present_on_chapters_quests_and_suggestions_and_chapter1_needs_a_real_choice(tmp_path, store):
    registry = _registry()
    hw = _hw(gpu_mb=16000, gpu_name="GPU de test")
    state = _scan(store, tmp_path, registry, hw)
    for chapter in state["chapters"]:
        _assert_howto(chapter["howto"])
    chapter1 = next(chapter for chapter in state["chapters"] if chapter["id"] == "decouvrir")
    assert chapter1["status"] == "en_cours"
    assert chapter1["howto"]["primary"]["kind"] == "choose"
    state = parcours.quest_create(
        tmp_path, store, registry, title="Une image pour l’atelier", domain_id="images",
        target_results=1, hardware_profile=hw,
    )
    assert state["quests"]
    for quest in state["quests"]:
        _assert_howto(quest["howto"])
    for suggestion in state["suggestions"]:
        _assert_howto(suggestion["howto"])
    assert all(suggestion["howto"]["primary"]["kind"] == "prefill" for suggestion in state["suggestions"])

    chosen = parcours.choose(tmp_path, store, registry, domain_id="software", hardware_profile=hw)
    chapter1 = next(chapter for chapter in chosen["chapters"] if chapter["id"] == "decouvrir")
    assert chapter1["status"] == "termine"
    chapter3 = next(chapter for chapter in chosen["chapters"] if chapter["id"] == "premiere-realisation")
    _assert_howto(chapter3["howto"])
    assert chapter3["howto"]["primary"]["kind"] == "prefill"
    assert chapter3["howto"]["primary"]["domain_id"] == "software"
    assert chapter3["howto"]["primary"]["prompt"]


def test_chapter1_stays_open_with_real_results_until_the_piste_is_really_chosen(tmp_path, store):
    registry = _registry()
    hw = _hw(gpu_mb=16000, gpu_name="GPU de test")
    _scan(store, tmp_path, registry, hw)
    _produce(store, "Résultat déjà acquis", ["media.image"])
    before_choice = parcours.get_state(tmp_path, store, registry, hardware_profile=hw)
    chapter1 = next(chapter for chapter in before_choice["chapters"] if chapter["id"] == "decouvrir")
    assert chapter1["status"] == "en_cours"
    assert chapter1["howto"]["primary"]["kind"] == "choose"
    for chapter in before_choice["chapters"]:
        _assert_howto(chapter["howto"])
    chosen = parcours.choose(tmp_path, store, registry, domain_id="software", hardware_profile=hw)
    chapter1 = next(chapter for chapter in chosen["chapters"] if chapter["id"] == "decouvrir")
    assert chapter1["status"] == "termine"
    assert chapter1["howto"]["primary"]["kind"] == "choose"


def test_howto_blocked_reason_comes_from_the_real_missing_provider(tmp_path, store):
    registry = _registry()
    hw = _hw(gpu_mb=16000, gpu_name="GPU de test")
    _scan(store, tmp_path, registry, hw)
    state = parcours.choose(tmp_path, store, registry, domain_id="audio", hardware_profile=hw)
    chapter3 = next(chapter for chapter in state["chapters"] if chapter["id"] == "premiere-realisation")
    blocked = chapter3["howto"]["blocked"]
    assert blocked is not None and "moteur audio absent" in blocked["reason"]
    assert blocked["href"] == "#/components" and blocked["unblock"]
    state = parcours.quest_create(
        tmp_path, store, registry, title="Un son pour l’atelier", domain_id="audio", hardware_profile=hw,
    )
    quest = next(item for item in state["quests"] if item["domain_id"] == "audio")
    assert quest["howto"]["blocked"] is not None
    assert "moteur audio absent" in quest["howto"]["blocked"]["reason"]


def test_ui_uses_the_existing_home_and_registers_the_new_script():
    static = Path(__file__).resolve().parent.parent / "src" / "usine" / "static"
    index = (static / "index.html").read_text(encoding="utf-8")
    ux = (static / "ux.js").read_text(encoding="utf-8")
    script = (static / "parcours.js").read_text(encoding="utf-8")
    assert '/static/parcours.js?v=' in index
    assert '/static/parcours.css?v=' in index
    assert '/static/aventure.css?v=' in index
    assert '/static/quartier.js?v=' in index and '/static/quartier.css?v=' in index
    assert 'region("parcours")' in ux and "D.parcours" in ux and "UsineParcours.html" in ux
    assert 'UsineQuartier.html' in ux and 'Quartier général' in ux
    assert "/api/parcours" in script and "data-parcours-action" in script and "data-composer" in script
    assert "data-av-quest-form" in script and "data-av-suggestion" in script and "parcoursView" in script
    app = (static / "app.js").read_text(encoding="utf-8")
    shell = (static / "shell.js").read_text(encoding="utf-8")
    assert '"/parcours": "parcours"' in app and 'spaces: ["accueil", "overview", "parcours"]' in shell


def test_web_routes_expose_state_scan_and_choose(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    calls = []
    monkeypatch.setattr(parcours, "get_state", lambda *a, **k: {"ok": "state", "calls": calls})
    monkeypatch.setattr(parcours, "scan", lambda *a, **k: {"ok": "scan", "calls": calls.append("scan") or calls})
    monkeypatch.setattr(parcours, "choose", lambda *a, **k: {"ok": "choose", "domain_id": k.get("domain_id"), "action": k.get("action")})
    monkeypatch.setattr(parcours, "quest_create", lambda *a, **k: {
        "ok": "quest-create", "title": k.get("title"), "domain_id": k.get("domain_id"), "target_results": k.get("target_results"),
    })
    monkeypatch.setattr(parcours, "quest_action", lambda *a, **k: {"ok": "quest-action", "quest_id": a[3], "action": a[4]})
    monkeypatch.setattr(parcours, "quest_suggestion_action", lambda *a, **k: {
        "ok": "suggestion", "suggestion_id": a[3], "action": a[4],
    })
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(u)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(path, body=None):
        request = urllib.request.Request(
            base + path, data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            return json.loads(response.read())

    try:
        assert call("/api/parcours")["ok"] == "state"
        assert call("/api/parcours/analyser", {})["ok"] == "scan"
        chosen = call("/api/parcours/choisir", {"domain_id": "software"})
        assert chosen["ok"] == "choose" and chosen["domain_id"] == "software"
        paused = call("/api/parcours/choisir", {"action": "reporter"})
        assert paused["action"] == "reporter"
        created = call("/api/parcours/quetes", {"title": "Ma mission", "domain_id": "software", "target_results": 2})
        assert created["ok"] == "quest-create" and created["title"] == "Ma mission" and created["target_results"] == 2
        acted = call("/api/parcours/quetes/qst_abcdef0123", {"action": "abandonner"})
        assert acted["ok"] == "quest-action" and acted["quest_id"] == "qst_abcdef0123"
        suggestion = call("/api/parcours/suggestions/sug_software", {"action": "refuser"})
        assert suggestion["ok"] == "suggestion" and suggestion["suggestion_id"] == "sug_software"
    finally:
        server.shutdown()
        u.close()

def test_search_domain_skills_explains_a_missing_documents_capability(monkeypatch, tmp_path):
    """The Atelier can research a missing route without installing it: chosen package, licence, install method and can_add."""
    from types import SimpleNamespace

    from usine import parcours, techresearch

    candidate = SimpleNamespace(
        id="pypi:markdown-it-py", name="markdown-it-py", kind="pypi", url="https://pypi.org/project/markdown-it-py/",
        summary="Python port of markdown-it.", version="4.4.0", license_raw="MIT",
        license={"category": "permissive", "verified": True}, score=0.95, viable=True,
        install={"method": "pip", "spec": "markdown-it-py"}, rejected=[],
    )

    def fake_run(query, **kwargs):
        return SimpleNamespace(query=query, chosen=candidate.id, candidates=[candidate], rationale="MIT, pip, testable",
                               path=str(tmp_path / "research.json"))

    monkeypatch.setattr(techresearch, "run", fake_run)
    domain = {"id": "documents", "title": "Un document ou un fichier utile",
              "routes": [{"capability": "text.markdown_to_html", "title": "Markdown to HTML", "state": "a_decouvrir",
                          "reason": "aucun outil enregistre pour cette capacite."}]}
    out = parcours.search_domain_skills(tmp_path, domain)
    one = out["results"][0]
    assert out["domain_id"] == "documents" and one["capability"] == "text.markdown_to_html"
    assert one["can_add"] is True and one["chosen"]["name"] == "markdown-it-py"
    assert one["chosen"]["license"] == "MIT" and one["chosen"]["license_verified"] is True
    assert one["chosen"]["install_method"] == "pip" and "MIT, pip, testable" in one["rationale"]

