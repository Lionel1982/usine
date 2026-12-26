---
name: simplifier-un-projet
description: Simplifier un projet ou un périmètre de code existant sans casser ses comportements vérifiés, avec mesures avant/après et rapport (nanolize de NVIDIA Research, adapté à l'usine).
version: 1
triggers: ["simplifier", "refactoriser", "réduire le code", "doublons", "code dupliqué", "dette technique", "alléger"]
tools: ["code.measure", "code.simplify"]
artifacts: ["simplify/report.json"]
status: approved
approved_by: "usine:nanolize (examples/skills)"
approved_at: "2026-12-25T00:00:00+00:00"
source_run: "nanolize NVlabs/nanolize b922c40 (Apache-2.0), voir docs/nanolize.md"
---
# Instructions

1. Mesurer d'abord (`code.measure`) : lignes, tokens, fichiers, dépendances, duplication. Ne rien lancer sans intérêt mesurable : `usine simplify triage` classe les périmètres qui en ont.
2. Fixer des vérifications explicites (tests du périmètre) : ce sont les comportements à préserver. Sans vérification qui passe avant, on ne simplifie pas.
3. `code.simplify` travaille dans une copie isolée (worktree et branche `simplify/<id>`) : le projet d'origine n'est jamais touché.
4. Le moteur de vérification de NVIDIA rejoue les mêmes vérifications sur la copie. Les tests d'origine modifiés, une vérification qui échoue ou une baisse de tokens nulle rejettent la simplification.
5. Lire le rapport (`simplify/<id>/report.md`) : une baisse de lignes n'est jamais une amélioration en soi, seuls comptent les tokens, la duplication et les dépendances, avec les comportements préservés.
6. Appliquer à la main (`git merge simplify/<id>`) ou jeter (`usine simplify discard <id>`).

## Examples

`usine simplify run C:/projets/app --scope "src/app/report.py" --check "python -m pytest -q tests/test_report.py"`
