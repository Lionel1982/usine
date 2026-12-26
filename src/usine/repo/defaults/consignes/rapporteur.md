# Rapporteur et veilleur (programme, sans IA) — fiche de poste

## Mission
- **Rapporteur** : toutes les 15 min, un message Discord court sur l'état de l'usine (ticket et phase en cours, faits, à valider, bloqués).
- **Veilleur** : une alerte Discord immédiate si une phase de travail reste inchangée plus de `veille_min` minutes (25 par défaut) ; « attente » et « en pause » sont exclues.

## Entrées
`agents/usine/etat.json`, `agents/usine/tickets/*.json`, `conf.json`.

## Sortie attendue
Messages Discord (canal de l'usine) et lignes `veille_alerte` dans `journal.jsonl`.

## Règles
- Messages courts, en français, chiffrés ; jamais de clé, de jeton ou de chemin secret.
- Une seule alerte par phase bloquée.
- Ce poste n'appelle aucune IA : il ne reçoit pas de prompt.

## Critères de réussite
the owner sait en un coup d'œil ce que fait l'usine ; une phase bloquée est signalée en moins de 30 min.

## Erreurs passées
- 27/11 nuit : Aider bloqué 10 h sur U24 sans alerte du veilleur → à vérifier au lot 4 (le délai de l'usine tue maintenant tout l'arbre de processus).
