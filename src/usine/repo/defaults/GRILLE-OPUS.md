# Grille de relecture d'Opus (avant toute fusion dans main) — lot 2, 28/11

Opus seul fusionne `usine/integration` dans `main` (décision de the owner). Pour chaque ticket livré, dans cet ordre ; un seul « non » bloquant = pas de fusion (correction à la main ou renvoi au développeur avec un retour précis).

| # | Question | Bloquant si non |
| --- | --- | --- |
| 1 | Le diff fait-il ce que demande l'incrément du plan, et seulement ça (fichiers, fonctions, valeurs) ? | oui |
| 2 | Le test d'acceptation est-il juste : rouge avant, vert après, valeurs déduites de la spec, faux serveurs complets ? Prouvé satisfaisable si je l'ai réécrit. | oui |
| 3 | Le code marcherait-il EN VRAI, pas seulement contre le test (API réelle de Supabase, ComfyUI, Vercel ; en-têtes exacts ; chemins depuis la racine) ? | oui |
| 4 | Aucune donnée de the owner en danger (écriture atomique, rien d'écrasé, aucune suppression) ? | oui |
| 5 | Aucun secret, aucun appel réseau réel dans un test, aucune dépendance nouvelle ? | oui |
| 6 | Pas de doublon, de module recopié, de fichier parasite, d'erreur avalée, de route inventée ? | oui |
| 7 | Suite de non-régression verte (`npm test` + tests des tickets livrés) dans main après fusion ? | oui |
| 8 | Changement d'écran : capture Playwright réelle regardée (lot 3) ; le verdict du designer ne suffit jamais seul. | oui |
| 9 | Étape GPU : lancement réel vérifié par Opus sur le PC. | oui |
| 10 | Ce qui a raté est-il noté dans la fiche du rôle fautif (« Erreurs passées ») et compté (lot 4 : défauts attrapés, après fusion, faux positifs) ? | non (à faire dans la foulée) |

Après fusion : `git push origin main`, ticket `statut: fait`, point Discord court.
