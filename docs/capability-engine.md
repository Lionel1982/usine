# Capability Engine : acquérir et utiliser des compétences

État au 23/12/2026, branche `feat/capability-engine` (non fusionnée dans la branche vivante).

## La boucle

| Étape | Module |
|---|---|
| Comprendre les capacités d'une demande, leur état réel | `capability_taxonomy.py`, `capability_resolver.py` |
| Chercher (GitHub, PyPI, Hugging Face, web), comparer, lire la licence | `techresearch.py`, `licensing.py`, `hardware.py` |
| Installer isolé (virtualenv, paquets « wheel » seulement), intégrer, tester | `acquisition.py`, `adapter_templates.py`, `blender_skills.py` |
| Enregistrer : composant, fiche SKILL.md approuvée sur preuve, fiabilité, versions | `capability_registry.py` |
| Brancher : planificateur, orchestrateur, remplacement d'une skill en panne | `capability_engine.py` |

Une compétence n'est utilisable qu'après un test fonctionnel réussi **et** une vérification que l'usine sait la lancer.
États : installed, tested, validated, degraded, obsolete, failed.

## Exploiter

```powershell
.\.venv\Scripts\usine.exe --home .home capabilities resolve "Rigge ce personnage et livre un GLB"
```
```powershell
.\.venv\Scripts\usine.exe --home .home capabilities registry
```
```powershell
.\.venv\Scripts\usine.exe --home .home capabilities jobs
```
```powershell
.\.venv\Scripts\usine.exe --home .home research "qr code generator python" --capability image.qrcode
```

Réglages, section `[capability_engine]` : `enabled`, `auto_acquire`, `acquire_in_plan`, `max_inline_s`, `enforce_plan`,
`evidence_skills`, `region` (`EU`).

`auto_acquire = false` : l'usine n'installe plus rien seule (ni à la planification, ni sur une lacune, ni en maintenance) ;
le circuit de question au propriétaire reprend.

## Avis et annulation (ACQ-001)

Chaque acquisition est annoncée : bandeau sur le tableau de bord et bulle du tray, avec la raison, la source, la licence,
la taille et le résultat du test. « Annuler l'installation » (ou la commande ci-dessous) retire l'environnement, le
composant et la fiche SKILL.md, ou remet la version précédente. Si une étape utilise l'outil, le retrait se fait après
elle. L'usine ne réinstalle pas seule une bibliothèque retirée (`capabilities allow` l'autorise à nouveau) ; elle peut en
revanche en acquérir une autre pour le même besoin, avec un nouvel avis.

```powershell
.\.venv\Scripts\usine.exe --home .home capabilities notices
```
```powershell
.\.venv\Scripts\usine.exe --home .home capabilities undo n1
```

## Sécurité et retour arrière

- Rien n'est installé dans l'environnement de l'usine : chaque skill a son dossier `<home>/sandbox/<skill>/<version>`.
- Pas de compilation de code source téléchargé (wheels uniquement, sauf réglage explicite).
- Licence lue avant installation ; non commerciale, restrictive pour l'UE ou inconnue : refus.
- Un essai raté retire le composant et son dossier. Retirer une skill : supprimer `<home>/components/acq.*.json`
  et son dossier `sandbox` ; l'usine repart comme avant.
- Limite : la virtualenv isole les dépendances, pas le processus. Un paquet malveillant s'exécuterait avec les droits
  du compte. Ce n'est pas un bac à sable système.

## Ce qui est acquérable automatiquement

`text.markdown_to_html`, `image.qrcode`, `document.pdf_text` (adaptateurs fournis), `3d.rigging` et `3d.animation`
(Blender installé sur le poste). Pour une autre bibliothèque pip, l'adaptateur doit être écrit par le modèle local :
ce chemin n'a pas été essayé avec un vrai modèle. Les modèles lourds (image, vidéo, audio, 3D) sont recherchés et
comparés, pas téléchargés : la recherche ouvre une décision.

## Preuves

`scripts/capability_scenarios.py` rejoue les scénarios A à F dans un home de banc ; résultat dans
`docs/capability-engine-proofs/`. Réel : recherche, installations, Blender, orchestrateur, artefacts, métriques.
Simulé : uniquement la réponse du modèle de planification (la carte graphique était occupée par la production).

```powershell
.\.venv\Scripts\python.exe scripts\capability_scenarios.py --home $env:TEMP\capbench --out docs\capability-engine-proofs
```
