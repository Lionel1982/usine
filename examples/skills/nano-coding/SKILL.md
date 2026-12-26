---
name: nano-coding
description: Écrire le plus petit code complet qui répond au besoin, réutiliser l'existant, éviter couches, dépendances et abstractions inutiles (nano-skill de NVIDIA Research, adapté à l'usine).
version: 1
triggers: ["code", "logiciel", "application", "programme", "script", "fonctionnalité", "refactor", "simplifier", "développer"]
tools: []
artifacts: []
status: approved
approved_by: "usine:nanolize (examples/skills)"
approved_at: "2026-12-25T00:00:00+00:00"
source_run: "nano-skill NVlabs/nanolize b922c40 (Apache-2.0), voir src/usine/nano_skill/NOTICE.md"
---
# Instructions

La taille et la clarté du code se décident avant la première ligne. Texte complet d'origine : `src/usine/nano_skill/SKILL.md`.

1. Ne construire que ce qui est demandé : pas d'option, de mode ni de crochet « au cas où ». Une demande vague donne le plus petit noyau qui marche.
2. Échelle de réutilisation, premier qui convient : omettre ce qui n'est pas demandé, réutiliser le code du projet, la bibliothèque standard, les paquets déjà installés, enfin le code direct minimal. Aucune dépendance ajoutée pour quelques lignes.
3. Fonctions simples et données natives (dict, tuple, liste, dataclass) plutôt que classes à un seul appelant, enveloppes, fabriques ou registres. Pas d'abstraction avant un second appelant.
4. Structure plate : aussi peu de fichiers que le besoin le demande réellement (1 à 3 pour un petit projet), aucune couche base/manager/adapter.
5. À partir de la deuxième variante, partager les étapes communes et ne paramétrer que la différence ; trois cas ou plus qui ne diffèrent que par la donnée vont dans une seule table.
6. Supprimer le code mort et les imports inutiles. Garder les validations, les messages d'erreur, les types, les tests et les licences.
7. Une architecture complexe reste permise quand le besoin la justifie réellement : le dire en une ligne.
8. La clarté prime : jamais de minification, jamais de noms raccourcis pour gagner des caractères. Un test ou une assertion seulement pour une logique non triviale, puis s'arrêter.

## Examples

Avant : une classe `ReportFactory` avec un registre pour deux formats. Après : une fonction `render(rows, fmt)` et une table `{ "csv": ..., "md": ... }`.
