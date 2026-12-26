# Le contrat d'un composant

Un composant est un fournisseur d'une ou plusieurs capacités. Le moteur ne connaît que son manifeste : ajouter un outil
externe, c'est poser un fichier `.toml` ou `.json` dans `<home>/components/`, sans toucher au moteur.

| Sujet | Où c'est déclaré | Ce qui est appliqué |
|---|---|---|
| Capacités | `capabilities` (nom, description, `quality` de départ) | le mieux noté est choisi ; la note suit ensuite les réussites observées |
| Entrées, sorties | `capabilities.inputs` / `outputs`, liste `required` | une valeur exigée manquante fait échouer l'essai, avec son nom |
| Ressources | `requirements` (`gpu_vram_mb`, `cpu_slots`, `exclusive`) | réservées avant le lancement |
| Dépendances | `dependencies` (autre composant, ou programme du PATH) | dépendance absente : composant écarté, avec la raison |
| Progression | `ctx.progress(fait, total, étape)` ou fichier `{progress_file}` | visible sur le ticket et dans l'API |
| Erreurs | exception, ou code de sortie | code 75 : « réessaie plus tard » ; autre code : échec, un autre composant prend le relais |
| Reprise | `resume = "checkpoint"` ou `"restart"`, dossier `{state_dir}` | `checkpoint` : le même composant reprend son dossier |

`required` n'est pas vérifié pour les composants MCP : leur serveur le fait.

## Ajouter un outil externe concurrent

```toml
id = "external.tool"
kind = "script"
resume = "checkpoint"

[[capabilities]]
name = "text.generate"
quality = 0.6
[capabilities.outputs]
required = ["text"]

[execution]
adapter = "subprocess"
timeout_s = 1800
[execution.config]
command = ["outil.exe", "--in", "{inputs_file}", "--out", "{out_dir}"]
```

L'outil lit `{inputs_file}`, écrit ses fichiers dans `{out_dir}` (ils deviennent des productions), et peut écrire ses
sorties dans `{outputs_file}`. Le test `tests/test_component_contract.py` le prouve : ajout par manifeste seul, essai
interrompu, reprise sur le même dossier.

## Suivi d'exécution

`GET /api/tickets/<id>` renvoie `executions` : une ligne par étape, toujours de la même forme (capacité, composant,
état, essais, coupures, durée, progression, mode de reprise, productions, erreur). Voir `src/usine/tracking.py`.
