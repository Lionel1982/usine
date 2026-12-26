# Patterns d'orchestration (Directive 5 — première brique)

`src/usine/patterns.py` définit trois stratégies sélectionnables avec des graphes distincts :

| Pattern | Blueprint | Falsificateurs |
|---|---|---|
| `plan_execute` (défaut) | plan → work → verify → deliver | une vérification déterministe après exécution |
| `supervisor` | supervise → produce (spécialiste) → review (spécialiste) → decide (superviseur) → deliver | revue spécialiste indépendante avant la décision |
| `parallel_fan_out` | plan → 3 candidats parallèles → 3 falsificateurs déterministes → agrégateur → deliver | un falsificateur par candidat ; seules les candidates vérifiées sont agrégées |

- `choose(request, explicit="")` : le choix explicite gagne ; sinon règles déterministes (mots-clés supervisor / parallèle / fan-out), défaut `plan_execute`.
- `blueprint(pattern)` : nœuds (clé, rôle), arêtes, politique de falsification.
- `graph_summary(pattern)` : faits comparables (nb nœuds/arêtes, rôles, falsificateurs).
- `record(store, ticket_id, pattern, why)` : choix stocké par ticket et émis en événement append-only `pattern.selected` (avec le résumé du graphe).
- `pattern_of(store, ticket_id)` : pattern du ticket, défaut `plan_execute`.

**Run comparatif (21/12) :** `examples/patterns-run/run_patterns.py` résout le même problème (« plus petit nombre premier > 100 ») avec les trois patterns dans de vrais tickets Usine. Résultats vérifiés et identiques (101) ; graphes distincts :

| Pattern | Étapes | Arêtes | Falsificateurs | Rejetés | Réponse |
|---|---:|---:|---:|---|---:|
| plan_execute | 4 | 2 | 1 | — | 101 |
| supervisor | 5 | 3 | 1 (revue spécialiste) | — | 101 |
| parallel_fan_out | 9 | 7 | 3 | 103, 111 | 101 |

Chaque ticket porte un événement `pattern.selected` tracé. Preuves : `examples/patterns-run/patterns-comparison.json` / `.md` ; tests `tests/test_patterns.py` et `tests/test_patterns_run.py`.

**Branchement (22/12, ORCH-006) :** `planner.plan()` choisit le pattern (choix explicite `params.pattern`, sinon choix précédent du ticket, sinon `patterns.choose()`), l'enregistre via `patterns.record()` et l'injecte dans le prompt comme contrat de forme. Le pattern est exposé dans les sorties du Planner et repris par la mémoire/l'expérience. Le run comparatif et la capture côte à côte des trois tickets restent des preuves d'ORCH-007.

**Explication (22/12, ORCH-005) :** `explain.ticket_explanation()` restitue le pattern et son motif, l'agent et sa fiche, l'outil, la justification, les dépendances, les critères et les preuves de chaque étape. Accès : `usine why TICKET [--json]` et `GET /api/tickets/<id>/why`.
