/* Bilingual dashboard chrome. Built-in UI labels are translated; model/user content keeps its language. */
(function () {
  "use strict";
  const KEY = "usine.lang";
  const EN = {
    /* Refonte 22/12 : coquille, Cockpit, Système */
    "Cockpit": "Cockpit", "Productions": "Productions", "Fabrique": "Factory", "Système": "System", "Activité": "Activity",
    "Rechercher…": "Search…", "Pause": "Pause", "Reprendre": "Resume", "Résumé": "Summary", "Historique": "History",
    "Sur la carte": "On the card", "Rien sur la carte pour l'instant": "Nothing on the card right now",
    "Dernières livraisons": "Latest deliveries", "Santé système": "System health", "Carte graphique": "Graphics card",
    "Rôles & mesures": "Roles & benchmarks", "Voir l’étape →": "View step →",
    "Demandes, tickets de code, découpages et archives — une seule liste à parcourir.": "Requests, code tickets, splits and archives — one list to scan.",
    "Les tickets de code, projet par projet, et Git.": "Code tickets, project by project, and Git.",
    "Ce qui demande ton attention, maintenant. Le détail est à un clic.": "What needs your attention, right now. Details are one click away.",
    "Détail des projets, demandes et contrôles": "Projects, requests and controls in detail",
    "Comparer avec les autres modèles et la littérature": "Compare with other models and the literature",
    "Ce que la boucle de tickets appelle vraiment": "What the ticket loop really calls",
    "Objectif et preuves": "Goal and evidence", "Voir la trace": "Show trace",
    "Ajouter un agent": "Add an agent", "Comment lire ces chiffres ?": "How to read these figures?",
    "Activité récente": "Recent activity", "Ouvrir le journal complet →": "Open the full journal →",
    "Tous les projets": "All projects", "Effacer les filtres": "Clear filters",
    /* Jauge de puissance et mouvement */
    "Puissance en cours": "Power right now", "charge CG": "GPU load", "Calcul en cours": "Running computation",
    "Mémoire CG": "GPU memory", "calcul en cours": "computing", "en pause": "paused", "au repos": "idle",
    "vitesse = charge de calcul de la carte, en direct": "speed = live GPU compute load",
    "Historique de charge": "Charge history", "maintenant": "now",
    "un relevé toutes les 4 s": "one sample every 4 s",
    "Mémoire CG occupée": "GPU memory used",
    "Le cadran mesure la vitesse de calcul (0–100 %), la mémoire est la place occupée sur la carte.": "The dial shows compute speed (0–100%), memory is the space used on the card.",
    "Aucun calcul GPU en cours": "No GPU computation right now",
    "Aucun modèle de l'usine chargé": "No factory model loaded",
    /* Récap des derniers produits et avancement des projets */
    "Derniers produits": "Latest products", "Derniers éléments produits": "Latest produced items",
    "Livrables globaux": "Global deliverables", "Derniers médias": "Latest media",
    "Livraison globale": "Global delivery", "Projet récupérable": "Recoverable project",
    "Avancement du projet": "Project progress", "Pas encore planifié": "Not planned yet",
    "Aucun livrable global pour ce filtre.": "No global deliverable for this filter.",
    "Aucun média pour ce filtre.": "No media for this filter.",
    "Tous les projets sont visibles pour l’instant.": "All projects are visible for now.",
    "Actualiser": "Refresh",
    /* Fiche récap d'un projet */
    "Le projet en chiffres": "Project figures", "Début": "Start", "Fin": "End", "Demandes": "Requests", "Étapes": "Steps",
    "Jetons": "Tokens", "Appels LLM": "LLM calls", "Exécutions": "Runs", "Temps de calcul": "Compute time",
    "Ce que le projet a produit": "What the project produced", "Vie du projet": "Project history",
    "Tous les produits du projet": "All project products",
    "＋ Nouvelle demande": "＋ New request",
    "Piloter": "Operate", "Vue d'ensemble": "Overview", "Vue d’ensemble": "Overview",
    "Demandes et tickets": "Requests & tickets", "Communication": "Communication",
    "Produire": "Produce", "Code": "Code", "Projets": "Projects", "Ressources": "Resources",
    "Filtrer les projets…": "Filter projects…",
    "Suivre": "Monitor", "Journal": "Journal", "Entretien": "Maintenance",
    "↻ Redémarrer l'usine": "↻ Restart factory", "hors ligne": "offline", "en direct": "live",
    "Nouvelle demande": "New request", "Fermer (Échap)": "Close (Esc)", "Titre": "Title",
    "En une phrase : ce que tu veux obtenir": "In one sentence: what do you want?",
    "Description": "Description",
    "Tous les détails utiles : contenu, style, contraintes, à quoi on reconnaît que c'est réussi.": "All useful details: content, style, constraints, and what success looks like.",
    "Nature de la demande": "Request type", "Non précisée": "Unspecified",
    "Bug : quelque chose ne marche pas comme prévu": "Bug: something does not work as expected",
    "Modification : changer ce qui existe": "Change: modify existing work",
    "Nouveauté : créer quelque chose": "New: create something", "Type (ligne de production)": "Type (production line)",
    "Automatique, l'usine choisit": "Automatic, chosen by the factory", "Image": "Image",
    "Retouche d'une image jointe": "Edit an attached image", "Vidéo": "Video",
    "Modèle 3D / figurine": "3D model / figurine", "Workflow ComfyUI (nommé dans la description)": "ComfyUI workflow (named in the description)",
    "Cartes de jeu": "Game cards", "Rapport à partir de données": "Report from data",
    "Code / application": "Code / application", "Projet": "Project", "Sans projet": "No project",
    "＋ Créer un nouveau projet…": "＋ Create a new project…", "Priorité (0 = avant tout)": "Priority (0 = first)",
    "0 · avant tout": "0 · first", "2 · urgent": "2 · urgent", "5 · normal": "5 · normal",
    "8 · quand possible": "8 · when possible", "Nouveau projet associé à cette demande": "New project linked to this request",
    "Nom du projet": "Project name", "Description (facultatif)": "Description (optional)",
    "Ex. : La dernière transmission": "e.g. The last transmission", "À quoi sert ce projet": "What this project is for",
    "Le projet est créé en même temps que la demande et reste modifiable dans « Projets ».": "The project is created with the request and remains editable in Projects.",
    "Pièces jointes (images, CSV…, 50 Mo par fichier)": "Attachments (images, CSV…, 50 MB per file)",
    "Annuler": "Cancel", "Créer la demande": "Create request", "Annuler cette demande ?": "Cancel this request?",
    "Annuler seulement": "Cancel only", "Elle reste dans la liste, marquée annulée.": "It stays in the list, marked cancelled.",
    "Supprimer définitivement": "Delete permanently",
    "La demande, ses étapes et son historique sont effacés. Impossible à retrouver.": "The request, its steps and its history are deleted. Cannot be recovered.",
    "Ne rien faire": "Do nothing",

    "nouvelle": "new", "analyse": "analyzing", "planifiée": "planned", "close": "closed", "brouillon": "draft",
    "en cours": "active", "suspendu": "paused", "attend une décision": "waiting for a decision", "terminé": "done",
    "échec": "failed", "annulé": "cancelled", "en attente": "pending", "prête": "ready", "réussie": "succeeded",
    "bloquée": "blocked", "interrompue": "interrupted", "question posée": "question asked", "ouverte": "open",
    "répondue": "answered", "retirée": "withdrawn", "bloqué": "blocked", "abandonné": "abandoned",
    "à refaire": "needs rework", "À valider": "To review", "Bloqués": "Blocked", "livrée": "delivered",
    "INDÉPENDANTES": "INDEPENDENT", "attend une étape en panne": "waiting for a failed step",
    "en panne": "failed", "à faire": "to do", "fait": "done", "au backlog": "in backlog",

    "Demandes": "Requests", "Tickets de code": "Code tickets", "Découpages": "Decompositions", "Archives": "Archives",
    "Backlog des demandes": "Request backlog", "Filtrer": "Filter", "Tous les projets": "All projects",
    "Effacer les filtres": "Clear filters", "Demandes en cours": "Active requests", "Demande": "Request",
    "Ticket": "Ticket", "État": "Status", "Avancement": "Progress", "Priorité": "Priority", "Créé": "Created",
    "Chercher : numéro, titre, épopée…": "Search: number, title, epic…", "Chercher : demande, ticket, projet…": "Search: request, ticket, project…",
    "Regroupez les demandes par projet, puis créez, rattachez, modifiez ou détachez-les.": "Group requests by project, then create, attach, edit or detach them.",
    "＋ Nouveau projet": "＋ New project", "Créer le projet": "Create project",
    "Aucun projet ne correspond à ce filtre.": "No project matches this filter.", "PROJET": "PROJECT",
    "Aucune description pour ce projet.": "No description for this project.", "Dossier local": "Local folder",
    "Projet de regroupement — aucun dossier local": "Grouping project — no local folder", "Contexte MCP": "MCP context",
    "Aucun": "None", "Modifier le nom ou la description": "Edit name or description", "Enregistrer": "Save",
    "Demandes du projet": "Project requests", "Rattacher une demande existante…": "Attach an existing request…",
    "Détacher": "Detach", "Structure et informations du projet": "Project structure and details", "Chargement…": "Loading…",
    "Zone sensible": "Danger zone",
    "Supprimer le projet efface aussi toutes ses demandes, leurs étapes et leur historique.": "Deleting the project also deletes all its requests, their steps and their history.",
    "Supprimer le projet…": "Delete project…", "Demandes sans projet": "Requests without a project",
    "Sélectionnez un projet à gauche puis rattachez une demande, ou créez une nouvelle demande depuis ce projet.": "Select a project on the left, then attach a request, or create a new request from this project.",
    "Créer": "Create", "Enregistré": "Saved", "Projet créé": "Project created", "Projet modifié": "Project changed",
    "Demande rattachée": "Request attached", "Demande rattachée au projet": "Request attached to project",
    "Demande détachée — elle reste dans les demandes sans projet": "Request detached — it remains in requests without a project",
    "Projet supprimé": "Project deleted", "Suppression annulée": "Deletion cancelled",

    "En direct": "Live", "Livraisons & suites": "Deliveries & follow-ups", "Chiffres & santé": "Numbers & health",
    "Pause globale": "Global pause",
    "Coupe tous les projets d'un coup et décharge la carte graphique (Ollama et ComfyUI). Rien ne la rechargera tant que la pause dure.": "Stops every project at once and unloads the GPU (Ollama and ComfyUI). Nothing will reload it while the pause lasts.",
    "jusqu'à mon clic": "until I resume", "reprise dans 1 h": "resume in 1 h", "reprise dans 3 h": "resume in 3 h",
    "reprise à 12 h 30": "resume at 12:30", "reprise à 19 h": "resume at 19:00", "reprise à 22 h": "resume at 22:00",
    "reprise à demain 7 h": "resume tomorrow at 07:00", "⏸ PAUSE GLOBALE": "⏸ GLOBAL PAUSE",
    "à réparer": "to fix", "En panne": "Failed", "Ticket bloqué": "Blocked ticket", "⏸ Tout mettre en pause": "⏸ Pause everything",
    "Relance": "Retry mode", "manuel": "manual", "⏸ Mettre en pause": "⏸ Pause", "en marche": "running", "Ensuite": "Next",
    "sur la carte graphique": "on the GPU", "En ce moment :": "Now:",
    "le modèle écrit le code": "the model is writing code", "Contrôle du ticket": "Ticket check", "Référence": "Reference",
    "Plan (architecte)": "Plan (architect)", "Développeur": "Developer", "Tests du ticket": "Ticket tests",
    "Relecture auto": "Automatic review", "Non-régression": "Regression checks", "Relecteur IA": "AI reviewer",
    "Écran": "Screen", "Intégration": "Integration", "Demandes · direct et projets": "Requests · direct & projects",
    "au repos": "idle", "L'usine de code et les demandes avancent en même temps ; la carte graphique ne génère que pour une seule à la fois.": "The code factory and requests advance together; the GPU generates for only one at a time.",
    "Rien en cours.": "Nothing running.", "Analyse IA": "AI analysis", "Reprendre maintenant": "Resume now",
    "Remettre au backlog": "Move to backlog", "Corriger IA": "AI fix", "Au backlog": "In backlog",
    "Dernières livrées": "Latest deliveries", "Carte occupée": "GPU busy", "Carte graphique": "Graphics card",
    "⚠ mémoire presque pleine : un second modèle ne tiendra pas": "⚠ memory almost full: a second model will not fit",
    "Arrêter": "Stop", "Mémoire": "Memory", "Calcul": "Compute", "calme": "idle", "Programme": "Program",
    "Vider ComfyUI": "Clear ComfyUI", "Vider la carte (CG)": "Clear GPU memory", "Vue d'ensemble…": "Overview…",
    "Demander une analyse IA": "Request AI analysis", "Corriger avec l’IA": "Fix with AI",

    "Tout": "All", "Livré": "Delivered", "Décidé": "Decided", "Bloqué": "Blocked", "Changé": "Changed",
    "Tous les acteurs": "All actors", "Aucune décision en attente. Le fil des échanges est dans l'onglet « Fil ».": "No pending decision. The conversation thread is in the Thread tab.",
    "Aucun échange.": "No conversation yet.", "Envoyer": "Send", "Message général (pour un ticket précis, écris depuis sa page)": "General message (for a specific ticket, write from its page)",
    "À décider": "To decide", "Fil": "Thread", "Décision prise": "Decision made", "Question": "Question",
    "Aucune décision à prendre, rien en panne, rien à valider.": "No decision to make, nothing failed, nothing to review.",
    "Livrés aujourd'hui": "Delivered today", "Réussite": "Success rate", "à regarder": "to review",
    "Finis sans aide (10 derniers)": "Finished unaided (last 10)", "Livraisons": "Deliveries",
    "Demandes en panne": "Failed requests", "Voir le projet": "View project", "Rien de livré pour l'instant.": "Nothing delivered yet.",
    "Afficher 50 entrées de plus": "Show 50 more entries", "Les plus récentes d'abord": "Most recent first",

    "GOAL LEDGER · OBJECTIF → PREUVES → DÉCISION": "GOAL LEDGER · GOAL → EVIDENCE → DECISION",
    "OBJECTIF INITIAL — jamais remplacé par le Planner": "INITIAL GOAL — never replaced by the Planner",
    "en cours": "active", "livré": "delivered", "prêt à livrer": "delivery ready", "partiel": "partial",
    "Critères et preuves": "Criteria and evidence", "Ce que disent les faits": "What the facts say",
    "Sous-objectifs et branches actives": "Subgoals and active branches", "Sous-objectifs et branches": "Subgoals and branches",
    "Aucun sous-objectif pour l'instant. Les prochains écarts prouvés en créeront si nécessaire.": "No subgoal yet. Proven gaps will create one when needed.",
    "Aucun événement d'objectif.": "No goal event yet.", "Journal opérationnel": "Operational log",
    "Dernière observation :": "Last observation:", "Livraison :": "Delivery:",
    "critères établis": "criteria met", "tâches réussies": "tasks succeeded", "fichiers réels": "real files",
    "inspectés": "inspected", "validés": "validated", "écart(s) ouvert(s)": "open gap(s)",
    "Budgets consommés / restants": "Budgets used / remaining", "évaluation(s)": "evaluation(s)",
    "Sous-objectifs": "Subgoals", "profondeur": "depth", "temps": "time", "tokens": "tokens", "corrections": "corrections",
    "répétitions": "repetitions", "Arrêt :": "Stop rules:", "Critère :": "Criterion:", "obligatoire": "required",
    "facultatif": "optional", "valeur attendue :": "expected value:", "preuve attendue :": "expected evidence:",
    "condition d'arrêt :": "stop condition:", "Pourquoi :": "Why:", "Branche": "Branch",

    "Terminé : le résultat est livré.": "Done: the result is delivered.",
    "Plan de travail": "Work plan", "Spécification": "Specification", "Critères de réussite": "Success criteria",
    "Inconnues": "Unknowns", "Productions": "Outputs", "Demande": "Request", "Relecture": "Review",
    "Faire relire par des experts": "Have experts review it", "Un juge nomme des experts qui vérifient cette livraison.": "A judge appoints experts to check this delivery.",
    "Journal détaillé": "Detailed log", "Clique sur une étape pour voir son détail.": "Click a step to see its details.",
    "Ajouter ou changer quelque chose…": "Add or change something…", "Faire la suite": "Request a follow-up",
    "Une précision, une consigne…": "A clarification, an instruction…", "Reprendre le développement": "Continue development",
    "Ouvrir le point d'entrée": "Open entry point", "Télécharger le projet (zip)": "Download project (zip)",
    "Historique des versions": "Version history", "Copie de travail :": "Working copy:",
    "PROJET RÉCUPÉRABLE": "RECOVERABLE PROJECT", "PROJET RÉCUPERABLE": "RECOVERABLE PROJECT",
    "Réessayer": "Retry", "Relancer": "Retry step", "Relancer maintenant": "Retry now",
    "Fermer": "Close", "Retour au déroulé": "Back to timeline", "Retour": "Back",
    "Créée": "Created", "créé": "created", "créée": "created", "il y a": "ago",
    "Ouvrir": "Open", "Ouvrir le fichier": "Open file", "Voir le détail": "View details",

    "Écris d'abord ce qui ne va pas": "First describe what is wrong", "Écris d'abord ton commentaire": "Write your comment first",
    "Écris la demande pour reprendre le projet": "Write the request to continue the project",
    "Nouvelle version lancée depuis": "New version started from", "Nouvelle version de travail lancée depuis le projet existant": "New working version started from the existing project",
    "Demande supprimée": "Request deleted", "Le prompt est vide": "The prompt is empty",
    "Tâche relancée": "Task restarted", "Rien n'a été relancé": "Nothing was restarted",
    "Rattaché au projet": "Attached to project", "Retiré du projet": "Removed from project",
    "Nouvelle version lancée": "New version started", "Version suivante lancée": "Next version started",
    "Version lancée": "Version started", "Création de la version…": "Creating version…",
    "Voir l'ancien plan": "Show previous plan", "Masquer": "Hide", "Voir": "Show",
    "Reçu": "Received", "En cours…": "Working…", "Envoi…": "Sending…", "Créée": "Created",
    "sans projet": "no project", "Nouveauté": "Feature", "annulée": "cancelled", "validé": "accepted",
    "pas encore évalué": "not assessed yet", "aucune tâche": "no tasks", "fichiers réels ·": "real files ·",
    "inspectés ·": "inspected ·", "ne valide pas": "does not accept", "Refaire quand même": "Redo anyway",
    "· aucune en cours": "· none active",
    "Ne pas en tenir compte": "Ignore this review", "Projet récupérable": "Recoverable project",
    "📦 Télécharger le projet (.zip)": "📦 Download project (.zip)", "▶ Ouvrir le point d'entrée": "▶ Open entry point",
    "🕘 Historique des versions": "🕘 Version history", "Vue combinée des versions →": "Combined versions view →",
    "La nouvelle version repart des fichiers de ce projet, sans génération complète ; l'original reste conservé.": "The new version continues from this project's files, without a full regeneration; the original is kept.",
    "Objectif initial enregistré — original conservé tel quel": "Initial goal recorded — original kept verbatim",
    "L'objectif initial est repris de la demande sans être reformulé par le Planner.": "The initial goal is taken from the request without being rewritten by the Planner.",
    "Comprendre la demande et préparer le plan": "Understand the request and plan the work",
    "Versions :": "Versions:", "Faits marquants": "Key facts", "Objectif initial enregistré": "Initial goal recorded",
    "Blocage": "Blocker", "Juge": "Judge",
    "Fiches d’agent fondées sur les preuves. Une méthode n’est validée que par des missions réussies, attribuées et indépendantes.": "Evidence-based agent profiles. A method is validated only by successful, assigned and independent missions.",
    "Aucune fiche d’agent. Crée-la avec la CLI : usine agent-profile create …": "No agent profile yet. Create one with the CLI: usine agent-profile create …",
    "Retour aux agents": "Back to agents", "Fiche d’agent introuvable.": "Agent profile not found.",
    "Aucune mission observée.": "No mission observed.", "Aucune méthode pour cette fiche.": "No method for this profile.",
    "Méthodes": "Methods", "Missions observées": "Observed missions", "Historique des révisions": "Revision history",
    "Révision": "Revision", "Changement": "Change", "Conditions :": "Conditions:",
    "Capacités requises :": "Required capabilities:", "Manques :": "Gaps:",
    "hypothèse": "hypothesis", "expérimentée": "experimented", "validée": "validated",
    "réutilisable": "reusable", "contestée": "contested", "rejetée": "rejected",
    "non créditée": "uncredited",
    "Rien à faire : l'usine tourne seule.": "Nothing to do: the factory runs on its own.",
    "Aucune décision à prendre, rien en panne, rien à valider.": "No decision to make, nothing broken, nothing to validate.",
    "demande spéciale": "special request",
    "Modèles →": "Models →",
    "Compétences →": "Skills →",
    "Chiffres →": "Figures →",
    "à valider": "to validate",
    "Tout le pipeline est en pause": "The whole pipeline is paused",
    "attend la carte graphique": "waiting for the graphics card",
    "Attend que la demande qui a la carte ait fini": "Waiting for the request that holds the card to finish",
    "État du flux de l'usine": "Factory flow status",
    "Charge et mémoire de la carte graphique": "Graphics card load and memory",
    "Activité récente : journal et décisions": "Recent activity: journal and decisions",
    "Rechercher une production, un projet, une page (Ctrl+K)": "Search a production, a project, a page (Ctrl+K)",
    "Rechercher une production, un projet, une page…": "Search a production, a project, a page…",
    "Arrête l'usine puis la relance toute seule": "Stops the factory, then restarts it by itself",
    "Reprendre le pipeline maintenant": "Resume the pipeline now",
    "Priorité : 0 = très haute, 9 = basse": "Priority: 0 = highest, 9 = lowest",
    "0 (très haute)": "0 (highest)",
    "9 (basse)": "9 (lowest)",
    "Met toute l'usine en pause (demandes et tickets de code) : l'étape en cours se termine, rien de nouveau ne démarre. Les pauses par projet se règlent dans Fabrique.": "Pauses the whole factory (requests and code tickets): the running step finishes, nothing new starts. Per-project pauses are set in Factory.",
    "L'usine est en pause : aucune nouvelle étape ne démarre. Reprendre relance la file.": "The factory is paused: no new step starts. Resuming restarts the queue.",
    "Auto : quand le code de l'usine a changé, ce qui était en panne est retenté une fois. Manuel : seulement à ton clic.": "Auto: when the factory code has changed, what was broken is retried once. Manual: only on your click.",
    "Redémarrer maintenant": "Restart now",
    "Redémarrer quand même": "Restart anyway",
    "Rien n'est en cours : l'usine redémarre tout de suite.": "Nothing is running: the factory restarts right away.",
    "Livraison bloquée : un résultat n'a pas encore passé le contrôle qualité. Lancer l'inspection de l'image, puis relancer la livraison.": "Delivery blocked: a result has not yet passed quality control. Run the image inspection, then retry the delivery.",
    "La carte graphique était occupée par ComfyUI. Réessayer quand la carte est libre.": "The graphics card was busy with ComfyUI. Try again when the card is free.",
    "⚠ mémoire serrée": "⚠ tight memory",
    "⚠ mémoire presque pleine : un second modèle ne tiendra pas": "⚠ memory almost full: a second model will not fit",
    "⚠ un modèle et ComfyUI se disputent la carte": "⚠ a model and ComfyUI are fighting over the card",
    "Disponible": "Available",
    "Mesure des modèles en cours": "Measuring the models",
    "Mémoire presque pleine": "Memory almost full",
    "Carte graphique illisible": "Graphics card unreadable",
    "Chiffres & santé des 7 derniers jours.": "Figures & health over the last 7 days.",
    ": part des tickets livrés sans être bloqués ; c'est un état technique, pas un jugement sur le résultat.": ": share of tickets delivered without being blocked; a technical state, not a judgement on the result.",
    "(dans le détail par modèle) : l'essai a rendu une réponse exploitable, ce qui ne veut pas dire que le résultat est bon. Seul un verdict du juge ou du relecteur dit « bon » ; ces verdicts ne sont pas encore agrégés ici.": "(in the per-model detail): the attempt returned a usable answer, which does not mean the result is good. Only a verdict from the judge or the reviewer says “good”; these verdicts are not aggregated here yet.",
    "Faits enregistrés après livraison et rappels proposés au Planner. Aucun gain de réussite n’est déduit de ces compteurs.": "Facts recorded after delivery and reminders offered to the Planner. No gain in success is inferred from these counters.",
    "Jugé bon ?": "Judged good?",
    "Période": "Period",
    "Jugé bon": "Judged good",
    "Avec réserves": "With reservations",
    "À refaire": "To redo",
    "Mémoire cumulative": "Cumulative memory",
    "expérience(s) livrée(s)": "delivered experience(s)",
    "rappel(s) tracé(s)": "traced reminder(s)",
    "ticket(s) avec réutilisation": "ticket(s) with reuse",
    "compétence(s) suggérée(s)": "suggested skill(s)",
    "Livrés": "Delivered",
    "Détail par modèle et historique": "Per-model detail and history",
    "rien en attente": "nothing waiting",
    "aucun": "none",
    "Modèles utilisés": "Models used",
    "À faire": "To do",
    "Faits (total)": "Done (total)",
    "Validés par toi (7 j)": "Validated by you (7 d)",
    "Livrés sans blocage": "Delivered without blocking",
    "Verdicts du juge sur les tickets relus. C'est le seul chiffre qui dit si le résultat est": "Judge verdicts on reviewed tickets. It is the only figure that says whether the result is",
    "Plus de détails": "More details",
    "Modèles": "Models",
    "Compétences": "Skills",
    "Par rôle": "By role",
    "Par modèle": "By model",
    "Développeur": "Developer",
    "Planificateur": "Planner",
    "Rédacteur": "Writer",
    "Architecte": "Architect",
    "Relecteur": "Reviewer",
    "Découpeur": "Splitter",
    "Testeur d'écran": "Screen tester",
    "Juge du test": "Test judge",
    "écrit le code de chaque ticket (avec Aider)": "writes the code of each ticket (with Aider)",
    "transforme une demande en étapes ; prépare aussi les tickets de code": "turns a request into steps; also prepares the code tickets",
    "écrit la consigne détaillée d'un ticket et les contenus (storyboard, textes)": "writes the detailed brief of a ticket and the contents (storyboard, texts)",
    "fait le plan technique avant le code : fichiers à toucher, étapes, risques": "makes the technical plan before the code: files to touch, steps, risks",
    "relit le changement et le plan, répond ok ou ko avec les problèmes": "reviews the change and the plan, answers ok or ko with the problems",
    "redécoupe une demande trop grosse en demandes plus petites": "splits a request that is too big into smaller requests",
    "regarde la capture de l'écran du ticket (modèle qui voit les images)": "looks at the screenshot of the ticket (a model that sees images)",
    "vérifie qu'un test de ticket est juste avant de s'en servir": "checks that a ticket test is correct before using it",
    "Modèle utilisé :": "Model used:",
    "Utiliser ce modèle": "Use this model",
    "Ce que la boucle de tickets appelle vraiment :": "What the ticket loop really calls:",
    "Annoncé (littérature)": "Announced (literature)",
    "Modèle choisi": "Chosen model",
    "échantillon faible": "weak sample",
    "aucune donnée publiée saisie": "no published data entered",
    "…ici, ce que ça vaut chez moi": "…here, what it is worth on my side",
    "Les 2 meilleurs": "The 2 best",
    "pas de bench pour ce rôle": "no benchmark for this role",
    "(réglé dans usine.toml, section [models])": "(set in usine.toml, [models] section)",
    ", réglé dans usine.toml)": ", set in usine.toml)",
    "(clé": "(key",
    "Pour chaque rôle : le modèle utilisé, son taux de réussite sur": "For each role: the model used, its success rate over",
    "essais, le meilleur modèle selon mon banc et selon ce qui est annoncé ailleurs. Un pourcentage s'affiche avec le nombre d'essais et son intervalle : un écart qui se recouvre n'est pas une différence.": "attempts, the best model according to my benchmark and to what is announced elsewhere. A percentage is shown with the number of attempts and its interval: overlapping ranges are not a difference.",
    ": « Réponse valide » (ci-dessous) dit seulement que l'essai a rendu quelque chose d'exploitable.": ": “Valid answer” (below) only says that the attempt returned something usable.",
    "Moins de 20 essais : à confirmer par un nouveau banc": "Fewer than 20 attempts: to be confirmed by a new benchmark",
    "à venir": "upcoming",
    "pas encore découpée": "not split yet",
    "Ce qu'il fait": "What it does",
    "Constaté par l'usine": "Observed by the factory",
    "prêt": "ready",
    "jamais essayé": "never tried",
    "acceptés par le juge": "accepted by the judge",
    "Classement 3D constaté par l'usine": "3D ranking observed by the factory",
    "Désactiver les essais de nuit": "Disable night trials",
    "Verdicts acceptés": "Accepted verdicts",
    "sur ce genre de demande": "on this kind of request",
    "Encore à essayer": "Still to try",
    "Rien : chaque workflow a assez de verdicts récents.": "Nothing: every workflow has enough recent verdicts.",
    "Preuve du livrable": "Proof of delivery",
    "conformité non démontrée": "compliance not demonstrated",
    "Critères requis satisfaits :": "Required criteria met:",
    "· critères sans preuve :": "· criteria without proof:",
    "· preuves non rattachées :": "· proofs not attached:",
    "· références manquantes :": "· missing references:",
    "Ouvrir le dossier JSON": "Open the JSON folder",
    "Pourquoi ce plan ?": "Why this plan?",
    "＋ Ajouter un agent": "＋ Add an agent",
    "étape planifiée par le Planner": "step planned by the Planner",
    "Staffing décidé": "Staffing decided",
    "Spécification et critères": "Specification and criteria",
    "Propositions d'amélioration": "Improvement proposals",
    "(indépendantes tant qu'elles ne sont pas arbitrées)": "(independent until arbitrated)",
    "programmée": "scheduled",
    "Dernières productions": "Latest productions",
    "Ça avance.": "Making progress.",
    "tout va bien": "all good", "à regarder": "to look at", "à réparer": "to fix",
    /* 23/12 lot 1 « photos entrantes » */
    "Pourquoi cette photo est importante ?": "Why does this photo matter?",
    "Rapide (one shot)": "Fast (one shot)",
    "Analyse approfondie": "Deep analysis",
    "Tous les personnages": "All characters",
    "Personnages en particulier": "Particular characters",
    "Décor / arrière-plan à reprendre": "Setting / background to reuse",
    "Animal": "Animal",
    "Objet(s)": "Object(s)",
    "Autre": "Other",
    "Lesquels ? (ex. : celui de gauche…)": "Which ones? (e.g.: the one on the left…)",
    "Précisez…": "Please specify…",
    "Usage de la photo": "How to use the photo",
    "Ce qui compte dans cette photo": "What matters in this photo",
    "Fichiers entrants": "Incoming files"
  };

  const PATTERNS = [
    [/^(\d+) demandes?$/, (_, n) => `${n} request${n === "1" ? "" : "s"}`],
    [/^(\d+) demandes? · (\d+) en cours$/, (_, n, m) => `${n} request${n === "1" ? "" : "s"} · ${m} active`],
    [/^(\d+) projets?$/, (_, n) => `${n} project${n === "1" ? "" : "s"}`],
    [/^(\d+) tâches?$/, (_, n) => `${n} task${n === "1" ? "" : "s"}`],
    [/^Les (\d+) prochaines tâches$/, (_, n) => `Next ${n} tasks`],
    [/^(\d+) en file$/, (_, n) => `${n} queued`],
    [/^Voir les (\d+) autres$/, (_, n) => `Show ${n} more`],
    [/^(\d+) ticket\(s\) prêt\(s\) dans la file$/, (_, n) => `${n} ticket${n === "1" ? "" : "s"} ready in queue`],
    [/^(\d+) sujets? à traiter, dont (\d+) en panne$/, (_, n, m) => `${n} subject${n === "1" ? "" : "s"} to handle, ${m} failed`],
    [/^(\d+) entrée\(s\) affichée\(s\)$/, (_, n) => `${n} entries shown`],
    [/^(\d+) entrée\(s\) affichée\(s\) — les plus récentes d'abord$/, (_, n) => `${n} entries shown — most recent first`],
    [/^(\d+)\/(\d+) critères établis$/, (_, a, b) => `${a}/${b} criteria met`],
    [/^(\d+)\/(\d+) tâches · révision (\d+) ·/, (_, a, b, r) => `${a}/${b} tasks · revision ${r} ·`],
    [/^(\d+) résultats?$/, (_, n) => `${n} result${n === "1" ? "" : "s"}`],
    [/^(\d+) caractères$/, (_, n) => `${n} characters`],
    [/^(\d+) ticket\(s\) supprimé\(s\)$/, (_, n) => `${n} ticket${n === "1" ? "" : "s"} deleted`],
    [/^bloque (\d+) autres étapes$/, (_, n) => `blocks ${n} more step${n === "1" ? "" : "s"}`],
    [/^(.+) · essai (\d+) · depuis (.+)$/, (_, who, n, ago) => `${who} · attempt ${n} · for ${ago}`],
    [/^Fichiers : (.*)$/, (_, files) => `Files: ${files}`],
    [/^(.+) · (\d+) étapes faites sur (\d+) · une étape a échoué$/, (_, label, done, total) => `${label} · ${done} of ${total} steps done · one step failed`],
    [/^Au backlog \((\d+)\)$/, (_, n) => `In backlog (${n})`],
    [/^Relance (.+)$/, (_, name) => `Retry ${name}`],
    [/^Occupée par (.+)$/, (_, who) => `Busy with ${who}`],
    [/^([\d,]+) Go libres$/, (_, n) => `${n} GB free`],
    [/^([\d,]+) Go \/ ([\d,]+) Go$/, (_, a, b) => `${a} GB / ${b} GB`],
    [/^([\d,]+) Go$/, (_, n) => `${n} GB`],
    [/^le modèle écrit le code · (.+) · depuis (.+)$/, (_, model, ago) => `the model is writing code · ${model} · for ${ago}`],
    [/^Autres \((\d+) programmes?\)$/, (_, n) => `Other (${n} program${n === "1" ? "" : "s"})`],
    [/^Usine de code · (.+)$/, (_, name) => `Code factory · ${name}`],
    [/^Le pipeline travaille : carte graphique et processeur sont pris par (.+) et (.+)\.$/, (_, a, b) => `The pipeline is working: the GPU and CPU are busy with ${a} and ${b}.`],
    [/^Pas de ticket en cours \(attente \((.*)\)\)\.$/, (_, why) => `No ticket in progress (waiting (${why})).`],
    [/^(\d+) étapes? faites? sur (\d+)$/, (_, done, total) => `${done} of ${total} steps done`],
    [/^puis$/, () => "then"],
    [/^(\d+) élément\(s\)$/, (_, n) => `${n} item${n === "1" ? "" : "s"}`],
    [/^(.+?) · (\d+) étapes? faites? sur (\d+)$/, (_, label, done, total) => `${label} · ${done} of ${total} steps done`],
    [/^(\d+) tâche\(s\) faite\(s\)$/, (_, n) => `${n} step${n === "1" ? "" : "s"} done`]
    ,[/^(\d+) \/ (\d+) étapes faites$/, (_, a, b) => `${a} / ${b} steps done`],
    [/^(\d+) critère\(s\) ·$/, (_, n) => `${n} criteria ·`],
    [/^Budgets consommés \/ restants · (\d+) évaluation\(s\)$/, (_, n) => `Budgets used / remaining · ${n} evaluation${n === "1" ? "" : "s"}`],
    [/^Dernière observation : (.*)$/, (_, when) => `Last observation: ${when}`],
    [/^Journal opérationnel \((\d+)\)$/, (_, n) => `Operational log (${n})`],
    [/^Archive : (.*) · (\d+) octets · SHA-256 (.*)$/, (_, name, size, hash) => `Archive: ${name} · ${size} bytes · SHA-256 ${hash}`],
    [/^· créé (.*)$/, (_, when) => `· created ${when}`],
    [/^Rattacher à (.+)$/, (_, name) => `Attach to ${name}`],
    [/^Juge, passage (\d+) : à refaire$/, (_, n) => `Judge, round ${n}: needs rework`],
    [/^Juge, passage (\d+) : validé$/, (_, n) => `Judge, round ${n}: accepted`],
    [/^Blocage retenu \((.*)\) : (.*)$/, (_, who, text) => `Upheld blocker (${who}): ${text}`],
    [/^Blocage écarté \((.*)\) : (.*)$/, (_, who, text) => `Dismissed blocker (${who}): ${text}`],
    [/^(\d+) résultat\(s\)$/, (_, n) => `${n} result${n === "1" ? "" : "s"}`],
    [/^Sous-objectifs (\d+)\/(\d+) · profondeur (\d+)\/(\d+) · temps (.+?) · GPU (.+?) · tokens (.+?) · corrections (\d+)\/(\d+) · répétitions (\d+)\/(\d+)$/,
      (_, a, b, c, d, e, f, g, h, i, j, k) => `Subgoals ${a}/${b} · depth ${c}/${d} · time ${e} · GPU ${f} · tokens ${g} · corrections ${h}/${i} · repetitions ${j}/${k}`],
    [/^Nouvelle tâche : (.*)$/, (_, task) => `New task: ${task}`],
    [/^Juge : nouvelle relecture \((\d+)\)$/, (_, n) => `Judge: new review (${n})`],
    /* 23/12 audit : textes du cockpit, de la file, de la carte et des bandeaux */
    [/^depuis (\d{1,2}:\d{2}.*)$/, (_, t) => `since ${t}`],
    [/^depuis (\d+ ?(?:s|min|h|j)\b.*)$/, (_, t) => `for ${t}`],
    [/^Parmi les (\d+) prochaines : (\d+) prêtes?( \(la carte est occupée : elles passent dans l'ordre\))? · (\d+) après une étape précédente$/,
      (_, n, r, busy, a) => `Among the next ${n}: ${r} ready${busy ? " (the card is busy: they go in order)" : ""} · ${a} after a previous step`],
    [/^(.*) · priorité (\d+)( · prête, attend que la carte se libère| · prête| · attend l'étape précédente| · après l'étape précédente)?$/,
      (_, of, p, tail) => `${of} · priority ${p}${{ " · prête, attend que la carte se libère": " · ready, waits for the card to free up", " · prête": " · ready", " · attend l'étape précédente": " · waits for the previous step", " · après l'étape précédente": " · after the previous step" }[tail] || ""}`],
    [/^Carte (occupée|disponible|ComfyUI|réservée|mesure|inconnue)$/, (_, w) => `Card ${{ occupée: "busy", disponible: "available", ComfyUI: "ComfyUI", réservée: "reserved", mesure: "measuring", inconnue: "unknown" }[w]}`],
    [/^([\d,]+) Go libres$/, (_, n) => `${n.replace(",", ".")} GB free`],
    [/^(\d+) en attente : (.*)$/, (_, n, rest) => `${n} waiting: ${rest}`],
    [/^Occupée par (.*)$/, (_, x) => `Busy with ${x}`],
    [/^Réservée par (.*)$/, (_, x) => `Reserved by ${x}`],
    [/^ComfyUI fabrique (une image|une vidéo|un modèle 3D|un média|un son) pour l'usine$/, (_, w) => `ComfyUI is making ${{ "une image": "an image", "une vidéo": "a video", "un modèle 3D": "a 3D model", "un média": "a media item", "un son": "a sound" }[w]} for the factory`],
    [/^(\d+) sur la carte$/, (_, n) => `${n} on the card`],
    [/^(\d+) bloquées?$/, (_, n) => `${n} blocked`],
    [/^envoyée (.*)$/, (_, d) => `sent ${d}`],
    [/^image (\d+) sur (\d+)(.*)$/, (_, a, b, rest) => `image ${a} of ${b}${rest}`],
    [/^· fin estimée vers (.*)$/, (_, t) => `· estimated end around ${t}`],
    [/^(\d+)\/(\d+) fait\(s\)$/, (_, a, b) => `${a}/${b} done`],
    [/^([\d,]+) Go utilisés \/ ([\d,]+) Go$/, (_, a, b) => `${a.replace(",", ".")} GB used / ${b.replace(",", ".")} GB`],
    [/^(\d+) relevés? · un toutes les (\d+) s · hauteur = charge 0–100 %$/, (_, n, k) => `${n} reading${n === "1" ? "" : "s"} · one every ${k} s · height = load 0–100 %`],
    [/^((?:Refaire : )+)(.*)$/, (_, pre, rest) => "Redo: ".repeat(pre.split("Refaire").length - 1) + translate(rest)],
    [/^Applications · évolution · (.*)$/, (_, p) => `Applications · evolution · ${p}`],
    [/^(\d+) étapes? faites? sur (\d+) · ensuite : (.*)$/, (_, d, t, next) => `${d} of ${t} steps done · next: ${translate(next)}`],
    [/^⚠ « (.*) » a échoué\. (\d+) étapes? (?:restent?|reste) à faire : l'usine doit d'abord refaire un plan\.$/, (_, x, n) => `⚠ “${x}” failed. ${n} step${n === "1" ? "" : "s"} left to do: the factory must first redo a plan.`],
    [/^« (.*) » \(priorité (\d+)\) garde la carte jusqu'à sa fin$/, (_, x, p) => `“${x}” (priority ${p}) keeps the card until it finishes`],
    [/^(— )?En pause depuis (\S+) \(à ta demande\), reprise à ton clic\.?( Aucun ticket en cours, rien à finir : elle reprendra toute seule\.)?$/,
      (_, dash, t, tail) => `${dash || ""}Paused since ${t} (at your request), resumes on your click.${tail ? " No ticket running, nothing to finish: it will resume by itself." : ""}`],
    [/^Avancement estimé à (\d+) % · ≈ (.*) restantes?$/, (_, p, t) => `Estimated progress ${p} % · ≈ ${t} left`],
    [/^Voir le projet « (.*) »$/, (_, p) => `View project “${p}”`],
    [/^Charge de la carte graphique : (\d+) %$/, (_, n) => `Graphics card load: ${n} %`],
    [/^Mémoire de la carte occupée : (\d+) %$/, (_, n) => `Card memory used: ${n} %`],
    [/^Coupe ce qui est en cours : (.*)$/, (_, x) => `Cuts what is running: ${x}`],
    [/^Redémarrer quand même \?\n\nCeci sera coupé et repris plus tard :\n([\s\S]*)$/, (_, x) => `Restart anyway?\n\nThis will be cut and resumed later:\n${x}`],
    [/^Dernier redémarrage : (.*)\. Arrête l'usine puis la relance toute seule\.$/, (_, t) => `Last restart: ${t.replace(" à ", " at ")}. Stops the factory, then restarts it by itself.`],
    [/^Redémarrage en attente — (.*?)\.(?: Attend la fin de : (.*)\.| Rien en cours : il peut avoir lieu maintenant\.)$/, (m, reasons, waiting) => `Restart pending — ${reasons}.${waiting ? ` Waiting for: ${waiting}.` : " Nothing running: it can happen now."}`],
    [/^(\d+) livrés? \/ (\d+) traités? \(pas la qualité\)$/, (_, a, b) => `${a} delivered / ${b} processed (not the quality)`],
    [/^(\d+) livrés?, (\d+) bloqués? sur 7 jours\. Ce n'est ni la qualité du résultat ni le taux d'essais valides \(voir le détail par modèle\)\.$/, (_, a, b) => `${a} delivered, ${b} blocked over 7 days. This is neither the quality of the result nor the valid-attempt rate (see the per-model detail).`],
    [/^(\d+) sur 7 jours$/, (_, n) => `${n} over 7 days`],
    [/^Compétences rappelées : (.*)$/, (_, x) => `Recalled skills: ${x}`],
    [/^\(clé (\S+) du projet (\S+)\)$/, (_, k, pr) => `(key ${k} of project ${pr})`],
    [/^([\d.,]+) Go sur la carte$/, (_, n) => `${n} GB on the card`],
    [/^, réglé dans usine\.toml · séquence (.*)\)$/, (_, seq) => `, set in usine.toml · sequence ${seq.replace(", puis ", ", then ")})`],
    [/^⚠ Le meilleur résultat local \((.*)\) ne repose que sur (\d+) essais : refaire un banc avant de changer de modèle\.$/, (_, m, n) => `⚠ The best local result (${m}) rests on only ${n} attempts: run a new benchmark before changing model.`],
    [/^Durée médiane d'un essai, ([\d.]+) jetons\/s$/, (_, n) => `Median duration of an attempt, ${n} tokens/s`],
    [/^Fabrique (un modèle 3D|une vidéo|un résultat non identifié) à partir d'une image(?: \((.*)\))?( ; demande plusieurs vues de l'objet)?\.$/,
      (_, what, det, multi) => `Makes ${{ "un modèle 3D": "a 3D model", "une vidéo": "a video", "un résultat non identifié": "an unidentified result" }[what]} from an image${det ? ` (${det.replace("gris, sans couleur ni texture", "grey, no colour or texture").replace("texturé, dépliage UV, en couleur, carte de normales", "textured, UV unwrapped, coloured, normal map")})` : ""}${multi ? "; needs several views of the object" : ""}.`],
    [/^(\d+) entrée\(s\) image : (.*)$/, (_, n, x) => `${n} image input(s): ${x}`],
    [/^✓ installé : (.*)$/, (_, x) => `✓ installed: ${x}`],
    [/^(\d+) fichier\(s\) mesuré\(s\)$/, (_, n) => `${n} file(s) measured`],
    [/^Améliorations \((\d+) proposition\(s\), (\d+) version\(s\)\)$/, (_, a, b) => `Improvements (${a} proposal(s), ${b} version(s))`],
    [/^Inventaire des artefacts \((\d+)\)$/, (_, n) => `Artefact inventory (${n})`],
    [/^Toutes les productions \((\d+)\) →$/, (_, n) => `All productions (${n}) →`],
    [/^Voir l'ancien plan \((\d+) étapes?\)$/, (_, n) => `View the previous plan (${n} step${n === "1" ? "" : "s"})`],
    [/^tâche initiale · (.*)$/, (_, d) => `initial task · ${d}`],
    [/^· agent (\S+) · après (.*)$/, (_, a, x) => `· agent ${a} · after ${x}`],
    [/^· après (.*)$/, (_, x) => `· after ${x}`],
    [/^supervisor ([·—]) changement de stratégie après échec \(comparaison de deux essais\)$/, (_, d) => `supervisor ${d} change of strategy after a failure (comparison of two attempts)`],
    [/^« (.*) » a échoué : l'usine a refait un plan au lieu d'abandonner\.$/, (_, x) => `“${x}” failed: the factory redid a plan instead of giving up.`],
    [/^\((\d+) verdict\(s\) sur ce genre de demande, (\d+) voulus\)$/, (_, a, b) => `(${a} verdict(s) on this kind of request, ${b} wanted)`],
    [/^utilise une API payante : refusé$/, () => "uses a paid API: refused"],
    [/^format interface : l'usine ne sait lancer que le format API \(« Save \(API format\) » dans ComfyUI\)$/, () => "interface format: the factory can only run the API format (“Save (API format)” in ComfyUI)"],
    [/^Dossier (.*?)\. Lancer ComfyUI ne génère rien : seule l'usine envoie des travaux, un à la fois, sur la carte graphique\.$/, (_, d) => `Folder ${d}. Starting ComfyUI generates nothing: only the factory sends jobs, one at a time, to the graphics card.`]
  ];

  function getLang() {
    try {
      const saved = localStorage.getItem(KEY);
      if (saved === "en" || saved === "fr") return saved;
    } catch (_) { /* stockage indisponible */ }
    return (navigator.language || "").toLowerCase().startsWith("en") ? "en" : "fr";
  }

  function translate(raw) {
    if (getLang() !== "en" || !raw) return raw;
    const m = String(raw).match(/^(\s*)([\s\S]*?)(\s*)$/);
    const core = m[2];
    if (Object.prototype.hasOwnProperty.call(EN, core)) return m[1] + EN[core] + m[3];
    for (const [re, fn] of PATTERNS) {
      if (re.test(core)) return m[1] + core.replace(re, fn) + m[3];
    }
    return raw;
  }

  const originalText = new WeakMap();
  const originalAttrs = new WeakMap();
  const ATTRS = ["placeholder", "title", "aria-label"];
  const SKIP = "script, style, pre, [data-no-i18n]";

  function apply(root) {
    if (!root) root = document;
    const lang = getLang();
    const doc = root.ownerDocument || document;
    const walker = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
        const parent = node.parentElement;
        if (!parent || parent.closest(SKIP)) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const node of nodes) {
      if (!originalText.has(node)) originalText.set(node, node.nodeValue);
      const original = originalText.get(node);
      node.nodeValue = lang === "en" ? translate(original) : original;
    }
    const elements = root.querySelectorAll ? [root, ...root.querySelectorAll("[placeholder], [title], [aria-label]")] : [];
    for (const el of elements) {
      if (!el || (el.closest && el.closest(SKIP))) continue;
      let store = originalAttrs.get(el);
      if (!store) { store = {}; originalAttrs.set(el, store); }
      for (const attr of ATTRS) {
        if (!el.hasAttribute || !el.hasAttribute(attr)) continue;
        if (!(attr in store)) store[attr] = el.getAttribute(attr);
        el.setAttribute(attr, lang === "en" ? translate(store[attr]) : store[attr]);
      }
    }
  }

  function updateButton() {
    const b = document.getElementById("lang-toggle");
    if (!b) return;
    const en = getLang() === "en";
    b.textContent = en ? "FR" : "EN";
    b.title = en ? "Passer l'interface en français" : "Switch the interface to English";
    b.setAttribute("aria-label", b.title);
  }

  function setLang(lang) {
    try { localStorage.setItem(KEY, lang === "en" ? "en" : "fr"); } catch (_) { /* stockage indisponible */ }
    document.documentElement.lang = lang === "en" ? "en" : "fr";
    updateButton();
    apply(document);
    if (typeof window.render === "function") window.render();
    apply(document);
  }

  function init() {
    document.documentElement.lang = getLang();
    apply(document);
    updateButton();
    const b = document.getElementById("lang-toggle");
    if (b) b.addEventListener("click", () => setLang(getLang() === "en" ? "fr" : "en"));
  }

  window.UsineI18n = { getLang, setLang, translate, apply, locale: () => (getLang() === "en" ? "en-GB" : "fr-FR") };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
