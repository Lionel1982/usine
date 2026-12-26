---
name: markdownkit-kit
description: Livrer un petit outil Python Markdown vers HTML avec spécification, tests réels, revue et archive zip déterministe.
version: 1
triggers: ["markdown vers html", "petit outil python", "kit de démonstration"]
tools: ["plan.request", "reference.spec", "reference.code", "reference.tests", "reference.review", "reference.package"]
artifacts: ["app/README.md", "quality/test-report.json", "delivery/markdownkit-1.0.zip"]
status: approved
approved_by: "reference (exemple versionné)"
approved_at: "2026-12-21T00:00:00+00:00"
source_run: "examples/reference-run"
---
# Instructions

1. Écrire une spécification courte avec des critères d'acceptation mesurables.
2. Demander à l'utilisateur le thème de l'aperçu (Light ou Dark) avant de coder, puis enregistrer sa réponse.
3. Générer un module Python sans dépendance externe et ses tests `unittest` ; les tests doivent s'exécuter réellement dans un sous-processus.
4. Écrire un README d'utilisation et lancer une porte de qualité déterministe (tests passés, README, thème enregistré).
5. Empaqueter la livraison dans un zip déterministe, puis l'auditer (entrées, rapport de tests, revue) avant de déclarer le ticket terminé.

Ne jamais déclarer la compétence « opérationnelle » avant une exécution réussie. En cas d'échec d'un test ou de l'audit, s'arrêter et rendre l'échec visible.

## Examples

Demande type : « Construis MarkdownKit, un petit convertisseur Markdown vers HTML avec tests et README. »

Résultat attendu : `app/markdownkit.py`, `app/tests/test_markdownkit.py`, `app/README.md`, `quality/test-report.json`, `delivery/markdownkit-1.0.zip` ; 4 tests passés, 0 échec, artefact validé.
