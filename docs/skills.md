# Skills `SKILL.md` — savoir-faire versionné, chargé à la demande

Première brique de la Directive 4, implémentée dans [`src/usine/skill_docs.py`](../src/usine/skill_docs.py).

## Compatibilité avec le standard ouvert Agent Skills (21/12/2026)

Le format s'inspire du standard ouvert [Agent Skills](https://agentskills.io/specification) :
répertoire avec `SKILL.md`, front matter entre `---`, nom et description visibles d'abord, corps
chargé seulement quand la compétence est sélectionnée. Notre `name` vérifie la forme
minuscules/chiffres/tirets du standard et le chargement progressif est réellement testé.

**Compatibilité partielle, pas encore certifiée.** Le parseur accepte un sous-ensemble YAML/JSON
mais notre schéma ajoute des champs propres (`version`, `triggers`, `tools`, `artifacts`,
`status`, `source_run`) et n'interprète ni ne conserve encore tous les champs optionnels du
standard. Les ressources, scripts et règles de taille/description du standard ne sont pas
généralisés. Aucun validateur Agent Skills externe n'a encore été passé sur notre bibliothèque.
La convergence doit donc rester un chantier mesuré, pas une affirmation de compatibilité complète.

## Format

Un dossier `<home>/skills/<nom>/SKILL.md` contient un en-tête entre `---` (même esprit que YAML, listes en JSON) puis les instructions et exemples en Markdown :

```markdown
---
name: markdownkit-kit
description: Livrer un petit outil Python Markdown vers HTML avec spécification, tests réels, revue et archive zip déterministe.
version: 1
triggers: ["markdown vers html", "petit outil python"]
tools: ["reference.code", "reference.tests", "reference.review"]
artifacts: ["delivery/markdownkit-1.0.zip"]
---
# Instructions
...
## Examples
...
```

Champs : `name` (minuscules/chiffres/tirets), `description` (obligatoire), `version`, `triggers`, `tools` (outils/compétences requis), `artifacts` (résultats attendus), `status`, `approved_by`, `approved_at`, `source_run`, `instructions`, `examples`.
Exemple complet versionné : [`examples/skills/markdownkit-kit/SKILL.md`](../examples/skills/markdownkit-kit/SKILL.md), tiré du run de référence.

## Chargement progressif

- `skill_docs.summaries(home)` ne renvoie que `name` et `description` des compétences approuvées : c'est ce que le planificateur peut voir sans consommer les instructions.
- `skill_docs.select(home, noms, outils_disponibles)` charge le corps complet **uniquement** pour les compétences choisies et refuse une compétence dont un outil requis manque.
- `skill_docs.prompt_block(docs)` construit le bloc « Skill: … » à injecter dans le prompt de l'étape qui a choisi la compétence.
- `skill_docs.prompt_size(home, noms)` mesure les caractères exacts : banque de résumés contre corps complets. Le test `test_progressive_loading_measures_a_real_prompt_budget_saving` vérifie un gain > 20× sur une banque de 6 compétences.

**État d'intégration (21/12) :** le Planner reçoit désormais `summaries()` dans son prompt (nom + description seulement), peut lister les compétences choisies dans le champ `skills` de son plan ; les échecs de validation (nom inconnu, outil requis absent du catalogue) déclenchent une nouvelle tentative. Les compétences retenues sont attachées aux tâches (`params.skills`) et `ask_model()` charge alors leur corps complet via `prompt_block()` — et seulement pour ces tâches (`tests/test_skill_docs.py` : `test_planner_sees_only_summaries…`, `test_llm_step_loads_selected_skill_body_on_demand`). Ce qui reste à faire : mesure d'un gain réel de tokens/succès sur des runs avec modèle, et génération automatique d'une proposition de compétence après un run réussi.

## Auto-évolution encadrée par validation humaine

- Un agent ne peut écrire qu'une **proposition** : `skill_docs.propose(home, fields|text)` la place dans `<home>/skill_proposals/<nom>/SKILL.md` avec `status: proposed`. Elle n'apparaît jamais dans `summaries()` ni dans `load()`.
- `skill_docs.pending(home)` liste les propositions en attente.
- `skill_docs.approve(home, nom, by="…")` déplace la proposition dans la bibliothèque approuvée avec `approved_by` et `approved_at`.
- `skill_docs.reject(home, nom, by="…")` l'écarte définitivement.

**Après un run réussi :** `skill_docs.propose_from_ticket(store, home, ticket_id)` rédige automatiquement une proposition à partir de l'expérience du ticket (titre, spécification, étapes réussies, outils requis, artefacts livrés, run source). Elle reste `status: proposed` et invisible tant qu'un humain ne l'a pas approuvée. Le hook `skill_docs.collect_finished()` est appelé au tick de l'Orchestrateur (SKILL-004) ; l'API `GET /api/skill-proposals` et les boutons Approuver/Rejeter de la vue Compétences permettent la revue humaine.

## Limites actuelles

- La proposition issue d'un run réussi est désormais générée automatiquement pour chaque ticket terminé et peut être relue/approuvee/rejetée dans la vue Compétences ; elle n'entre dans la bibliothèque qu'après approbation humaine.
- La sélection Planner est câblée et testée avec un LLM simulé ; aucun gain de succès/tokens mesuré sur de vrais runs avec modèle n'est encore publié.
- Le comptage est en caractères exacts (proxy de tokens), pas un tokenizer de modèle.

**Sélection contextuelle et versions (22/12).** `skill_docs.rank(home, request, agent_id=…)` ordonne les skills approuvés selon les `triggers`, la demande, les capacités requises et les spécialités de l'agent ; cet ordre est transmis au Planner (SKILL-006). `skill_history/<nom>/vNNNN.md` archive chaque version approuvée : `versions()`, `compare_versions()` et `rollback()` créent une nouvelle version sans effacer l'historique ; API `/api/skills/<nom>/versions|compare|rollback` et CLI `usine skill-history NOM [--compare A B] [--rollback V]`. L'interface visuelle de comparaison reste à ajouter.
La section `skills` de `usine metrics` rapporte l'usage déclaré des skills (tâches, réussites, tokens) sans revendiquer de gain causal (SKILL-005) ; une comparaison contrôlée avec modèle reste nécessaire.

## Validation automatique par preuves (FORM-002, 23/12)

Décision de the owner : pas de validation humaine. Après chaque ticket livré, la fiche proposée est
validée par l'usine seule si `skill_docs.evidence_verdict()` est positif : ticket `done`, critères
du Goal Ledger satisfaits, aucun blocage de revue, tous les outils de la fiche exercés avec succès,
au moins une preuve ou un artefact. Sinon elle reste `proposed` (jamais bloquant). L'approbateur
enregistré est `usine:evidence` ; `rollback()` restaure une version antérieure. Déterministe, sans modèle.
