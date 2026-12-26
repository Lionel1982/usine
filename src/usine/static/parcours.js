// Parcours de démarrage — rendu de l'état dérivé fourni par /api/parcours.
// Aucun calcul de capacité ici : les faits viennent du serveur, les actions réutilisent les
// routes existantes (compositeur de l'Accueil) ou les trois gestes explicites du parcours.
(function () {
  "use strict";
  let lastState = null;
  let pendingPrefill = null;
  let pendingChoice = false;
  let skillSearch = null;
  let skillSearchPoll = null;
  const icon = (name, size = 16) => (window.UsineShell ? window.UsineShell.icon(name, size) : "");
  const howtoHtml = (howto, opts) => (window.UX && window.UX.howtoHtml ? window.UX.howtoHtml(howto, opts) : "");
  const howtoPrimary = (primary, validation) => (window.UX && window.UX.howtoPrimaryHtml ? window.UX.howtoPrimaryHtml(primary, validation) : "");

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

  function choiceStepHtml(chapter, p, step) {
    if (chapter.id !== "decouvrir" || step.id !== "choice" || chapter.status === "termine") return "";
    const chosen = (p.domains || []).some((domain) => domain.chosen);
    if (chosen) return "";
    const cards = (p.domains || []).map((domain) => domainCard(domain, p)).join("");
    const defer = p.deferred_at
      ? '<button type="button" class="ghost small" data-parcours-action="reprendre">Reprendre le parcours</button>'
      : '<button type="button" class="ghost small" data-parcours-action="reporter">Mettre le parcours de côté</button>';
    return `<div id="av-choice" class="av-choice" tabindex="-1">
      <p class="av-choice-note"><b>Choisir une piste enregistre une préférence, pas une installation.</b> L’étape « Choisir une première piste » sera cochée et le chapitre 1 terminé s’il ne reste rien d’autre. Rien n’est envoyé, aucune mission n’est lancée, et le nombre de capacités prêtes de l’Usine ne change pas.</p>
      <div class="pc-domains">${cards}</div>
      <div class="av-choice-foot">${defer}</div>
    </div>`;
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

  async function domainState(domainId) {
    let p = lastState;
    if (!p || !(p.domains || []).some((d) => d.id === domainId && d.starter)) {
      const D = window.UsineStudio && window.UsineStudio.D;
      if (D && D.parcours) p = await D.parcours().catch(() => p);
    }
    return p && (p.domains || []).find((d) => d.id === domainId);
  }

  function applyPendingPrefill() {
    if (!pendingPrefill) return false;
    const form = document.querySelector('[data-composer="home"]');
    if (!form) return false;
    const area = form.elements.text;
    area.value = pendingPrefill.prompt;
    area.dispatchEvent(new Event("input", { bubbles: true }));
    if (form.elements.line) form.elements.line.value = pendingPrefill.line || "";
    if (form.elements.files) {
      if (pendingPrefill.accept) form.elements.files.setAttribute("accept", pendingPrefill.accept);
      else form.elements.files.removeAttribute("accept");
    }
    form.scrollIntoView({ block: "center" });
    area.focus({ preventScroll: true });
    const message = pendingPrefill.validation
      ? `Demande préparée. Validation : ${pendingPrefill.validation}`
      : pendingPrefill.needFile
        ? "Point de départ placé : joignez le fichier demandé, relisez, puis lancez."
        : "Point de départ placé : relisez-le puis lancez quand vous êtes prêt.";
    pendingPrefill = null;
    toast(message);
    return true;
  }

  function queuePrefill(payload) {
    pendingPrefill = payload;
    if (applyPendingPrefill()) return;
    if (location.hash !== "#/" && location.hash !== "#/accueil") location.hash = "#/";
    setTimeout(() => { if (pendingPrefill) applyPendingPrefill(); }, 350);
    setTimeout(() => { if (pendingPrefill) applyPendingPrefill(); }, 1100);
  }

  async function startFromDomain(domainId) {
    const domain = await domainState(domainId);
    const starter = domain && domain.starter;
    if (!starter) { toast("Le point de départ n’est pas disponible."); return; }
    queuePrefill({
      prompt: starter.prompt, line: starter.line || "", accept: starter.accept || "",
      needFile: !!starter.needs_file, validation: "",
    });
  }

  async function prefillFromPrimary(button) {
    const payload = {
      domain_id: button.dataset.howtoDomain || "",
      capability: button.dataset.howtoCapability || "",
      prompt: button.dataset.howtoPrompt || "",
      validation: button.dataset.howtoValidation || "",
    };
    let prompt = payload.prompt;
    let line = "", accept = "", needFile = false;
    if (payload.domain_id) {
      const domain = await domainState(payload.domain_id);
      const starter = domain && domain.starter;
      if (starter) {
        if (!prompt) prompt = starter.prompt || "";
        line = starter.line || "";
        accept = starter.accept || "";
        needFile = !!starter.needs_file;
      }
    }
    if (!prompt) { toast("Le point de départ n’est pas disponible."); return; }
    queuePrefill({ prompt, line, accept, needFile, validation: payload.validation });
  }

  function focusChoice() {
    const scroll = () => {
      const box = document.getElementById("av-choice");
      if (!box) return false;
      const details = box.closest("details");
      if (details) details.open = true;
      box.scrollIntoView({ block: "center" });
      const button = box.querySelector("[data-parcours-choose]");
      if (button) button.focus({ preventScroll: true });
      else box.focus({ preventScroll: true });
      return true;
    };
    if (scroll()) return;
    pendingChoice = true;
    if (location.hash !== "#/parcours") location.hash = "#/parcours";
    setTimeout(() => { if (pendingChoice && scroll()) pendingChoice = false; }, 450);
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
          <span class="av-kicker">Capacités de l’Usine · stade ${esc(stage.number || 1)} sur ${esc(stage.total || 7)}</span>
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

  function avSkillSearchHtml(chosen) {
    if (!chosen || chosen.state === "disponible") return "";
    const s = skillSearch;
    const cta = (label = "Chercher la compétence →", disabled = false) =>
      `<button type="button" class="primary small" data-av-skill-search="${esc(chosen.id)}"${disabled ? " disabled" : ""}>${label}</button>`;
    if (!s || s.domain_id !== chosen.id) {
      return `<div class="av-skill-cta">${cta()}<span class="small off">Recherche sourcée, sans rien installer.</span></div>`;
    }
    if (s.loading) {
      return `<div class="av-skill-cta"><button type="button" class="primary small" disabled><span class="spin"></span> Recherche en cours…</button><span class="small off">Lecture des dépôts et des licences…</span></div>`;
    }
    if (s.error) {
      return `<div class="av-skill-cta">${cta("Réessayer la recherche →")}<span class="small off">La recherche n’a pas abouti.</span></div><p class="av-skill-error">${esc(s.error)}</p>`;
    }
    const data = s.data || {};
    const results = data.results || [];
    if (!results.length) return `<p class="av-skill-empty">Aucune compétence manquante n’a été trouvée pour cette piste.</p>`;
    const searched = data.searched_at ? new Date(data.searched_at).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" }) : "";
    let html = `<div class="av-skill-results"><div class="av-skill-results-head"><span class="av-kicker">Comment ajouter cette compétence</span><span class="small off">Recherche terminée${searched ? ` à ${esc(searched)}` : ""} — aucun paquet installé pour l’instant.</span></div>`;
    for (const r of results) {
      const cap = String(r.capability || "");
      const job = (s.jobs || {})[cap] || null;
      const chosenCandidate = r.chosen;
      html += `<article class="av-skill-result">`;
      html += `<div class="av-skill-head"><b>${esc(r.title || cap)}</b><span class="small off">${esc(cap)}</span><span class="av-skill-state">${esc(r.state === "disponible" ? "Prête" : "À découvrir")}</span></div>`;
      if (r.error) html += `<p class="av-skill-error">${esc(r.error)}</p>`;
      if (chosenCandidate) {
        html += `<p class="av-skill-line"><b>${esc(chosenCandidate.name)}</b> · licence ${esc(chosenCandidate.license)}${chosenCandidate.license_verified ? " vérifiée" : ""} · ${esc(chosenCandidate.install_method)} · score ${esc(String(chosenCandidate.score))}</p>`;
        html += `<p class="av-skill-summary">${esc(chosenCandidate.summary || "")}</p>`;
        html += `<p class="av-skill-explain">C’est le candidat retenu par la recherche : licence vérifiée et installation ${esc(chosenCandidate.install_method)} possible. L’Usine l’installerait dans un environnement Python isolé, puis lancerait le test fonctionnel prévu pour cette compétence. Elle ne le fait pas sans votre clic. Si le test passe, la compétence devient disponible.</p>`;
      }
      if (job) {
        html += `<p class="av-skill-job ${esc(String(job.state || ""))}">`;
        if (job.state === "queued" || job.state === "running") html += `<span class="spin"></span> ${job.state === "running" ? "Ajout et test en cours…" : "Ajout demandé, en attente…"}`;
        else if (job.state === "done" && job.result && job.result.ok) html += `✓ Compétence ajoutée et testée : ${esc(job.result.package || "")}.`;
        else html += `Échec de l’ajout : ${esc((job.result && job.result.error) || job.error || "voir les journaux")}`;
        html += `</p>`;
      }
      if (r.can_add && (!job || !["queued", "running", "done"].includes(job.state))) {
        html += `<div class="av-skill-actions"><button type="button" class="primary small" data-av-skill-add="${esc(cap)}">Ajouter et tester</button></div>`;
      }
      if (job && job.state === "done" && job.result && job.result.ok) html += `<a class="ux-link" href="#/components">Voir dans Compétences →</a>`;
      html += `</article>`;
    }
    html += `<div class="av-skill-foot"><span class="small off">Rien n’est installé tant que vous ne cliquez pas sur « Ajouter et tester ».</span>${cta("Relancer la recherche")}</div></div>`;
    return html;
  }

  function avChosenHtml(p) {
    const chosen = p.chosen_domain;
    if (!chosen) return "";
    const stage = p.stage || {};
    const ready = chosen.state === "disponible";
    const reason = chosen.reason || chosen.explanation || "";
    return `<section class="av-chosen" role="status" aria-live="polite">
      <div class="av-chosen-head"><span class="av-kicker">Votre piste choisie</span><b>${esc(chosen.title || chosen.id || "")}</b><span class="av-chosen-state">${esc(chosen.state_label || chosen.state || "")}</span></div>
      <p class="av-chosen-reason">${esc(reason)}</p>
      <p class="av-chosen-explain"><b>Ce que ce choix fait :</b> il enregistre votre préférence et valide « Choisir une première piste ». <b>Ce qu’il ne fait pas :</b> il n’installe aucun outil et ne rend pas la piste disponible. Les chapitres sont validés par vos preuves déjà acquises ; ils ne veulent pas dire que cette piste est prête. Le compteur de capacités de l’Usine reste à ${esc(stage.ready_domains ?? 0)}/${esc(stage.total_domains ?? 6)} familles prêtes.</p>
      ${avSkillSearchHtml(chosen)}
    </section>`;
  }

  function avNextAction(p) {
    const action = p.next_action || {};
    const nextChapter = (p.chapters || []).find((chapter) => chapter.status !== "termine");
    const chapter1 = (p.chapters || []).find((chapter) => chapter.id === "decouvrir");
    const chapter3 = (p.chapters || []).find((chapter) => chapter.id === "premiere-realisation");
    if (action.kind === "done") {
      const primary = nextChapter && nextChapter.howto ? nextChapter.howto.primary : null;
      return nextChapter
        ? `<div class="pc-next pc-next-ready"><div><span class="pc-kicker">Prochain chapitre</span><b>${esc(nextChapter.title)}</b><p>${esc(nextChapter.objective)}</p></div>${howtoPrimary(primary, nextChapter.howto && nextChapter.howto.validation) || '<a class="pc-link-button" href="#/parcours">Ouvrir le parcours →</a>'}</div>`
        : `<div class="pc-next pc-next-ready"><div><span class="pc-kicker">Parcours de découverte accompli</span><b>Les six chapitres sont terminés</b><p>Les chapitres attestent des preuves déjà acquises. Votre piste choisie n’est pas forcément prête : regardez « Votre piste choisie » ci-dessous.</p></div><a class="pc-link-button" href="#/">Préparer une demande →</a></div>`;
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
      const primary = chapter1 && chapter1.howto ? chapter1.howto.primary : { label: "Choisir une piste", kind: "choose" };
      return `<div class="pc-next"><div><span class="pc-kicker">Prochaine étape</span><b>Choisir une première piste</b><p>Les six pistes ci-dessous montrent leur état réel sur cette machine ; vous restez libre.</p></div>${howtoPrimary(primary, chapter1 && chapter1.howto && chapter1.howto.validation)}</div>`;
    }
    if (action.kind === "start") {
      const primary = chapter3 && chapter3.howto ? chapter3.howto.primary : { label: "Préparer la demande", kind: "prefill", domain_id: action.domain_id || "" };
      return `<div class="pc-next pc-next-ready"><div><span class="pc-kicker">Prochaine étape</span><b>${esc(action.label)}</b><p>Le point de départ sera placé dans le compositeur de l’Accueil ; vous pourrez le relire avant de l’envoyer.</p></div>${howtoPrimary(primary, chapter3 && chapter3.howto && chapter3.howto.validation)}</div>`;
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
        return `<li class="av-step ${esc(step.state)}"><span class="av-step-mark">${mark}</span><div><b>${esc(step.title)}</b><span>${esc(step.detail || "")}${link}</span>${choiceStepHtml(chapter, p, step)}</div></li>`;
      }).join("");
      const howto = howtoHtml(chapter.howto, { open: chapter.status === "en_cours" });
      return `<details class="av-chapter ch-${esc(chapter.status)}${chapter.optional ? " optional" : ""}"${chapter.status === "en_cours" ? " open" : ""}>
        <summary><span class="av-ch-num">${String(chapter.number || 0).padStart(2, "0")}</span><span class="av-ch-main"><b>${esc(chapter.title)}</b><span>${esc(chapter.objective || "")}</span></span><span class="av-ch-status">${esc(labels[chapter.status] || chapter.status)}${chapter.optional ? " · facultatif" : ""}</span></summary>
        <div class="av-ch-body"><ul class="av-steps">${steps}</ul>${howto}<div class="av-reward">${icon("spark", 14)} <span><b>Ce que cela vous apporte :</b> ${esc(chapter.reward || "")}</span></div></div>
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
      ${howtoHtml(quest.howto, { open: quest.status === "en_cours" })}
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
        ${howtoHtml(suggestion.howto, { open: false })}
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

  function scheduleSkillPoll() {
    clearTimeout(skillSearchPoll); skillSearchPoll = null;
    if (!skillSearch || !skillSearch.jobs) return;
    const active = Object.values(skillSearch.jobs).some((j) => j && (j.state === "queued" || j.state === "running"));
    if (!active) return;
    skillSearchPoll = setTimeout(async () => {
      try {
        const before = skillSearch ? skillSearch.jobs || {} : {};
        const data = await api("/api/parcours/competences/etat");
        if (!skillSearch) return;
        skillSearch.jobs = data.jobs || {};
        const finished = Object.entries(skillSearch.jobs).some(([cap, j]) => j && (j.state === "done" || j.state === "failed") && (before[cap] || {}).state !== j.state);
        if (finished) forget();
        await render();
        scheduleSkillPoll();
      } catch (error) {
        if (!isStale(error)) scheduleSkillPoll();
      }
    }, 2500);
  }

  async function parcoursView() {
    const root = UX.mount("parcours", () => `${UX.region("head")}<div class="ux-stack">${UX.region("hero")}${UX.region("next")}${UX.region("chosen")}${UX.region("chapters")}${UX.region("quests")}</div>`);
    // 26/12: UX.mount replaces the router's spinner. Fill the title and a readable status before waiting for the API,
    // otherwise the whole page is blank until /api/parcours answers (it can be slow while the factory is busy).
    UX.fill(root, "head", UX.head("Parcours", "L’histoire de votre Atelier s’écrit avec des preuves réelles : un fournisseur vérifié, un ticket terminé, un artefact. Choisissez votre route ; aucune branche n’est obligatoire.", `<button type="button" class="ghost small" data-av-refresh>Actualiser</button><a class="ux-link" href="#/">Accueil →</a>`));
    UX.fill(root, "next", `<div class="view-loading" role="status" aria-live="polite"><span class="spin"></span> Lecture du parcours…</div>`);
    let p = null;
    try {
      p = await window.UsineStudio.D.parcours();
    } catch (e) {
      if (isStale(e)) return;
      console.error(e);
    }
    if (!p) {
      UX.fill(root, "hero", UX.panel("Parcours indisponible", UX.empty("Le parcours n’a pas pu être lu pour l’instant. L’Usine répond peut-être encore : cliquez sur Actualiser dans quelques secondes."), {}));
      UX.fill(root, "next", ""); UX.fill(root, "chosen", ""); UX.fill(root, "chapters", ""); UX.fill(root, "quests", "");
      return;
    }
    if (skillSearch && skillSearch.domain_id !== ((p.chosen_domain || {}).id || "")) {
      skillSearch = null; clearTimeout(skillSearchPoll); skillSearchPoll = null;
    }
    UX.fill(root, "hero", avHeroHtml(p));
    UX.fill(root, "next", avNextAction(p));
    UX.fill(root, "chosen", avChosenHtml(p));
    UX.fill(root, "chapters", avChaptersHtml(p));
    UX.fill(root, "quests", avQuestsHtml(p));
    if (pendingChoice) {
      pendingChoice = false;
      const box = document.getElementById("av-choice");
      if (box) {
        const details = box.closest("details");
        if (details) details.open = true;
        box.scrollIntoView({ block: "center" });
        const first = box.querySelector("[data-parcours-choose]");
        if (first) first.focus({ preventScroll: true });
      }
    }
  }

  document.addEventListener("click", async (ev) => {
    const refresh = ev.target.closest("[data-av-refresh]");
    if (refresh) { refresh.disabled = true; forget(); await render(); return; }
    const skillSearchButton = ev.target.closest("[data-av-skill-search]");
    if (skillSearchButton) {
      ev.preventDefault();
      const domainId = String(skillSearchButton.dataset.avSkillSearch || "");
      skillSearch = { domain_id: domainId, loading: true, data: null, jobs: {}, error: "" };
      skillSearchButton.disabled = true; skillSearchButton.innerHTML = '<span class="spin"></span> Recherche en cours…';
      try {
        const data = await api("/api/parcours/competences/rechercher", { domain_id: domainId });
        skillSearch = { domain_id: domainId, loading: false, data, jobs: data.jobs || {}, error: "" };
        await render();
        scheduleSkillPoll();
      } catch (error) {
        if (isStale(error)) return;
        skillSearch = { domain_id: domainId, loading: false, data: null, jobs: {}, error: String((error && error.message) || error) };
        await render();
      }
      return;
    }
    const skillAddButton = ev.target.closest("[data-av-skill-add]");
    if (skillAddButton) {
      ev.preventDefault();
      const cap = String(skillAddButton.dataset.avSkillAdd || "");
      skillAddButton.disabled = true; skillAddButton.innerHTML = '<span class="spin"></span> Ajout demandé…';
      try {
        const res = await api("/api/parcours/competences/ajouter", { capability: cap });
        if (skillSearch) { skillSearch.jobs = Object.assign({}, skillSearch.jobs || {}, { [cap]: res.job || { state: res.already_ready ? "done" : "queued", result: { ok: res.already_ready, package: "" } } }); }
        await render();
        scheduleSkillPoll();
      } catch (error) {
        if (isStale(error)) return;
        toast(String((error && error.message) || error));
        skillAddButton.disabled = false; skillAddButton.innerHTML = "Ajouter et tester";
      }
      return;
    }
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
    const howtoPrimary = ev.target.closest("[data-howto-primary]");
    if (howtoPrimary) {
      ev.preventDefault();
      const kind = howtoPrimary.dataset.howtoPrimary;
      if (kind === "choose") { focusChoice(); return; }
      if (kind === "prefill") { await prefillFromPrimary(howtoPrimary); return; }
    }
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

  window.UsineParcours = { html, view: parcoursView, applyPendingPrefill };
  window.UsineStudio = window.UsineStudio || { spaces: {} };
  window.UsineStudio.spaces = Object.assign(window.UsineStudio.spaces || {}, { parcours: parcoursView });
})();
