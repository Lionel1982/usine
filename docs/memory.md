# Mémoire cumulative inter-runs (Directive 6 — première brique)

`src/usine/memory.py` — sans dépendance externe, persistance append-only dans `<home>/memory/experiences.jsonl`.

- `remember(store, home, ticket_id)` : après un ticket `done`, enregistre l'expérience réutilisable — demande, titre, pattern d'orchestration (`patterns.pattern_of`), compétences/outils qui ont réussi, artefacts livrés. Idempotent par ticket ; un ticket non livré n'est jamais mémorisé.
- `recall(home, request, limit=3, min_score=0.15)` : classe les expériences passées par similarité cosinus sur un **vecteur lexical léger** (sac de mots normalisé, stopwords FR/EN retirés) ; seuil pour éviter le bruit.
- `reuse_summary(home, request)` : renvoie `matched_runs`, `reused_skills`, `reused_artifacts` et les runs correspondants — la base d'un futur bandeau « ce run a réutilisé X compétences issues de Y runs ».

Tests : `tests/test_memory.py` (3 passés) — rappel du run similaire en premier, résumé de réutilisation, idempotence, ticket non livré ignoré, similarité lexicale normalisée.

**Branchement (21/12 puis 22/12) :** le Planner reçoit un bloc `SIMILAR PAST RUNS` quand `reuse_summary()` trouve des runs proches. Le hook `memory.collect_finished()` est appelé au tick de l'Orchestrateur et enregistre chaque ticket `done` une seule fois (MEM-001). Chaque rappel effectif est ajouté à `memory/reuse.jsonl` avec les compétences/artefacts proposés et émet `memory.reused` (MEM-002) ; l'onglet Chiffres affiche les compteurs d'expériences, de rappels et de compétences. **Reste à faire :** mesurer l'effet sur le temps de planification / le taux de succès — aucun gain n'est déduit des compteurs.
