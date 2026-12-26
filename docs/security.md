# Sécurité et fiabilité (Directive 8) — état au 2026-12-21

## Implémenté et testé

- **Journal append-only hash-chaîné** : chaque `Event` porte `prev_hash` et `hash` (SHA-256 du contenu canonique + hash précédent). `usine.events.verify_chain(store)` vérifie la chaîne et détecte toute falsification d'un événement stocké (`tests/test_event_chain.py`).
- **Consentement explicite avant outil MCP mutant** :
  - `usine.consent.assess(capability)` classe les outils (lecture seule = low ; `execute`, `install`, `delete`, `restart`, `clear`, `download_model`, `generate_*`, `enqueue`, `apply_manifest`, `call_tool`… = medium/high, consentement requis).
  - L'Orchestrateur ouvre une décision humaine « Allow <composant> … explicit consent required ? » (refus recommandé) avant toute tâche MCP à risque ; tant qu'elle n'est pas répondue, **aucun Run** n'est créé (`tests/test_mcp_production.py`).
  - `McpAdapter.run` revérifie le consentement avant chaque `tools/call` (défense en profondeur) ; un refus émet l'événement **`consent.denied`** et lève `AdapterError`.
  - Les décisions sont ciblées par composant : approuver `mcp.comfyui` n'autorise pas `mcp.blender` ; les outils lecture seule (`look`, `get_scene_info`, `get_system_stats`) restent utilisables sans friction.
- **Permissions existantes** : le niveau `red` des composants continue d'ouvrir une décision d'approbation dans l'Orchestrateur.
- **Descriptions d'outils non fiables** : les descriptions MCP sont stockées comme provenance, pas comme instructions système ; la sélection de la production Blender est une liste blanche lecture seule explicite.
- **Limites de temps** déjà présentes : timeout de session MCP borné par `remaining_s` de la tâche (plafond 600 s), sessions fermées dans `finally`, serveur mort détecté immédiatement.

## Non encore implémenté (honnêtement ouvert)

- **Sandbox** réelle des adaptateurs `python` (in-process) et `subprocess` : limites filesystem/réseau/CPU ne sont pas encore imposées par un bac à sable noyau/container.
- **Codes d'approbation** cryptographiques pour actions irréversibles (le mécanisme actuel est une décision humaine libellée, pas un code à usage unique).
- **Test de run malveillant complet** (exfiltration) bloqué et journalisé de bout en bout : seuls le refus de consentement et l'événement `consent.denied` sont couverts.
- Allowlist MCP par projet/ticket non imposée globalement (chaque production doit restreindre ses outils ; la production Blender le fait par liste blanche).
