// Parcours de démarrage — rendu de l'état dérivé fourni par /api/parcours.
// Aucun calcul de capacité ici : les faits viennent du serveur, les actions réutilisent les
// routes existantes (compositeur de l'Accueil) ou les trois gestes explicites du parcours.
(function () {
  "use strict";
  let lastState = null;
  const icon = (name, size = 16) => (window.UsineShell ? window.UsineShell.icon(name, size) : "");

  function stepHtml(step) {
    const mark = step.state === "fait" ? "✓" : step.state === "bloque" ? "!" : "○";
    const link = step.href ? ` <a class="ux-link" href="${esc(step.href)}">Ouvrir →</a>` : "";
    return `<li class="pc-step ${esc(step.state)}"><span class="pc-mark" aria-hidden="true">${mark}</span><div><b>${esc(step.title)}</b><span>${esc(step.detail || "")}${link}</span></div></li>`;
  }

  function hardwareLine(p) {
    return `<div class="pc-hw"><span class="pc-hw-ico">${icon("cpu", 15)}</span><span>${esc(p.hardware_text)}</span><a class="ux-link" href="#/ressources">Ressources →</a></div>`;
  }

  function domainCard(domain, p) {
    const chosen = Boolean(domain.chosen);
    const starter = chosen && domain.starter && p.brain && p.brain.ready;
    const button = starter
      ? `<button type="button" class="primary small" data-parcours-use="${esc(domain.id)}">Préparer la mission</button>`
      : chosen && domain.state !== "disponible"
        ? `<a class="pc-link-button" href="#/components">Voir les compétences →</a>`
        : chosen
          ? '<span class="pc-wait">Le cerveau de l’Usine doit d’abord être prêt.</span>'
          : `<button type="button" class="ghost small" data-parcours-choose="${esc(domain.id)}">Choisir cette piste</button>`;
    return `<article class="pc-domain pc-state-${esc(domain.state)}${chosen ? " chosen" : ""}">
      <div class="pc-domain-top"><span class="pc-domain-state">${esc(domain.state_label)}</span>${chosen ? '<span class="pc-chosen">Votre piste</span>' : ""}</div>
      <div class="pc-domain-title">${icon(domain.icon || "spark", 18)}<h3>${esc(domain.title)}</h3></div>
      <p>${esc(domain.summary)}</p>
      <div class="pc-domain-reason" title="${esc(domain.reason)}">${esc(domain.reason)}</div>
      <div class="pc-domain-foot"><span class="pc-cap" title="${esc(domain.capability)}">${esc(domain.capability_title || domain.capability)}</span>${button}</div>
    </article>`;
  }

  function nextAction(p) {
    const action = p.next_action || {};
    if (action.kind === "scan") {
      return `<div class="pc-next pc-next-scan"><div><span class="pc-kicker">Première étape</span><b>${esc(action.label)}</b><p>L’Usine lit son matériel et interroge seulement les fournisseurs déjà enregistrés. Rien n’est téléchargé, installé ou lancé.</p></div><button type="button" class="primary" data-parcours-action="scan">${icon("flask", 16)} Analyser mon environnement</button></div>`;
    }
    if (action.kind === "setup_brain") {
      return `<div class="pc-next pc-next-blocked"><div><span class="pc-kicker">Prochaine étape</span><b>${esc(action.label)}</b><p>${esc(action.reason || "")}</p></div><a class="pc-link-button primary" href="${esc(action.href || "#/models")}">Ouvrir les modèles →</a></div>`;
    }
    if (action.kind === "choose") {
      return `<div class="pc-next"><div><span class="pc-kicker">Prochaine étape</span><b>Choisir une première piste</b><p>Les cartes ci-dessous disent ce qui est déjà prêt sur cette machine. Vous restez libre : aucune piste n’est imposée.</p></div></div>`;
    }
    if (action.kind === "setup_capability") {
      return `<div class="pc-next pc-next-blocked"><div><span class="pc-kicker">Prochaine étape</span><b>${esc(action.label)}</b><p>${esc(action.reason || "")}</p></div><a class="pc-link-button" href="${esc(action.href || "#/components")}">Voir les compétences →</a></div>`;
    }
    if (action.kind === "start") {
      return `<div class="pc-next pc-next-ready"><div><span class="pc-kicker">Prochaine étape</span><b>${esc(action.label)}</b><p>Le point de départ sera placé dans le compositeur ci-dessous. Vous pourrez le relire et le modifier avant de l’envoyer.</p></div><button type="button" class="primary" data-parcours-use="${esc(action.domain_id)}">${icon("send", 15)} Préparer ma première mission</button></div>`;
    }
    return "";
  }

  function html(p) {
    lastState = p || null;
    if (!p) return "";
    if (p.first_result && !p.scan_required) {
      const r = p.first_result;
      return `<section class="ux-panel pc-panel pc-compact pc-complete">
        <div class="pc-compact-main"><span class="pc-kicker">Parcours de démarrage</span><b>Première réalisation acquise</b><span>« ${esc(r.title)} » a déjà produit un artefact vérifiable. Le parcours ne vous demande pas de refaire ce travail.</span></div>
        <div class="pc-head-actions"><a class="ux-link" href="#/parcours">Parcours complet →</a><a class="pc-link-button" href="${esc(r.href)}">Ouvrir le résultat →</a></div>
      </section>`;
    }
    if (p.deferred_at) {
      return `<section class="ux-panel pc-panel pc-compact">
        <div class="pc-compact-main"><span class="pc-kicker">Parcours de démarrage</span><b>Parcours mis de côté</b><span>Vous pouvez continuer librement vos missions. Reprenez ce guide quand vous le souhaitez ; aucune étape n’est perdue.</span></div>
        <div class="pc-head-actions"><a class="ux-link" href="#/parcours">Parcours complet →</a><button type="button" class="ghost small" data-parcours-action="reprendre">Reprendre le parcours</button></div>
      </section>`;
    }
    if (p.scan_required) {
      const stale = p.inventory_stale ? '<div class="pc-warning">Le registre des outils a changé depuis la dernière analyse : elle doit être refaite.</div>' : "";
      return `<section class="ux-panel pc-panel pc-start">
        <div class="pc-head"><div><span class="pc-kicker">Parcours de démarrage</span><h2>Commencez par ce que votre Usine possède déjà</h2><p>Pas besoin de connaître l’IA locale avant de commencer. Nous allons d’abord regarder votre matériel et les outils réellement disponibles, puis vous proposer une piste adaptée.</p></div><div class="pc-head-actions"><a class="ux-link" href="#/parcours">Parcours complet →</a></div></div>
        ${hardwareLine(p)}${stale}
        <div class="pc-start-actions"><button type="button" class="primary" data-parcours-action="scan">${icon("flask", 16)} Analyser mon environnement</button><button type="button" class="ghost" data-parcours-action="reporter">Plus tard</button><span class="small off">Aucun téléchargement, aucune installation, aucun lancement de production.</span></div>
        <div class="pc-trust"><span><i class="pc-dot"></i> Ce qui est mesuré</span><span>matériel détecté · disponibilité des fournisseurs · résultat d’un ticket</span></div>
      </section>`;
    }
    const chapter1 = (p.chapters || []).find((c) => c.id === "decouvrir");
    const chapter3 = (p.chapters || []).find((c) => c.id === "premiere-realisation");
    const ready = (p.domains || []).filter((d) => d.state === "disponible").length;
    const brainText = p.brain && p.brain.ready
      ? `<span class="pc-ok">${icon("check", 16)} Fournisseur de planification disponible</span><span>${esc(p.brain.reason || "")}</span>`
      : `<span class="pc-warn">${icon("alert", 16)} Planificateur non disponible</span><span>${esc((p.brain && p.brain.reason) || "")}</span>`;
    const domains = (p.domains || []).map((d) => domainCard(d, p)).join("");
    return `<section class="ux-panel pc-panel pc-active">
      <div class="pc-head"><div><span class="pc-kicker">Parcours de démarrage</span><h2>Construire votre Usine, une preuve à la fois</h2><p>Vous voyez ici ce que l’Usine peut réellement faire sur cette machine, pas une liste de promesses. Choisissez une piste, obtenez un premier résultat, puis laissez vos usages guider la suite.</p></div><div class="pc-head-actions"><a class="ux-link" href="#/parcours">Parcours complet →</a><button type="button" class="ghost small" data-parcours-action="scan">Réanalyser</button><button type="button" class="ghost small" data-parcours-action="reporter">Plus tard</button></div></div>
      ${hardwareLine(p)}
      <div class="pc-meta-row"><span class="pc-meta-ok">${icon("check", 15)} ${esc(ready)} piste(s) prête(s)</span><span class="pc-meta">Analyse : ${esc(p.inventory_checked_at ? when(p.inventory_checked_at) : "à refaire")}</span></div>
      ${nextAction(p)}
      <div class="pc-overview-grid">
        <div class="pc-progress-card">
          <span class="pc-kicker">Chapitre 1 · ${esc(chapter1 ? chapter1.title : "Bienvenue dans votre Usine")}</span>
          <ul class="pc-steps">${chapter1 ? chapter1.steps.map(stepHtml).join("") : ""}</ul>
        </div>
        <div class="pc-progress-card">
          <span class="pc-kicker">Chapitre 2 · ${esc((p.chapters || []).find((c) => c.id === "cerveau")?.title || "Donner un cerveau à votre Usine")}</span>
          <div class="pc-brain">${brainText}</div>
          <p class="pc-small">Planifier n’est pas produire : un modèle de langage prépare les étapes, les fournisseurs de production restent vérifiés séparément.</p>
          ${p.brain && !p.brain.ready ? '<a class="ux-link" href="#/models">Ouvrir les modèles →</a>' : ""}
        </div>
      </div>
      <div class="pc-domains-head"><div><span class="pc-kicker">Chapitre 3 · ${esc(chapter3 ? chapter3.title : "Votre première réalisation")}</span><h3>Choisissez ce qui vous donne envie de commencer</h3></div><span class="pc-count">${esc(ready)} prête(s) sur ${esc((p.domains || []).length)} après vérification</span></div>
      <div class="pc-domains">${domains}</div>
      <div class="pc-result-target">
        <span class="pc-kicker">Ce qui comptera comme première réussite</span>
        <ul class="pc-steps">${chapter3 ? chapter3.steps.map(stepHtml).join("") : ""}</ul>
      </div>
      <div class="pc-trust"><span><i class="pc-dot"></i> Une étape n’est jamais une capacité</span><span>Seuls un fournisseur vérifié et un résultat réel débloquent la suite. Les suggestions restent des recommandations.</span></div>
    </section>`;
  }

  function forget() {
    const studio = window.UsineStudio;
    if (studio && studio.cache) { delete studio.cache.parcours; delete studio.cache.act; }
  }

  function startFromDomain(domainId) {
    const p = lastState;
    const domain = p && (p.domains || []).find((d) => d.id === domainId);
    const starter = domain && domain.starter;
    const form = document.querySelector('[data-composer="home"]');
    if (!starter || !form) { toast("Le point de départ n’est pas disponible."); return; }
    const area = form.elements.text;
    area.value = starter.prompt;
    area.dispatchEvent(new Event("input", { bubbles: true }));
    if (form.elements.line) form.elements.line.value = starter.line || "";
    if (form.elements.files) {
      if (starter.accept) form.elements.files.setAttribute("accept", starter.accept);
      else form.elements.files.removeAttribute("accept");
    }
    form.scrollIntoView({ block: "center" });
    area.focus({ preventScroll: true });
    toast(starter.needs_file ? "Point de départ placé : joignez le fichier demandé, relisez, puis lancez." : "Point de départ placé : relisez-le puis lancez quand vous êtes prêt.");
  }

  // ------------------------------------------------------------ le grand parcours
  function avHeroHtml(p) {
    const stage = p.stage || {};
    const next = stage.next;
    const progress = next ? stage.progress_percent || 0 : 100;
    const tools = ((p.progress || {}).usine || {}).operational_tools;
    return `<section class="av-hero">
      <div class="av-hero-top">
        <div>
          <span class="av-kicker">Progression de l’Usine · stade ${esc(stage.number || 1)} sur ${esc(stage.total || 7)}</span>
          <h2>${esc(stage.label || "Atelier en éveil")}</h2>
          <p>${esc(stage.motto || "")}</p>
        </div>
        <div class="av-hero-numbers">
          <div><b>${esc(stage.ready_domains || 0)}/${esc(stage.total_domains || 6)}</b><span>capacité(s) prête(s)</span></div>
          <div><b>${esc(tools == null ? "—" : tools)}</b><span>outil(s) vérifié(s)</span></div>
          <div><b>${stage.brain_ready ? "Prêt" : "Non"}</b><span>planificateur local</span></div>
        </div>
      </div>
      <div class="av-stage-line"><div class="av-bar"><i style="width:${progress}%"></i></div><span>${next ? `Prochain palier : ${esc(next.label)} · ${esc(next.value)}/${esc(next.target)}` : "Stade maximal atteint"}</span></div>
      <div class="av-hero-bottom"><span class="av-next-inline">${esc(stage.note || "")}</span></div>
    </section>`;
  }

  function avNextAction(p) {
    const action = p.next_action || {};
    const nextChapter = (p.chapters || []).find((chapter) => chapter.status !== "termine");
    if (action.kind === "done") {
      return nextChapter
        ? `<div class="pc-next pc-next-ready"><div><span class="pc-kicker">Prochain chapitre</span><b>${esc(nextChapter.title)}</b><p>${esc(nextChapter.objective)}</p></div><a class="pc-link-button" href="#/missions">Lancer une mission →</a></div>`
        : `<div class="pc-next pc-next-ready"><div><span class="pc-kicker">Parcours accompli</span><b>Tous les chapitres sont terminés</b><p>Votre histoire continue avec vos propres missions et les missions que vous choisissez.</p></div><a class="pc-link-button" href="#/missions">Créer la suite →</a></div>`;
    }
    if (action.kind === "scan") {
      return `<div class="pc-next pc-next-scan"><div><span class="pc-kicker">Prochaine étape</span><b>${esc(action.label)}</b><p>Lire le matériel et vérifier les fournisseurs déjà enregistrés. Aucun téléchargement, aucune installation.</p></div><button type="button" class="primary" data-parcours-action="scan">${icon("flask", 16)} Analyser mon environnement</button></div>`;
    }
    if (action.kind === "setup_brain") {
      return `<div class="pc-next pc-next-blocked"><div><span class="pc-kicker">Prochaine étape</span><b>${esc(action.label)}</b><p>${esc(action.reason || "")}</p></div><a class="pc-link-button" href="${esc(action.href || "#/models")}">Ouvrir les modèles →</a></div>`;
    }
    if (action.kind === "setup_capability") {
      return `<div class="pc-next pc-next-blocked"><div><span class="pc-kicker">Prochaine étape</span><b>${esc(action.label)}</b><p>${esc(action.reason || "")}</p></div><a class="pc-link-button" href="${esc(action.href || "#/components")}">Voir les compétences →</a></div>`;
    }
    if (action.kind === "choose") {
      return `<div class="pc-next"><div><span class="pc-kicker">Prochaine étape</span><b>Choisir une première piste</b><p>L’Accueil présente les six pistes avec leur état réel sur cette machine.</p></div><a class="pc-link-button" href="#/">Choisir sur l’Accueil →</a></div>`;
    }
    if (action.kind === "start") {
      return `<div class="pc-next pc-next-ready"><div><span class="pc-kicker">Prochaine étape</span><b>${esc(action.label)}</b><p>Le point de départ se prépare depuis l’Accueil, dans le compositeur existant.</p></div><a class="pc-link-button" href="#/">Préparer sur l’Accueil →</a></div>`;
    }
    return "";
  }

  function avChaptersHtml(p) {
    const labels = { termine: "Terminé", en_cours: "En cours", a_venir: "À venir" };
    const badges = (p.achievements || []).map((badge) =>
      `<span class="av-badge${badge.unlocked ? " unlocked" : " locked"}" title="${esc(badge.description)}">${icon(badge.icon || "spark", 14)} ${esc(badge.title)}</span>`
    ).join("");
    const chapters = (p.chapters || []).map((chapter) => {
      const steps = (chapter.steps || []).map((step) => {
        const mark = step.state === "fait" ? "✓" : step.state === "bloque" ? "!" : "○";
        const link = step.href ? ` <a class="ux-link" href="${esc(step.href)}">Ouvrir →</a>` : "";
        return `<li class="av-step ${esc(step.state)}"><span class="av-step-mark">${mark}</span><div><b>${esc(step.title)}</b><span>${esc(step.detail || "")}${link}</span></div></li>`;
      }).join("");
      return `<details class="av-chapter ch-${esc(chapter.status)}${chapter.optional ? " optional" : ""}"${chapter.status === "en_cours" ? " open" : ""}>
        <summary><span class="av-ch-num">${String(chapter.number || 0).padStart(2, "0")}</span><span class="av-ch-main"><b>${esc(chapter.title)}</b><span>${esc(chapter.objective || "")}</span></span><span class="av-ch-status">${esc(labels[chapter.status] || chapter.status)}${chapter.optional ? " · facultatif" : ""}</span></summary>
        <div class="av-ch-body"><ul class="av-steps">${steps}</ul><div class="av-reward">${icon("spark", 14)} <span><b>Ce que cela vous apporte :</b> ${esc(chapter.reward || "")}</span></div></div>
      </details>`;
    }).join("");
    const story = p.story || {};
    return `<section class="av-section">
      <div class="av-section-head"><div><span class="av-kicker">Votre progression · histoire principale</span><h2>Les chapitres de votre Atelier</h2><p>Chaque chapitre s’ouvre sur une preuve réelle. Les chapitres marqués « facultatif » sont des branches à explorer librement — vous n’êtes jamais obligé de toutes les suivre.</p></div><span class="av-count">${esc(story.chapters_done || 0)}/${esc(story.chapters_total || chapters.length)} terminé(s)</span></div>
      <div class="av-badges av-badges-user">${badges}</div>
      <div class="av-chapters">${chapters}</div>
    </section>`;
  }

  function avQuestCard(quest) {
    const progress = quest.progress || {};
    const evidence = (quest.evidence || []).map((item) => `<a href="${esc(item.href)}">${esc(item.title)}</a>`).join(" · ");
    const action = quest.status === "en_cours"
      ? `<button type="button" class="ghost small" data-av-quest-action="abandonner" data-av-quest-id="${esc(quest.id)}">Abandonner</button>`
      : quest.status === "abandonnee"
        ? `<button type="button" class="ghost small" data-av-quest-action="reprendre" data-av-quest-id="${esc(quest.id)}">Reprendre</button>`
        : "";
    return `<article class="av-quest q-${esc(quest.status)}">
      <div class="av-quest-top"><span class="av-quest-domain">${icon("folder", 14)} ${esc(quest.domain_title)}</span><span class="av-quest-state">${esc(quest.status_label)}</span></div>
      <h3>${esc(quest.title)}</h3>
      <div class="av-quest-progress"><div class="av-bar"><i style="width:${esc(progress.percent || 0)}%"></i></div><span>${esc(progress.done || 0)}/${esc(progress.target || quest.target_results || 1)} résultat(s) vérifié(s)</span></div>
      ${evidence ? `<div class="av-quest-evidence"><b>Preuves :</b> ${evidence}</div>` : `<div class="av-quest-evidence muted">Aucun nouveau résultat vérifié pour cette mission pour l’instant.</div>`}
      ${action ? `<div class="av-quest-actions">${action}</div>` : ""}
    </article>`;
  }

  function avQuestsHtml(p) {
    const quests = p.quests || [];
    const suggestions = p.suggestions || [];
    const domains = (p.domains || []).filter((domain) => domain.state === "disponible");
    const form = domains.length ? `<form class="av-quest-form" data-av-quest-form>
        <div class="av-form-head"><span class="av-kicker">Écrire une mission personnelle</span><span class="small off">Validée par de nouvelles preuves uniquement</span></div>
        <label>Titre<input name="title" type="text" maxlength="160" required placeholder="Ex. : réaliser une affiche pour mon atelier"></label>
        <label>Piste<select name="domain_id">${domains.map((domain) => `<option value="${esc(domain.id)}">${esc(domain.title)}</option>`).join("")}</select></label>
        <label>Objectif<select name="target_results"><option value="1">1 résultat vérifié</option><option value="2">2 résultats vérifiés</option><option value="3">3 résultats vérifiés</option></select></label>
        <button type="submit" class="primary small">${icon("spark", 14)} Ajouter cette mission</button>
      </form>` : `<div class="av-empty-note">Aucune piste n’est encore prête pour une mission personnelle. Terminez le chapitre 1 ou 2 pour en ouvrir une.</div>`;
    const suggestionHtml = suggestions.map((suggestion) => `<article class="av-suggestion">
        <div class="av-quest-top"><span class="av-kicker">Suggestion de l’Usine</span><span class="av-suggest-badge">${icon("spark", 13)} proposée</span></div>
        <h3>${esc(suggestion.title)}</h3>
        <p>${esc(suggestion.description)}</p>
        <div class="av-suggest-why">${esc(suggestion.why || "")}</div>
        <div class="av-suggest-actions"><button type="button" class="primary small" data-av-suggestion="${esc(suggestion.id)}" data-av-suggestion-action="accepter">Accepter</button><button type="button" class="ghost small" data-av-suggestion="${esc(suggestion.id)}" data-av-suggestion-action="refuser">Refuser</button></div>
      </article>`).join("");
    return `<section class="av-section av-quests-section">
      <div class="av-section-head"><div><span class="av-kicker">Missions secondaires</span><h2>Vos objectifs libres</h2><p>Une mission secondaire est un objectif que vous choisissez : elle n’est jamais imposée. L’Usine peut vous en proposer lorsqu’une capacité vérifiée n’a pas encore été utilisée. Les preuves restent les tickets terminés et leurs artefacts.</p></div><span class="av-count">${esc((p.quest_summary || {}).active || 0)} active(s)</span></div>
      ${quests.length ? `<div class="av-quests">${quests.map(avQuestCard).join("")}</div>` : `<div class="av-empty-note">Aucune mission secondaire pour l’instant. Inventez-en une ci-dessous, ou acceptez une suggestion de l’Usine.</div>`}
      <div class="av-quests-grid">
        <div><h3>Propositions de l’Usine</h3>${suggestionHtml || `<div class="av-empty-note">Aucune suggestion pour l’instant : les pistes déjà explorées ou déjà confiées ne sont pas reproposées.</div>`}</div>
        <div>${form}</div>
      </div>
    </section>`;
  }

  async function parcoursView() {
    const root = UX.mount("parcours", () => `${UX.region("head")}<div class="ux-stack">${UX.region("hero")}${UX.region("next")}${UX.region("chapters")}${UX.region("quests")}</div>`);
    const p = await window.UsineStudio.D.parcours();
    UX.fill(root, "head", UX.head("Parcours", "L’histoire de votre Atelier s’écrit avec des preuves réelles : un fournisseur vérifié, un ticket terminé, un artefact. Choisissez votre route ; aucune branche n’est obligatoire.", `<button type="button" class="ghost small" data-av-refresh>Actualiser</button><a class="ux-link" href="#/">Accueil →</a>`));
    if (!p) {
      UX.fill(root, "hero", UX.panel("Parcours indisponible", UX.empty("Le parcours n’a pas pu être lu pour l’instant."), {}));
      UX.fill(root, "next", ""); UX.fill(root, "chapters", ""); UX.fill(root, "quests", "");
      return;
    }
    UX.fill(root, "hero", avHeroHtml(p));
    UX.fill(root, "next", avNextAction(p));
    UX.fill(root, "chapters", avChaptersHtml(p));
    UX.fill(root, "quests", avQuestsHtml(p));
  }

  document.addEventListener("click", async (ev) => {
    const refresh = ev.target.closest("[data-av-refresh]");
    if (refresh) { refresh.disabled = true; forget(); await render(); return; }
    const questButton = ev.target.closest("[data-av-quest-action]");
    if (questButton) {
      ev.preventDefault();
      questButton.disabled = true;
      try {
        await api(`/api/parcours/quetes/${encodeURIComponent(questButton.dataset.avQuestId)}`, { action: questButton.dataset.avQuestAction });
        forget();
        await render();
      } catch (error) { if (!isStale(error)) toast(String((error && error.message) || error)); questButton.disabled = false; }
      return;
    }
    const suggestionButton = ev.target.closest("[data-av-suggestion]");
    if (suggestionButton) {
      ev.preventDefault();
      suggestionButton.disabled = true;
      try {
        await api(`/api/parcours/suggestions/${encodeURIComponent(suggestionButton.dataset.avSuggestion)}`, { action: suggestionButton.dataset.avSuggestionAction });
        forget();
        await render();
      } catch (error) { if (!isStale(error)) toast(String((error && error.message) || error)); suggestionButton.disabled = false; }
    }
  });

  document.addEventListener("submit", async (ev) => {
    const form = ev.target.closest("[data-av-quest-form]");
    if (!form) return;
    ev.preventDefault();
    const data = new FormData(form);
    const title = String(data.get("title") || "").trim();
    if (!title) { toast("Donnez un titre à votre mission."); return; }
    const button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    try {
      await api("/api/parcours/quetes", {
        title, domain_id: String(data.get("domain_id") || "*"), target_results: Number(data.get("target_results") || 1),
      });
      forget();
      await render();
    } catch (error) {
      if (!isStale(error)) toast(String((error && error.message) || error));
      if (button) button.disabled = false;
    }
  });

  document.addEventListener("click", async (ev) => {
    const use = ev.target.closest("[data-parcours-use]");
    if (use) { ev.preventDefault(); startFromDomain(use.dataset.parcoursUse); return; }
    const choose = ev.target.closest("[data-parcours-choose]");
    const action = ev.target.closest("[data-parcours-action]");
    if (!choose && !action) return;
    ev.preventDefault();
    const button = choose || action;
    const kind = choose ? "choose" : action.dataset.parcoursAction;
    const original = button.innerHTML;
    button.disabled = true;
    if (kind === "scan") button.innerHTML = '<span class="spin"></span> Analyse en cours…';
    try {
      if (kind === "scan") await api("/api/parcours/analyser", {});
      else if (kind === "choose") await api("/api/parcours/choisir", { domain_id: choose.dataset.parcoursChoose });
      else await api("/api/parcours/choisir", { action: kind });
      forget();
      await render();
    } catch (e) {
      if (!isStale(e)) toast(String((e && e.message) || e));
      button.disabled = false; button.innerHTML = original;
    }
  });

  window.UsineParcours = { html, view: parcoursView };
  window.UsineStudio = window.UsineStudio || { spaces: {} };
  window.UsineStudio.spaces = Object.assign(window.UsineStudio.spaces || {}, { parcours: parcoursView });
})();
