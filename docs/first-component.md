# Créer ton premier composant Usine en 10 minutes

Un composant = **un manifeste** (+ un callable Python ou une commande) qui déclare une ou plusieurs compétences. Aucun code du moteur n’est à modifier.

## 1. Le callable

Crée `mon_outil.py` dans `src\usine\builtins\` (ou un dossier que tu passes à `components_dirs`) :

```python
def resume(ctx):
    texte = str(ctx.inputs.get("text") or "")
    ctx.save_text("result/resume.md", "# Résumé\n\n" + texte[:200])
    return {"mots": len(texte.split())}
```

- `ctx.inputs` : entrées résolues (références `from_task` comprises) ; `ctx.params` : réglages de l’étape.
- `ctx.save_text` / `ctx.save_bytes` créent des **artefacts Usine** normalement versionnés.
- Retour : un `dict` (sorties de l’étape) ou un `usine.adapters.Result` (question humaine, nouvelles tâches, `ticket_update`…).
- En cas d’échec attendu : lever `usine.adapters.AdapterError`.

Enregistre le callable sous un nom unique dans `usine.adapters.python_call.register("mon.outil", resume)` (ou dans l’initialisation de ton module, importé une fois).

## 2. Le manifeste

Crée `C:\Users\<toi>\.usine\components\mon.outil.json` (le dossier `components` du `USINE_HOME`) :

```json
{
  "id": "mon.outil",
  "name": "Mon premier outil",
  "version": "1.0.0",
  "kind": "script",
  "description": "Résume un texte court.",
  "capabilities": [
    {"name": "mon.resume", "description": "Résume un texte court en Markdown", "quality": 0.8,
     "inputs": {"text": {"type": "string"}}, "outputs": {"mots": {"type": "integer"}}}
  ],
  "requirements": {"cpu_slots": 1},
  "execution": {"adapter": "python", "config": {"callable": "mon.outil"}, "timeout_s": 120}
}
```

Champs utiles : `kind` (`script`, `agent`, `model`, `app`, `workflow`, `service`, `mcp_server`), `capabilities`, `requirements`, `dependencies`, `execution.adapter` (`python`, `subprocess`, `ollama`, `mcp`…), `permission` (`green`/`orange`/`red`), `resume`. Voir le contrat détaillé dans [`docs/component-contract.md`](component-contract.md).

## 3. Vérifier et utiliser

```bash
usine components            # mon.outil apparaît avec sa compétence
usine components --check    # disponibilité réelle du composant
usine skills                # la compétence mon.resume est proposée
```

Le Planner voit `mon.resume` dans `registry.catalogue()` ; une tâche `capability: "mon.resume"` l’exécutera. Un nouvel outil se teste aussi via un ticket (« Résume ce texte… ») ou dans le dashboard.

## 4. Bonnes pratiques

- Ids en minuscules, points autorisés (`mon.resume`), jamais d’espace.
- Déclarer des `inputs`/`outputs` précis et des descriptions utiles au Planner.
- Écrire des tests unitaires dans `tests/` : un callable + une tâche via `build(load())` et `orchestrator.run_until_idle()`.
- Ne pas écrire de secrets dans le manifeste ; passer par des variables d’environnement.
- Un composant externe peut aussi être un serveur MCP : voir [`docs/mcp-production.md`](mcp-production.md) et le bouton **＋ Connecteur MCP** de la Galaxie.
