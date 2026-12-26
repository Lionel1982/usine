# Règle d'architecture : outil, compétence, savoir-faire

Règle posée par le propriétaire le 16/12/2026. Elle guide les choix et les développements de l'usine.

L'usine doit étendre elle-même ses capacités, et pas seulement exécuter des workflows prévus.

| Mot | Ce que c'est dans l'usine | Exemple |
|---|---|---|
| Outil | un composant (son manifeste) : programme, modèle, serveur MCP | ComfyUI, un serveur MCP |
| Compétence | une capacité (`media.image`) ; plusieurs fournisseurs possibles | « faire une image » |
| Savoir-faire | une recette : des compétences assemblées pour un but | le kit de présentation |

## Ce qu'on fait et ce qu'on ne fait pas

1. Un besoin nouveau passe par le mécanisme générique (catalogue, lacune, acquisition, essai, journal).
2. On n'ajoute pas un agent ou un workflow spécial pour contourner un problème.
3. Une recette nomme des compétences, jamais un outil.
4. Une compétence gratuite, locale, à licence vérifiée, installée à part et prouvée par un test s'acquiert seule. L'usine
   prévient de ce qu'elle a fait et permet de revenir en arrière (décision du propriétaire du 23/12, voir
   [capability-engine.md](capability-engine.md)). Tout le reste demande son accord. Un essai raté retire ce qui a été ajouté.
5. Aucune API payante obligatoire.

## Le mécanisme (`src/usine/skills.py`)

| Étape | Ce qui existe |
|---|---|
| Connaître | catalogue : compétences, fournisseurs, prérequis, réussites, savoir-faire prêts ou non (`usine skills`, page Composants, `GET /api/skills`) |
| Détecter | une étape sans fournisseur utilisable note une lacune |
| Découvrir | `usine skill-source` interroge un serveur MCP et retient ce qu'il offre |
| Acquérir | question au propriétaire ; si oui, le manifeste est ajouté puis testé, et retiré si le test échoue |
| Apprendre | `skill_journal.jsonl` ; les derniers échecs sont relus par le planificateur |

Ajouter une source de compétence :

```powershell
.\.venv\Scripts\usine.exe --home .home skill-source mcp.voix --title "Voix locale" --give media.speech=say --run node serveur.mjs
```

## Ce qui manque encore

- L'usine ne cherche pas seule des serveurs MCP : il faut lui en montrer un. La suite est une recherche web qui propose des
  candidats.
- Le test d'acquisition vérifie que le serveur répond, pas la qualité de ce qu'il produit. La suite est un essai sur un
  cas témoin avant de l'adopter.
- L'installation d'un programme se fait à la main ; la question liste les étapes.
- Le journal retient les échecs, pas encore des façons de faire réussies à réutiliser comme recettes.
