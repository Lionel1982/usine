"""A small cross-domain corpus that exposes decomposition defects before any costly run.

The fixtures are hand-written probes, not a benchmark or a claim that every production line is
available. They exercise the Planner's planning contract on five representative requests.
"""

from __future__ import annotations

from copy import deepcopy

from usine import planning, product


def _c(cid, text, verification="preuve d'exécution ou capture"):
    return {"criterion_id": cid, "text": text, "kind": "functional", "required": True, "verification": verification}


def _sg(sid, title, criteria, why, success, evidence, depends_on=()):
    return {"subgoal_id": sid, "title": title, "objective": title, "justification": why, "criterion_ids": criteria,
            "depends_on": list(depends_on), "success_criteria": [success], "evidence": [evidence]}


def _t(key, title, capability, sid, criteria, why, success, output, evidence, depends_on=()):
    return {"key": key, "title": title, "capability": capability, "subgoal_id": sid, "criterion_ids": criteria,
            "justification": why, "success_criteria": [success], "expected_outputs": [output], "evidence": [evidence],
            "depends_on": list(depends_on)}


def _domain(name, request, criteria, subgoals, tasks, catalogue):
    raw = {"intent": request, "domain": name, "success_criteria": [c["text"] for c in criteria], "criteria": criteria}
    bp = product.normalise_blueprint(raw, request, "tkt_corpus_" + name)
    return {"name": name, "request": request, "blueprint": bp, "catalogue": {k: {} for k in catalogue},
            "subgoals": subgoals, "tasks": tasks}


CORPUS = [
    _domain(
        "point_click",
        "Jeu interactive : trois scènes, objets examinables, inventaire, énigme et condition de résolution.",
        [
            _c("crit_flow", "Trois scènes sont reliées par des transitions jouables"),
            _c("crit_objects", "Les objets examinables et interactifs de chaque scène sont présents"),
            _c("crit_inventory", "La collecte remplit l'inventaire et l'énigme se résout avec les objets requis"),
            _c("crit_resolution", "La résolution termine la partie et le redémarrage repart proprement"),
        ],
        [
            _sg("sg_world", "Construire un monde explorable et ses objets", ["crit_flow", "crit_objects"], "Il faut un espace de jeu avant de pouvoir interagir", "Les trois scènes et leurs objets sont inspectables", "captures et parcours navigateur"),
            _sg("sg_rules", "Implémenter l'inventaire, l'énigme et la résolution", ["crit_inventory", "crit_resolution"], "L'exploration seule ne satisfait pas la demande", "Le parcours complet résout l'énigme et redémarre", "test navigateur du début à la fin", ["sg_world"]),
        ],
        [
            _t("assets", "Produire les sprites des scènes et des objets examinables", "media.image", "sg_world", ["crit_objects"], "Les interactions et examens ont besoin de visuels identifiables", "chaque objet interactif a un sprite et une description", "assets des objets et scènes", "inspection visuelle"),
            _t("scenes", "Écrire les scènes, déplacements, transitions et examens d'objets", "software.generate", "sg_world", ["crit_flow", "crit_objects"], "Cette étape livre l'exploration et les interactions de base", "le joueur visite les trois scènes et examine les objets", "jeu navigable", "parcours navigateur", ["assets"]),
            _t("inventory", "Implémenter la collecte, l'inventaire et la résolution de l'énigme", "software.generate", "sg_rules", ["crit_inventory", "crit_resolution"], "La demande exige une progression par collecte et une fin", "les objets requis résolvent l'énigme puis la partie redémarre", "règles du jeu et parcours de résolution", "partie complète jouée dans le navigateur", ["scenes"]),
            _t("browser_check", "Vérifier le parcours interactive complet dans le navigateur", "software.verify", "sg_rules", ["crit_flow", "crit_objects", "crit_inventory", "crit_resolution"], "Les critères ne sont pas prouvés par une simple compilation", "le parcours automatisé couvre les trois scènes et la résolution", "rapport de vérification navigateur", "journal du parcours et captures", ["inventory"]),
        ],
        ["media.image", "software.generate", "software.verify", "software.test", "deliver.package"],
    ),
    _domain(
        "blender_environment",
        "Environnement 3D Blender avec plusieurs objets, matériaux et éclairages, export GLB et rendus.",
        [
            _c("crit_scene", "La scène contient tous les objets demandés aux positions et échelles prévues"),
            _c("crit_materials", "Chaque objet possède les matériaux et couleurs demandés"),
            _c("crit_lighting", "L'éclairage produit les trois vues demandées, identifiables et éclatées"),
            _c("crit_export", "Le GLB et les rendus sont exportés et rechargeables"),
        ],
        [
            _sg("sg_build", "Construire et éclairer la scène Blender", ["crit_scene", "crit_materials", "crit_lighting"], "Les objets et leur apparence sont la matière du livrable", "la scène s'ouvre avec tous les objets et l'éclairage demandé", "inspection de la scène et captures"),
            _sg("sg_render", "Exporter la scène et ses rendus", ["crit_lighting", "crit_export"], "Un modèle non exporté ne peut pas être réutilisé", "le GLB et les rendus se rechargent", "fichiers exportés inspectés", ["sg_build"]),
        ],
        [
            _t("build_scene", "Créer les objets et la scène dans Blender avec leurs transformations", "mcp.blender", "sg_build", ["crit_scene"], "Les objets demandés doivent exister avant tout rendu", "tous les objets sont présents aux positions prévues", "scène Blender", "rapport scène et captures", []),
            _t("materials", "Préparer les matériaux, couleurs et l'éclairage de la scène", "mcp.blender", "sg_build", ["crit_materials", "crit_lighting"], "Un maillage sans matériaux ne respecte pas la direction artistique", "chaque objet a son matériau et les trois vues sont éclairées", "matériaux et réglages d'éclairage", "captures des trois vues", ["build_scene"]),
            _t("renders", "Rendre trois vues contrôlées de la scène", "render.multiview", "sg_render", ["crit_lighting"], "Il faut des preuves visuelles inspectables de la scène", "trois vues lisibles sont produites", "trois rendus PNG", "inspection visuelle des rendus", ["materials"]),
            _t("package", "Exporter le GLB et emballer les rendus avec leur manifeste", "deliver.package", "sg_render", ["crit_export"], "La production doit livrer des fichiers réutilisables", "l'archive contient un GLB rechargeable et les rendus", "archive 3D livrée", "rechargement du GLB et inventaire", ["renders"]),
        ],
        ["mcp.blender", "render.multiview", "media.workflow", "deliver.package"],
    ),
    _domain(
        "software_app",
        "Application logicielle de gestion avec interface, stockage des données et validations.",
        [
            _c("crit_ui", "L'interface crée, affiche, modifie et supprime un enregistrement"),
            _c("crit_persist", "Les données sont persistées et rechargées après relance"),
            _c("crit_validation", "Une entrée invalide affiche un message et ne corrompt pas les données"),
            _c("crit_tests", "Les tests couvrent les parcours principaux et passent"),
        ],
        [
            _sg("sg_app", "Construire l'application et ses parcours", ["crit_ui", "crit_persist", "crit_validation"], "Le résultat demandé est un logiciel utilisable, pas une maquette", "les parcours utilisateur fonctionnent sur les données persistées", "tests et vérification de l'interface"),
            _sg("sg_proof", "Prouver que l'application respecte ses règles", ["crit_validation", "crit_tests"], "Un logiciel qui n'est pas vérifié n'est pas livrable", "les tests passent et couvrent les parcours", "rapport de tests et de vérification", ["sg_app"]),
        ],
        [
            _t("ui", "Construire l'interface de liste et les formulaires de création et modification", "software.generate", "sg_app", ["crit_ui", "crit_validation"], "L'utilisateur doit pouvoir actionner le logiciel", "les formulaires et la liste fonctionnent avec des messages d'erreur", "interface de l'application", "test manuel ou automatisé de l'interface", []),
            _t("storage", "Implémenter le stockage persistant et les validations des enregistrements", "software.generate", "sg_app", ["crit_persist", "crit_validation"], "Les données doivent survivre à une relance", "un enregistrement reste présent après relance et les entrées invalides sont refusées", "couche de stockage et validations", "test de relance et captures", ["ui"]),
            _t("tests", "Écrire et exécuter les tests des parcours création, lecture, modification et suppression", "software.test", "sg_proof", ["crit_ui", "crit_persist", "crit_validation", "crit_tests"], "Les comportements annoncés doivent être reproductibles", "la suite couvre les parcours et passe", "rapport de tests", "commande de test et résultats", ["storage"]),
            _t("verify", "Vérifier le démarrage réel de l'application et le parcours persistant", "software.verify", "sg_proof", ["crit_persist", "crit_tests"], "Une suite unitaire ne suffit pas à prouver le démarrage", "l'application démarre et le parcours persistant réussit", "rapport de vérification", "journal de lancement et requêtes", ["tests"]),
        ],
        ["software.generate", "software.test", "software.verify", "deliver.package"],
    ),
    _domain(
        "music_feasibility",
        "Production musicale multipiste : identifier d'abord un fournisseur audio réellement disponible et son contrat.",
        [
            _c("crit_audio_tool", "Un fournisseur audio local ou gratuit disponible est identifié avec sa source"),
            _c("crit_audio_contract", "Ses entrées, sorties, formats et limites sont consignés"),
            _c("crit_audio_plan", "Un plan multipiste précis est dérivé de cet outil, sans capacité inventée"),
            _c("crit_audio_evidence", "La décision cite une preuve d'installation, de version ou de workflow testé"),
        ],
        [
            _sg("sg_discover", "Découvrir un fournisseur audio réellement disponible", ["crit_audio_tool", "crit_audio_contract"], "Aucune ligne audio vérifiée n'est actuellement publiée", "un fournisseur et son contrat sont documentés", "liste d'outils, version et commande de test"),
            _sg("sg_design", "Définir la production multipiste à partir du fournisseur retenu", ["crit_audio_plan", "crit_audio_evidence"], "Un plan musical doit rester faisable avec l'outil réel", "le plan de pistes et la décision sont tracés avec une preuve", "décision de faisabilité et plan de pistes", ["sg_discover"]),
        ],
        [
            _t("discover_audio", "Rechercher et tester les fournisseurs audio locaux ou gratuits disponibles", "plan.research", "sg_discover", ["crit_audio_tool", "crit_audio_contract"], "Il faut constater la disponibilité avant de promettre une production", "un fournisseur testable et son contrat sont consignés", "rapport de fournisseurs audio", "commandes, versions et sortie du test", []),
            _t("spec_music", "Rédiger la spécification des pistes, instruments, durées et formats selon l'outil retenu", "content.structured", "sg_design", ["crit_audio_plan", "crit_audio_evidence"], "La structure multipiste précède toute génération coûteuse", "la spécification cite l'outil et sa preuve", "spécification multipiste et décision go/no-go", "extrait du test d'outil cité", ["discover_audio"]),
        ],
        ["plan.research", "content.structured", "deliver.package"],
    ),
    _domain(
        "video_sequences",
        "Vidéo composée de plusieurs séquences avec transitions, contrôle et export final.",
        [
            _c("crit_sequences", "Les trois séquences demandées sont présentes avec leur contenu et leur durée"),
            _c("crit_transitions", "Les transitions entre séquences sont cohérentes et sans rupture de ton"),
            _c("crit_review", "Les séquences sont inspectées et les défauts bloquants sont corrigés"),
            _c("crit_export", "Une vidéo finale lisible contient les séquences dans le bon ordre"),
        ],
        [
            _sg("sg_shots", "Produire les trois séquences demandées", ["crit_sequences"], "La vidéo ne peut pas être assemblée avant ses plans", "les trois séquences sont produites", "inspection des séquences"),
            _sg("sg_edit", "Assembler, contrôler et exporter la vidéo", ["crit_transitions", "crit_review", "crit_export"], "Le montage et la vérification font partie du livrable vidéo", "la vidéo finale est lisible et contrôlée", "lecture de l'export et rapport de contrôle", ["sg_shots"]),
        ],
        [
            _t("shots", "Générer les trois séquences vidéo avec leur prompt et leur durée", "media.video", "sg_shots", ["crit_sequences"], "Chaque séquence correspond à une partie précise du récit", "les trois séquences sont produites dans le format prévu", "trois fichiers séquence", "inspection visuelle des séquences", []),
            _t("edit", "Assembler les séquences avec les transitions et le rythme prévus", "media.video", "sg_edit", ["crit_sequences", "crit_transitions", "crit_export"], "L'ordre et les raccords portent le sens du montage", "la vidéo finale contient les trois séquences dans l'ordre avec transitions", "vidéo montée", "lecture de la vidéo finale", ["shots"]),
            _t("review_export", "Contrôler les raccords et l'export vidéo puis corriger les défauts bloquants", "review.visual_compare", "sg_edit", ["crit_transitions", "crit_review", "crit_export"], "La qualité du montage ne se déduit pas du rendu brut", "aucun défaut bloquant ne reste dans l'export contrôlé", "rapport de contrôle et vidéo corrigée", "revue des séquences et lecture finale", ["edit"]),
            _t("package", "Exporter et emballer la vidéo finale avec ses preuves", "deliver.package", "sg_edit", ["crit_export"], "Le résultat doit être directement lisible", "l'archive contient la vidéo finale et le rapport", "archive vidéo livrée", "ouverture du fichier final", ["review_export"]),
        ],
        ["media.video", "review.visual_compare", "deliver.package"],
    ),
]


def test_five_domain_corpus_is_rejected_without_hierarchy_and_passes_with_it():
    for domain in CORPUS:
        before = {"tasks": [
            {k: deepcopy(task[k]) for k in ("key", "title", "capability", "depends_on") if k in task}
            for task in domain["tasks"]
        ]}
        _, before_errors, before_warnings = planning.quality_gate(before, domain["blueprint"], domain["catalogue"], domain["request"])
        assert any("subgoals" in e for e in before_errors), domain["name"]
        assert any("justification" in w for w in before_warnings), domain["name"]
        after = {"subgoals": deepcopy(domain["subgoals"]), "tasks": deepcopy(domain["tasks"])}
        hierarchy, errors, warnings = planning.quality_gate(after, domain["blueprint"], domain["catalogue"], domain["request"])
        assert not errors, (domain["name"], errors)
        assert hierarchy["coverage"]["uncovered"] == [], domain["name"]
        assert hierarchy["coverage"]["required"] == sorted(domain["blueprint"]["criteria"][i]["criterion_id"] for i in range(len(domain["blueprint"]["criteria"])))
        assert len(hierarchy["subgoals"]) >= 2, domain["name"]
        assert len(after["tasks"]) <= 4, f"{domain['name']} must stay a small coherent plan"


def test_corpus_detects_the_concrete_defects_a_bad_plan_can_hide():
    domain = CORPUS[0]
    answer = {"subgoals": deepcopy(domain["subgoals"]), "tasks": deepcopy(domain["tasks"])}
    answer["tasks"][0]["title"] = "Créer les assets"
    answer["tasks"][1]["criterion_ids"] = []
    answer["tasks"][2]["justification"] = ""
    answer["tasks"].append(deepcopy(answer["tasks"][2]))
    for task in answer["tasks"]:
        task["criterion_ids"] = [c for c in task.get("criterion_ids", []) if c != "crit_resolution"]
    _, errors, warnings = planning.quality_gate(answer, domain["blueprint"], domain["catalogue"], domain["request"])
    joined = "\n".join(errors)
    noted = "\n".join(warnings)
    assert "trop vague" in joined
    assert "aucun critère" in noted
    assert "sans justification" in noted
    assert "redondantes" in joined
    assert "critère requis non couvert" in joined
