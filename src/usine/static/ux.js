// Socle de l'interface « studio » : composants réutilisables, accès aux données et trois espaces
// d'activité (Accueil, Missions, Agents). Rien n'est inventé ici : chaque chiffre, statut ou ligne vient
// de l'API existante (/api/overview, /api/tickets, /api/projects, /api/recent-products, /api/journal…).
// Chargé avant app.js. Les espaces s'inscrivent dans window.UsineStudio.spaces ; app.js les relie à son routeur.
// Les fonctions d'app.js (api, esc, $, hashOf, toast…) sont utilisées au moment de l'appel, pas du chargement.
(function () {
  "use strict";
  const S = () => window.UsineShell;
  const ico = (n, s) => S().icon(n, s);

  // ------------------------------------------------------------ composants (HTML pur, sans état)
  const UX = {};
  UX.icon = ico;
  UX.pill = (tone, text, title = "") => `<span class="ux-pill ${tone || ""}"${title ? ` title="${esc(title)}"` : ""}>${esc(text)}</span>`;
  UX.dot = (tone) => `<span class="ux-dot ${tone || ""}"></span>`;
  UX.bar = (done, total) => `<div class="ux-bar" role="progressbar" aria-valuenow="${done}" aria-valuemax="${total}"><i style="width:${total ? Math.round((100 * done) / total) : 0}%"></i></div>`;
  UX.empty = (text) => `<div class="ux-empty">${esc(text)}</div>`;
  UX.head = (title, sub, actions = "") => `<div class="ux-head"><div><h1>${esc(title)}</h1>${sub ? `<p>${esc(sub)}</p>` : ""}</div><div class="ux-actions">${actions}</div></div>`;
  UX.panel = (title, body, { sub = "", actions = "", cls = "", href = "" } = {}) => `<section class="ux-panel ${cls}"><div class="ux-panel-head"><h2>${href ? `<a class="ux-panel-link" href="${esc(href)}" title="Ouvrir l'écran dédié">${esc(title)}</a>` : esc(title)}</h2>${actions || (sub ? `<span class="sub">${esc(sub)}</span>` : "")}</div>${body}</section>`;
  UX.stat = (label, value, { sub = "", tone = "", href = "", scroll = "" } = {}) => `<${scroll ? `a href="#/" data-scroll="${esc(scroll)}"` : href ? `a href="${esc(href)}"` : "div"} class="ux-stat ${tone}"><b>${esc(value)}</b><span>${esc(label)}</span>${sub ? `<small>${esc(sub)}</small>` : ""}</${href || scroll ? "a" : "div"}>`;
  // Une tuile peut renvoyer vers un panneau de la même page : on y fait défiler l'écran et on le met en évidence un instant.
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("[data-scroll]");
    if (!a) return;
    e.preventDefault();
    const t = document.querySelector(`#main [data-r="${a.dataset.scroll}"]`);
    if (!t) return;
    t.scrollIntoView({ behavior: "smooth", block: "start" });
    t.classList.add("ux-flash");
    setTimeout(() => t.classList.remove("ux-flash"), 1600);
  });
  // Bloc partagé « Comment la compléter » : étapes numérotées, étape courante mise en avant,
  // un seul bouton principal (howto.primary), critère de validation et déblocage si bloqué.
  UX.howtoPrimaryHtml = (primary, validation = "") => {
    if (!primary || !primary.label) return "";
    const kind = String(primary.kind || "link");
    const label = esc(primary.label);
    if (kind === "link" || kind === "open") {
      return `<a class="hw-primary primary small" href="${esc(primary.href || "#/")}" data-howto-kind="${esc(kind)}">${label}${kind === "open" ? "" : " →"}</a>`;
    }
    const attrs = [
      `data-howto-primary="${esc(kind)}"`,
      `data-howto-label="${label}"`,
      `data-howto-validation="${esc(validation || "")}"`,
    ];
    if (primary.domain_id) attrs.push(`data-howto-domain="${esc(primary.domain_id)}"`);
    if (primary.capability) attrs.push(`data-howto-capability="${esc(primary.capability)}"`);
    if (primary.prompt) attrs.push(`data-howto-prompt="${esc(primary.prompt)}"`);
    return `<button type="button" class="hw-primary primary small" ${attrs.join(" ")}>${label}</button>`;
  };
  UX.howtoHtml = (howto, { open = false, cls = "" } = {}) => {
    if (!howto || !Array.isArray(howto.steps) || !howto.steps.length) return "";
    const current = Number.isInteger(howto.current_step) ? howto.current_step : -1;
    const steps = howto.steps.map((step, index) => `<li class="hw-step${index === current ? " cur" : ""}"${index === current ? ' aria-current="step"' : ""}><span class="hw-num" aria-hidden="true">${index + 1}</span><span>${esc(step)}</span></li>`).join("");
    const blocked = howto.blocked
      ? `<div class="hw-blocked" role="note"><b>Bloquée :</b> ${esc(howto.blocked.reason || "")}${howto.blocked.unblock ? `<span class="hw-unblock">${esc(howto.blocked.unblock)}${howto.blocked.href ? ` <a class="ux-link" href="${esc(howto.blocked.href)}">Débloquer →</a>` : ""}</span>` : (howto.blocked.href ? ` <a class="ux-link" href="${esc(howto.blocked.href)}">Débloquer →</a>` : "")}</div>`
      : "";
    return `<details class="hw-block${cls ? " " + esc(cls) : ""}"${open ? " open" : ""}><summary class="hw-summary">Comment la compléter</summary><div class="hw-body"><ol class="hw-steps">${steps}</ol>${UX.howtoPrimaryHtml(howto.primary, howto.validation)}${howto.validation ? `<p class="hw-validation"><b>Validation :</b> ${esc(howto.validation)}</p>` : ""}${blocked}</div></details>`;
  };
  UX.row = ({ icon = "", tone = "", title, sub = "", meta = "", href = "" }) => {
    const inner = `${tone ? UX.dot(tone) : icon ? `<span class="ico">${ico(icon, 16)}</span>` : ""}<span class="main"><b>${esc(title)}</b>${sub ? `<span>${esc(sub)}</span>` : ""}</span>${meta ? `<span class="meta">${esc(meta)}</span>` : ""}`;
    return href ? `<a class="ux-row" href="${esc(href)}">${inner}</a>` : `<div class="ux-row">${inner}</div>`;
  };
  UX.seg = (items, active) => `<nav class="ux-seg" role="tablist">${items.map((t) => `<a role="tab" aria-selected="${t.key === active}" class="${t.key === active ? "on" : ""}" href="${esc(t.href)}">${esc(t.label)}${t.n != null && t.n !== "" ? `<span class="n">${esc(t.n)}</span>` : ""}</a>`).join("")}</nav>`;
  // 26/12 (the owner) : pastille de note (palier S à D + pourcentage du juge), oeil « visible / masquée » et plein écran des images.
  // L'oeil réutilise la liste « masquées » des productions (/api/masquees) : une mission masquée l'est partout.
  UX.hid = new Map();
  UX.isHidden = (m) => (UX.hid.has(m.ticket_id) ? UX.hid.get(m.ticket_id) : !!m.hidden);
  UX.TIERS = ["S", "A", "B", "C", "D"];
  UX.tierOf = (m) => (m.tier && UX.TIERS.includes(m.tier) ? m.tier : "");
  UX.badge = (m) => {
    const t = UX.tierOf(m);
    if (!t) return `<span class="ux-tier none" title="Pas encore jugée par le juge">–</span>`;
    return `<span class="ux-tier t${t}" title="Note du juge : ${m.score} %${m.score_estimated ? " (estimée : l'évaluateur n'a pas chiffré)" : ""}"><b>${t}</b><i>${m.score}%</i></span>`;
  };
  UX.media = (m) => {
    const url = esc(m.url || `/artifacts/${m.id}`);
    const thumb = m.type === "image" ? `<img loading="lazy" src="${url}" alt="">` : m.type === "video" ? `<video muted preload="metadata" src="${url}#t=0.5"></video>` : ico(m.type === "audio" ? "audio" : m.type === "glb" ? "cube" : "folder", 30);
    const kind = { image: "Image", video: "Vidéo", audio: "Audio", glb: "3D", livraison: "Livraison", projet: "Projet" }[m.type] || "Fichier";
    const hid = UX.isHidden(m);
    return `<a class="ux-media${hid ? " is-hidden" : ""}" data-tid="${esc(m.ticket_id)}" href="#/tickets/${esc(m.ticket_id)}" title="${esc(m.ticket_title || "")}"><span class="k">${kind}</span>${UX.badge(m)}<div class="v">${thumb}${m.type === "glb" ? `<span class="ux-3d-btn" data-glb-url="${url}" data-glb-title="${esc((m.ticket_title || "") + " — " + (m.short_name || m.name || ""))}" title="Voir ce modèle 3D dans la visionneuse">▶ Voir en 3D</span>` : ""}${m.type === "image" ? `<span class="ux-full-btn" data-full-url="${url}" data-full-title="${esc((m.ticket_title || "") + " — " + (m.short_name || m.name || ""))}" title="Voir en plein écran" role="button" aria-label="Plein écran">⛶</span>` : ""}<span class="ux-eye-btn${hid ? " off" : ""}" data-eye-tid="${esc(m.ticket_id)}" role="button" title="${hid ? "Masquée : cliquer pour la voir" : "Visible : cliquer pour la masquer"}" aria-label="${hid ? "Réafficher" : "Masquer"}">${hid ? "🚫" : "👁"}</span></div><div class="c"><b>${esc(m.short_name || m.name)}</b><span>${esc(m.project_name || "")} · ${esc(UX.ago(m.created_at))}</span></div></a>`;
  };
  UX.fullscreen = (url, title) => {
    const box = document.createElement("div");
    box.className = "ux-fs";
    box.innerHTML = `<img src="${url}" alt=""><div class="ux-fs-bar"><span>${esc(title || "")}</span><button type="button" data-fs="native">Plein écran du navigateur</button><button type="button" data-fs="close">Fermer ✕</button></div>`;
    const close = () => { if (document.fullscreenElement) document.exitFullscreen?.().catch(() => {}); box.remove(); document.removeEventListener("keydown", onKey, true); };
    const onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); close(); } };
    box.addEventListener("click", (e) => {
      const b = e.target.closest("[data-fs]");
      if (b && b.dataset.fs === "native") { box.requestFullscreen?.().catch(() => {}); return; }
      if (!e.target.closest(".ux-fs-bar") || (b && b.dataset.fs === "close")) close();
    });
    document.addEventListener("keydown", onKey, true);
    document.body.appendChild(box);
  };
  document.addEventListener("click", async (e) => {
    const full = e.target.closest && e.target.closest("[data-full-url]");
    if (full) { e.preventDefault(); e.stopPropagation(); UX.fullscreen(full.dataset.fullUrl, full.dataset.fullTitle); return; }
    const eye = e.target.closest && e.target.closest("[data-eye-tid]");
    if (!eye) return;
    e.preventDefault(); e.stopPropagation();
    const tid = eye.dataset.eyeTid, hidden = !eye.classList.contains("off");
    try {
      await api("/api/masquees", { id: tid, hidden });
    } catch (err) { return; }
    UX.hid.set(tid, hidden);
    document.querySelectorAll(`.ux-media[data-tid="${CSS.escape(tid)}"]`).forEach((a) => {
      a.classList.toggle("is-hidden", hidden);
      const b = a.querySelector("[data-eye-tid]");
      if (b) { b.classList.toggle("off", hidden); b.textContent = hidden ? "🚫" : "👁"; b.title = hidden ? "Masquée : cliquer pour la voir" : "Visible : cliquer pour la masquer"; }
    });
    document.dispatchEvent(new CustomEvent("ux:visibility", { detail: { tid, hidden } }));
  }, true);
  UX.ago = (iso) => {
    if (!iso) return "";
    const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
    if (s < 60) return "à l'instant";
    if (s < 3600) return `il y a ${Math.round(s / 60)} min`;
    if (s < 86400) return `il y a ${Math.round(s / 3600)} h`;
    return `il y a ${Math.round(s / 86400)} j`;
  };
  UX.since = (iso) => { if (!iso) return ""; const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000); return s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${String(Math.round((s % 3600) / 60)).padStart(2, "0")}`; };

  // ------------------------------------------------------------ montage sans clignotement
  // Un espace construit sa structure une fois (mount), puis ne réécrit que les zones dont le contenu a changé
  // (fill). Les rafraîchissements en direct ne détruisent donc ni le texte saisi, ni la position de défilement.
  UX.mount = (key, build) => {
    const main = document.getElementById("main");
    let root = main.querySelector(`:scope > [data-ux="${key}"]`);
    if (!root) {
      main.innerHTML = `<div data-ux="${esc(key)}">${build()}</div>`;
      root = main.firstElementChild;
      root.dataset.fresh = "1";
    } else delete root.dataset.fresh;
    return root;
  };
  UX.fill = (root, id, html) => {
    const el = root.querySelector(`[data-r="${id}"]`);
    if (!el || el._h === html) return;
    el._h = html;
    el.innerHTML = html;
    window.UsineI18n?.apply(el);
  };
  UX.region = (id, cls = "") => `<div data-r="${id}"${cls ? ` class="${cls}"` : ""}></div>`;
  const mem = (() => { try { return window.sessionStorage; } catch { return { getItem: () => null, setItem() {}, removeItem() {} }; } })();
  UX.draft = (key, v) => (v === undefined ? mem.getItem(`usine.draft.${key}`) || "" : v ? mem.setItem(`usine.draft.${key}`, v) : mem.removeItem(`usine.draft.${key}`));

  // ------------------------------------------------------------ données (un seul point d'accès, copie de 1,5 s)
  const D = {};
  const cache = {};
  // Cache « périmé mais utilisable » : dans la fenêtre `ms` on réutilise tel quel ; entre `ms` et `stale` on rend tout de suite la
  // dernière valeur connue et on rafraîchit en arrière-plan (la prochaine mise à jour en direct l'affiche). Une navigation entre écrans
  // n'attend donc plus les appels lents du serveur (la vue d'ensemble met 2 à 14 s quand une production tourne).
  const once = (key, ms, fn, stale = 0) => {
    const c = cache[key];
    const age = c ? Date.now() - c.t : Infinity;
    if (c && age < ms) return c.p;
    if (c && age < stale && !c.failed) {
      if (!c.busy) {
        c.busy = true;
        Promise.resolve().then(fn).then((v) => { cache[key] = { t: Date.now(), p: Promise.resolve(v) }; }, () => { c.busy = false; c.failed = true; });
      }
      return c.p;
    }
    const p = Promise.resolve().then(fn);
    cache[key] = { t: Date.now(), p };
    p.catch(() => { if (cache[key] && cache[key].p === p) delete cache[key]; });
    return p;
  };
  D.activity = () => once("act", 1500, async () => {
    const [o, liv, tickets, projects, hidden] = await Promise.all([
      api("/api/overview?vue=direct"), softApi("/api/overview?vue=livraisons"), softApi("/api/tickets?resume=1"), softApi("/api/projects?resume=1"), softApi("/api/masquees"),
    ]);
    const hide = new Set((hidden && hidden.ids) || []);
    const t = (tickets || []).filter((x) => !hide.has(x.id));
    return { o, liv, tickets: t, projects: projects || [], special: (o.special || []).filter((x) => !hide.has(x.ticket_id)) };
  }, 600000);
  D.products = (limit = 12, project = "") => once(`prod:${limit}:${project}`, 4000, () => softApi(`/api/recent-products?limit=${limit}${project ? `&project=${encodeURIComponent(project)}` : ""}`), 60000);
  D.parcours = () => once("parcours", 2500, () => softApi("/api/parcours"), 30000);
  D.journal = (limit = 14) => once(`jr:${limit}`, 4000, () => softApi(`/api/journal?limit=${limit}`), 60000);
  D.missions = () => once("msn", 5000, () => softApi("/api/missions"), 60000);
  D.components = () => once("cmp", 8000, () => softApi("/api/components"), 120000);
  D.names = () => once("names", 60000, async () => { const g = await softApi("/api/git"); const m = {}; for (const x of g || []) if (x && x.project) m[x.project] = x.name || ""; window.UsineStudio.names = m; return m; });
  D.code = () => once("code", 3000, () => softApi("/api/code"), 30000);
  D.ticketTasks = (tid) => once(`tk:${tid}`, 4000, () => softApi(`/api/tickets/${encodeURIComponent(tid)}`), 60000);
  D.engines = () => once("eng", 8000, () => softApi("/api/engines"), 120000);
  D.comfyui = () => once("cfy", 8000, () => softApi("/api/comfyui"), 120000);
  D.chrome = () => once("chr", 8000, () => softApi("/api/chrome"), 120000);
  D.gitOf = (p) => once(`git:${p}`, 8000, () => softApi(`/api/git/${encodeURIComponent(p)}`), 120000);

  // ------------------------------------------------------------ vocabulaire d'activité
  // Famille d'une capacité : sert uniquement à choisir un libellé et une icône, jamais un statut.
  const CAP_KIND = [
    ["media.image", "Image", "image"], ["media.video", "Vidéo", "video"], ["media.workflow", "Workflow image", "anim"],
    ["audio.music", "Musique", "music"], ["audio.", "Audio", "audio"], ["3d.", "3D", "cube"], ["photo.", "3D", "cube"], ["scene.", "3D", "cube"], ["render.", "3D", "cube"],
    ["software.", "Code", "code"], ["code.", "Code", "code"], ["plan.", "Planification", "target"], ["review.", "Revue", "check"],
    ["data.", "Données", "gallery"], ["content.", "Texte", "edit"], ["deliver.", "Livraison", "folder"], ["export.", "Export", "folder"], ["project.", "Projet", "folder"],
  ];
  const capKind = (cap) => { const k = CAP_KIND.find(([p]) => String(cap || "").startsWith(p)); return k ? { label: k[1], icon: k[2] } : { label: "Étape", icon: "cpu" }; };
  UX.capKind = capKind;
  const LINE_ICON = { video: "video", "animate-image": "anim", "model-3d": "cube", "image-edit": "edit", image: "image", workflow: "anim", cards: "gallery", "data-app": "gallery", code: "code" };
  const lineLabel = (l, r) => (typeof LINE_FR !== "undefined" && (LINE_FR[l] || LINE_FR[RECIPE_LINE[r]]) ? (LINE_FR[l] || LINE_FR[RECIPE_LINE[r]])[1] : "Mission");
  const STEP_TONE = { succeeded: "ok", running: "run", failed: "err", blocked: "err", replaced: "warn" };
  const TICKET_GROUP = (t) => (["active", "analyzing", "planned", "new"].includes(t.status) ? "run" : t.status === "waiting_decision" ? "ask" : t.status === "paused" ? "pause" : t.status === "done" ? "done" : t.status === "failed" ? "fail" : "other");

  // Compteurs de la barre latérale : calculés à partir des données déjà lues par l'espace affiché.
  function paintBadges(a) {
    const o = a.o;
    const todo = new Set(((o.triage && o.triage.items) || []).map((i) => `${i.kind}|${i.title}|${i.reason || ""}`)).size;
    S().setBadge("accueil", todo, "hot", "Éléments qui attendent une intervention");
    S().setBadge("missions", a.tickets.filter((t) => TICKET_GROUP(t) === "run" || TICKET_GROUP(t) === "ask").length, "live", "Missions actives");
    S().setBadge("agents", workers(a).length, "live", "Agents au travail");
  }

  // « Agent » = une unité de travail réellement en cours : une étape de l'usine (avec son moteur) ou le pipeline de code d'un projet.
  function workers(a) {
    const out = [];
    for (const r of a.o.running || []) {
      const x = r.task || {}, run = r.run || {};
      const tk = (a.tickets || []).find((t) => t.id === x.ticket_id) || {};
      out.push({
        key: x.id, kind: "step", done: Number(tk.tasks_done) || 0, total: Number(tk.tasks_total) || 0,
        ticket_id: x.ticket_id, mission: r.ticket_title, title: titreFr(x.title), cap: x.capability,
        engine: run.component_id || "", since: run.started_at, media: r.media,
        agent_id: x.agent_id || "", agent_name: x.agent_name || "", agent_role: x.agent_role || "",
      });
    }
    for (const c of a.o.code || []) {
      const cur = c.current;
      if (cur && c.alive !== false) out.push({ key: `code:${c.project}`, kind: "code", project: c.project, ticket_id: cur.id, mission: cur.titre, title: phaseFr(cur.phase || ""), cap: "software.change", engine: "usine de code", essai: cur.essai, sinceS: cur.phase_depuis_s, paused: c.paused });
    }
    return out;
  }
  UX.workers = workers;

// ------------------------------------------------------------ aperçu de production (entête)
  // Ce que l'usine produit maintenant : une pastille par mission (avec % d'avancement et lien vers elle).
  // Lecture seule : réutilise D.activity, aucune écriture. Le pourcentage = étapes terminées / étapes prévues.
  function stripItems(a) {
    const byId = new Map((a.tickets || []).map((t) => [t.id, t]));
    const seen = new Map();
    for (const w of workers(a)) {
      const id = w.ticket_id;
      if (!id || seen.has(id)) continue;
      if (w.kind === "code") { seen.set(id, { href: `#/dev/${encodeURIComponent(w.project)}/${encodeURIComponent(id)}`, title: w.mission || id, sub: w.title || "Code", pct: null }); continue; }
      const t = byId.get(id) || {};
      const total = Number(t.tasks_total) || 0, done = Number(t.tasks_done) || 0;
      const agentLabel = w.agent_id && w.agent_name ? (w.agent_role ? `${w.agent_name} — ${w.agent_role}` : w.agent_name) : "";
      seen.set(id, {
        href: `#/tickets/${encodeURIComponent(id)}`, title: String(w.mission || t.title || id).replace(/^#\s*/, ""),
        sub: w.title || capKind(w.cap).label, agent_id: w.agent_id || "", agent_label: agentLabel,
        pct: total ? Math.min(99, Math.round((100 * done) / total)) : null, done, total,
      });
    }
    return [...seen.values()];
  }
  function paintStrip(a) {
    const el = document.getElementById("prod-strip");
    if (!el) return;
    const items = stripItems(a);
    if (!items.length) { if (!el.hidden) { el.hidden = true; el.innerHTML = ""; } return; }
    const shown = items.slice(0, 4), more = items.length - shown.length;
    const html = `<span class="ps-label"><span class="ps-dot"></span>En production</span>` + shown.map((i) => `<div class="ps-item" title="${esc(i.title + " — " + (i.agent_label ? i.agent_label + " · " : "") + i.sub)}"><a class="ps-t" href="${esc(i.href)}">${esc(i.title)}</a>${i.agent_id && i.agent_label ? `<a class="ps-s" href="#/agents/${encodeURIComponent(i.agent_id)}">${esc(i.agent_label)}</a>` : ""}<span class="ps-s">${esc(i.sub)}</span><span class="ps-bar${i.pct == null ? " ps-ind" : ""}"><i style="width:${i.pct == null ? 40 : i.pct}%"></i></span><span class="ps-p">${i.pct == null ? "…" : i.pct + " %"}</span></div>`).join("") + (more > 0 ? `<a class="ps-more" href="#/agents">+${more}</a>` : "");
    if (el.dataset.h !== html) { el.dataset.h = html; el.innerHTML = html; }
    el.hidden = false;
  }
  UX.stripItems = stripItems;
  let stripBusy = false;
  async function stripTick() {
    if (stripBusy || document.hidden) return;
    stripBusy = true;
    try { paintStrip(await D.activity()); } catch (e) { /* silencieux : l'entête ne doit jamais gêner */ } finally { stripBusy = false; }
  }
  setInterval(stripTick, 6000);
  setTimeout(stripTick, 600);
  // Préchargement discret des données des autres écrans (une fois la vue d'ensemble arrivée) : la première navigation est alors immédiate.
  setTimeout(async () => { for (const f of [() => D.products(8), () => D.journal(10), () => D.code(), () => D.components(), () => D.names(), () => D.missions(), () => D.products(60), () => D.engines(), () => D.comfyui(), () => D.chrome(),
    async () => { const act = await D.activity(); const isR = (s) => /regnes/i.test(String(s || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "")); const p = (act.projects || []).find((x) => isR(x.id) || isR(x.name)); if (p) await D.products(12, p.id); }]) { try { await f(); } catch (e) { /* sans importance */ } } }, 4000);

  // ------------------------------------------------------------ compositeur de mission (Accueil, Missions, Studio Création)
  const LINES = [["", "Automatique"], ["image", "Image"], ["image-edit", "Retouche"], ["video", "Vidéo"], ["animate-image", "Animation"], ["model-3d", "3D / figurine"], ["workflow", "Workflow"], ["cards", "Cartes"], ["data", "Données"], ["code", "Code"]];
  const fileB64 = (f) => new Promise((ok, ko) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(",")[1]); r.onerror = ko; r.readAsDataURL(f); });
  UX.composerHtml = ({ id, placeholder, projects = [], line = null, lineFixed = "", accept = "", needFile = false, extra = "", cta = "Lancer", rows = 3 }) => `
    <form class="ux-composer" data-composer="${esc(id)}">
      <textarea name="text" rows="${rows}" placeholder="${esc(placeholder)}" aria-label="${esc(placeholder)}">${esc(UX.draft(id))}</textarea>
      <div class="ux-files" data-files></div>
      ${extra}
      <div class="bar-row">
        <label class="ux-chip" title="Joindre des fichiers" style="cursor:pointer">${ico("clip", 14)} Joindre<input type="file" name="files" multiple ${accept ? `accept="${esc(accept)}"` : ""} hidden></label>
        ${line === null ? "" : `<select name="line" aria-label="Type de production">${LINES.map(([v, l]) => `<option value="${v}">${esc(l)}</option>`).join("")}</select>`}
        <select name="project_id" aria-label="Projet"><option value="">Sans projet</option>${projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("")}</select>
        <span style="flex:1"></span>
        <button type="button" class="ghost" data-more title="Tous les champs : nature, priorité, nouveau projet, retour par photo">Options…</button>
        <button type="submit" class="primary">${ico("send", 15)} ${esc(cta)}</button>
      </div>
      ${needFile ? `<div class="small off" data-needfile>Cet outil part d'une image : joins-la avant de lancer.</div>` : ""}
    </form>`;
  UX.wireComposer = (root, id, { lineFixed = "", titlePrefix = "", needFile = false, compose = (t) => t, onDone } = {}) => {
    const form = root.querySelector(`[data-composer="${id}"]`);
    if (!form || form._wired) return;
    form._wired = true;
    const ta = form.elements.text;
    ta.addEventListener("input", () => UX.draft(id, ta.value));
    const filesBox = form.querySelector("[data-files]");
    const paintFiles = () => { filesBox.innerHTML = [...(form.elements.files.files || [])].map((f) => `<span class="f">${esc(f.name)}</span>`).join(""); };
    form.elements.files.addEventListener("change", paintFiles);
    form.querySelector("[data-more]").addEventListener("click", () => openNewRequest(form.elements.project_id.value));
    ta.addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") form.requestSubmit(); });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const body = compose(ta.value.trim(), form);
      const files = [...(form.elements.files.files || [])];
      if (!body) return toast("Décris d'abord ce que tu veux obtenir");
      if (needFile && !files.length) return toast("Joins d'abord l'image de départ");
      const btn = form.querySelector("button[type=submit]");
      btn.disabled = true;
      try {
        const sent = [];
        for (const f of files) sent.push({ name: f.name, data: await fileB64(f), comment: "", mode: "one_shot", focus: [], focus_notes: {} });
        const lines = body.split("\n");
        const first = (titlePrefix + lines[0].trim()).slice(0, 90);
        const res = await api("/api/requests", { title: first, text: lines.slice(1).join("\n").trim(), line: lineFixed || (form.elements.line ? form.elements.line.value : ""), kind: "", project_id: form.elements.project_id.value, priority: 5, files: sent });
        UX.draft(id, "");
        ta.value = ""; form.elements.files.value = ""; paintFiles();
        toast(res.duplicate ? "Une mission identique existe déjà : ouverte" : "Mission lancée");
        if (onDone) onDone(res);
        else if (res.duplicate) location.hash = `#/tickets/${res.ticket.id}`;
      } catch (err) { if (!isStale(err)) console.error(err); } finally { btn.disabled = false; }
    });
  };
  UX.projectsOf = (a) => (a.projects || []).map((p) => ({ id: p.id, name: p.name }));

  // ------------------------------------------------------------ carte de mission / d'agent
  const projNamesOf = (a) => Object.fromEntries(((a && a.projects) || []).map((p) => [p.id, p.name || p.id]));
  function missionRow(t, sp, drag = false, projNames = null) {
    const g = TICKET_GROUP(t);
    const tone = { run: "run", ask: "warn", pause: "warn", done: t.success === false ? "warn" : "ok", fail: "err" }[g] || "";
    const prog = t.tasks_total ? `${t.tasks_done}/${t.tasks_total}` : "";
    const stat = g === "run" ? (sp && sp.current ? `en cours · ${titreFr(sp.current)}` : "en file") : g === "ask" ? "attend ta décision" : g === "pause" ? "en pause" : g === "done" ? (t.outcome_label || "terminée") : g === "fail" ? "échec" : (L.status[t.status] || t.status);
    const proj = t.project_id ? ((projNames && projNames[t.project_id]) || t.project_id) : "";
    return `<a class="ux-row${drag ? " ux-drag" : ""}"${drag ? ` draggable="true" data-id="${esc(t.id)}"` : ""} href="#/tickets/${esc(t.id)}"><span class="ico">${ico(LINE_ICON[sp && sp.line] || "target", 16)}</span><span class="main">${proj ? `<span class="ux-proj" style="--pc:${window.UsineShell.projColor(proj)}" title="Projet : ${esc(proj)}">${ico("folder", 11)} ${esc(proj)}</span>` : ""}<b>${esc(titreFr(t.title))}</b><span>${esc(stat)}</span></span>${prog ? `<span class="meta">${prog}</span>` : ""}${UX.dot(tone)}</a>`;
  }
  const engineFr = (e) => { const k = String(e || "").replace(/^builtin\./, ""); return ({ "image-comfy": "ComfyUI (images)", "video-comfy": "ComfyUI (vidéo)", "usine de code": "usine de code" })[k] || k; };
  function agentCard(w, subs) {
    const k = capKind(w.cap);
    const href = w.kind === "code" ? `#/dev/${esc(w.project)}/${esc(w.ticket_id)}` : `#/tickets/${esc(w.ticket_id)}`;
    const m = w.media;
    const pct = m && m.total ? Math.round((100 * (m.fait || 0)) / m.total) : null;
    const meta = w.kind === "code" ? `${w.essai ? `essai ${w.essai} · ` : ""}${w.sinceS != null ? `depuis ${Math.max(1, Math.round(w.sinceS / 60))} min` : ""}${w.paused ? " · en pause demandée" : ""}` : `${w.since ? `depuis ${UX.since(w.since)}` : ""}`;
    const chips = (subs || []).map((s) => `<span class="ux-sub-chip ${s.status === "running" ? "now" : s.status === "succeeded" ? "done" : s.status === "failed" || s.status === "blocked" ? "fail" : ""}" title="${esc(s.capability)}">${esc(titreFr(s.title).slice(0, 38))}</span>`).join("");
    const mp = w.total ? Math.min(99, Math.round((100 * w.done) / w.total)) : null;
    return `<a class="ux-agent" href="${href}">
      <span class="av">${ico(k.icon, 20)}</span>
      <span><div class="t">${esc(w.mission || "Mission")}</div>
        ${w.agent_id && w.agent_name ? `<div class="s"><b>Agent :</b> ${esc(w.agent_role ? `${w.agent_name} — ${w.agent_role}` : w.agent_name)}</div>` : ""}
        <div class="s"><b>Étape en cours :</b> ${esc(w.title)}</div>
        <div class="s" style="color:var(--text-off)">Spécialité : ${esc(k.label)}${w.engine ? ` · outil : ${esc(engineFr(w.engine))}` : ""}</div>
        ${pct != null ? `<div class="ux-bar" style="margin-top:8px"><i style="width:${pct}%"></i></div><div class="s" style="font-size:12px;margin-top:3px">${m.etape ? esc(m.etape) + " · " : ""}image ${m.fait || 0} sur ${m.total}</div>` : ""}
        ${mp != null ? `<div class="s" style="font-size:12px;margin-top:6px;color:var(--text-off)">Mission : ${w.done} étape${w.done > 1 ? "s" : ""} sur ${w.total} terminée${w.done > 1 ? "s" : ""} (${mp} %)</div>` : ""}
        ${chips ? `<div class="subs"><span class="s" style="font-size:11px;color:var(--text-off)">Autres étapes :</span>${chips}</div>` : ""}</span>
      <span class="s" style="color:var(--text-off);font-size:12px;white-space:nowrap">${UX.dot("run")} ${esc(meta)}</span></a>`;
  }
  UX.missionRow = missionRow;
  // 26/12 (the owner) : glisser-deposer dans la liste « En file » pour gerer la priorite (ordre manuel /api/ordre).
  function wireOrderDrag(root) {
    const box = root.querySelector('[data-r="list"] .ux-list');
    if (!box) return;
    const rows = [...box.querySelectorAll(".ux-row[data-id]")];
    let from = null;
    const clean = () => rows.forEach((r) => r.classList.remove("drag-over", "dragging"));
    for (const r of rows) {
      r.addEventListener("dragstart", (e) => { from = r.dataset.id; e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", from); r.classList.add("dragging"); });
      r.addEventListener("dragend", () => { from = null; clean(); });
      r.addEventListener("dragover", (e) => { e.preventDefault(); e.dataTransfer.dropEffect = "move"; r.classList.add("drag-over"); });
      r.addEventListener("dragleave", () => r.classList.remove("drag-over"));
      r.addEventListener("drop", async (e) => {
        e.preventDefault(); clean();
        const to = r.dataset.id;
        if (!from || from === to) return;
        const ids = rows.map((x) => x.dataset.id);
        const i = ids.indexOf(from), j = ids.indexOf(to);
        if (i < 0 || j < 0) return;
        ids.splice(i, 1);
        ids.splice(i < j ? ids.indexOf(to) + 1 : ids.indexOf(to), 0, from);
        for (const id of ids) { const el = rows.find((x) => x.dataset.id === id); if (el) box.appendChild(el); }
        try {
          await api("/api/ordre", { ids, by: "the owner" });
          delete cache.act;
          toast("Ordre enregistre");
          render();
        } catch (err) { /* api() a deja signale l'erreur */ }
      });
    }
  }
  UX.wireOrderDrag = wireOrderDrag;
  UX.agentCard = agentCard;

  // Actions rapides d'une ligne « à traiter » : chacune réutilise une action existante du serveur.
  const QA = {
    requeue: { icon: "redo", label: "Remettre en file d'attente", hint: "Retente les étapes en panne, à leur tour normal dans la file" },
    now: { icon: "bolt", label: "Relancer tout de suite", hint: "Retente et passe en tête de file : démarre dès que la carte graphique est libre" },
    cancel: { icon: "x", label: "Annuler la demande", hint: "Arrête la demande (clique deux fois pour confirmer)" },
  };
  const qaButtons = (id, project = "") => `<span class="ux-acts">${Object.entries(QA).filter(([k]) => !(project && k === "cancel")).map(([k, q]) => `<button type="button" class="ux-act${k === "cancel" ? " danger" : ""}" data-qa="${k}" data-id="${esc(id)}"${project ? ` data-project="${esc(project)}"` : ""} title="${esc(q.label + " : " + q.hint)}" aria-label="${esc(q.label)}">${ico(q.icon, 16)}</button>`).join("")}</span>`;
  function attentionRows(o) {
    const items = (((o.triage && o.triage.items) || [])).filter((i) => i.kind !== "decision");
    const dec = (o.decisions || []).map((d) => decisionCard(d)).join("");
    const rows = items.map((i) => {
      const main = `<a class="main" href="${esc(String(i.href || "").replace(/^#\/code\//, "#/dev/"))}"><b>${esc(i.ticket_title || i.title)}</b><span>${esc(KIND_FR[i.kind] || i.kind)}${i.ticket_title && i.title ? " · " + esc(titreFr(i.title)) : ""}${i.reason ? " · " + esc(reasonFr(i.reason).slice(0, 120)) : ""}</span></a>`;
      const cm = i.kind === "code_blocked" ? /^#\/code\/([^/]+)\/([^/?]+)/.exec(i.href || "") : null;
      const acts = cm ? qaButtons(decodeURIComponent(cm[2]), decodeURIComponent(cm[1])) : i.ticket_id && ["task_failed", "special_failed"].includes(i.kind) ? qaButtons(i.ticket_id) : UX.dot(i.kind === "to_validate" ? "warn" : "err");
      return `<div class="ux-row ux-att">${main}${acts}</div>`;
    }).join("");
    return { html: `${dec ? `<div class="feed">${dec}</div>` : ""}${rows ? `<div class="ux-list">${rows}</div>` : ""}`, n: (o.decisions || []).length + items.length };
  }
  document.addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-qa]");
    if (!b) return;
    ev.preventDefault();
    const kind = b.dataset.qa, id = b.dataset.id, proj = b.dataset.project;
    if (kind === "cancel" && !b.dataset.armed) {
      b.dataset.armed = "1"; b.classList.add("armed"); b.title = "Clique encore pour annuler la demande";
      setTimeout(() => { delete b.dataset.armed; b.classList.remove("armed"); }, 5000);
      return;
    }
    b.disabled = true;
    try {
      if (proj) {
        const u = `/api/code/${encodeURIComponent(proj)}/tickets/${encodeURIComponent(id)}`;
        await api(u, { action: "relancer", by: "the owner" });
        if (kind === "now") { await api(u, { action: "priorite", value: 0, by: "the owner" }); toast("Relancé en tête de file de code"); } else toast("Remis dans la file de code");
      } else if (kind === "requeue") { await api(`/api/subjects/${encodeURIComponent(id)}`, { action: "resume" }); toast("Remise en file d'attente"); }
      else if (kind === "now") { await api(`/api/tickets/${encodeURIComponent(id)}`, { action: "resume_now" }); toast("Relancée : en tête de file, démarre dès que la carte est libre"); }
      else { await api(`/api/tickets/${encodeURIComponent(id)}`, { action: "cancel", reason: "annulée depuis l'écran d'accueil" }); toast("Demande annulée"); }
      cache.act = null; render();
    } catch (e) { toast(String((e && e.message) || e)); b.disabled = false; }
  });

  // Projets en cours : avancement réel de chaque projet (étapes terminées / étapes prévues de ses demandes), comme l'ancienne vue Projets.
  function projetsPanel(a) {
    const rows = (a.projects || []).map((p) => ({ p, g: projectProgress(p, a.tickets) })).filter((r) => r.g.enCours > 0).sort((x, y) => y.g.enCours - x.g.enCours || y.g.pct - x.g.pct).slice(0, 6);
    const body = rows.length ? `<div class="ux-list">${rows.map(({ p, g }) => `<a class="ux-row" href="#/projects?projet=${encodeURIComponent(p.id)}"><span class="main"><b>${esc(p.name || p.id)}</b><span>${g.enCours} demande${g.enCours > 1 ? "s" : ""} en cours${g.total ? ` · ${g.done}/${g.total} étapes` : ""}</span><span>${UX.bar(g.done, g.total)}</span></span><span class="meta">${g.total ? g.pct + " %" : "—"}</span></a>`).join("")}</div>` : UX.empty("Aucun projet n'a de demande en cours.");
    return UX.panel("Projets en cours", `${body}<div style="margin-top:8px"><a class="ux-link" href="#/projects">Tous les projets →</a></div>`, {});
  }

  // ------------------------------------------------------------ ACCUEIL
  async function accueil() {
    // Accueil = Quartier général : une vue d'ensemble bâtie sur les mêmes faits que Parcours,
    // l'équipe et les missions. Les autres panneaux détaillés restent sur leurs espaces dédiés.
    const root = UX.mount("accueil", () => `${UX.region("head")}
      <div class="ux-stack">${UX.region("parcours")}${UX.region("compose")}${UX.region("kpis")}${UX.region("quartier")}
        <div class="ux-cols"><div class="ux-stack">${UX.region("attention")}${UX.region("working")}</div>
        <div class="ux-stack">${UX.region("projets")}${UX.region("missions")}${UX.region("resources")}${UX.region("events")}</div></div>${UX.region("results")}</div>`);
    const [a, par, team, prod, jr] = await Promise.all([D.activity(), D.parcours(), softApi("/api/equipe"), D.products(8), D.journal(10)]);
    paintBadges(a);
    const w = workers(a), o = a.o;
    const run = a.tickets.filter((t) => TICKET_GROUP(t) === "run");
    const ask = a.tickets.filter((t) => TICKET_GROUP(t) === "ask");
    const att = attentionRows(o);

    const pause = o.pause_globale && o.pause_globale.active;
    const state = pause ? "L'usine est en pause." : w.length ? `L'usine produit : ${w.length} étape${w.length > 1 ? "s" : ""} en cours.` : "L'usine est au repos : rien n'est en cours.";
    UX.fill(root, "head", UX.head("Quartier général", "L’équipe, ses missions et ses progrès, d’après les productions réelles.", `<a class="ux-link" href="#/resultats">Derniers résultats →</a><a class="ux-link" href="#/parcours">Parcours complet →</a><a class="ux-link" href="#/cockpit">Cockpit détaillé →</a>`));
    // Le grand panneau de démarrage n'a de sens qu'avant la première réalisation (ou s'il a été mis de côté).
    // Une fois le résultat acquis, le Quartier général prend toute la place et renvoie vers Parcours.
    const showOnboarding = Boolean(par && (par.scan_required || par.deferred_at || !par.first_result));
    UX.fill(root, "parcours", showOnboarding && window.UsineParcours ? window.UsineParcours.html(par) : "");
    const emptyTeam = { summary: { agent_count: 0, active: 0, available: 0, underused: 0, underused_names: [] }, agents: [], relations: [], events: [], game_master: {} };
    UX.fill(root, "quartier", window.UsineQuartier ? window.UsineQuartier.html({ team: team || emptyTeam, parcours: par || {} }) : "");
    if (root.dataset.fresh) {
      UX.fill(root, "compose", `${UX.composerHtml({ id: "home", placeholder: "Lancer une mission : décris ce que l'usine doit produire…", projects: UX.projectsOf(a), line: "" })}`);
      UX.wireComposer(root, "home", { onDone: () => { cache.act = null; render(); } });
    }
    try { window.UsineParcours?.applyPendingPrefill?.(); } catch (e) { /* préremplissage facultatif */ }
    const gpu = o.gpu_state || {};
    const gpuTxt = (GPU_STATE_FR[gpu.state] || [, "—"])[1];
    UX.fill(root, "kpis", `<div class="ux-kpis">${[
      UX.stat("Missions actives", run.length + ask.length, { tone: run.length ? "live" : "", sub: `${new Set(w.map((x) => x.ticket_id)).size} avec une étape en cours · ${Math.max(0, run.length - new Set(w.map((x) => x.ticket_id)).size)} en file${ask.length ? ` · ${ask.length} à décider` : ""}`, href: "#/missions" }),
      UX.stat("Agents au travail", w.length, { tone: w.length ? "live" : "", sub: w.length ? "étapes en cours de fabrication" : "aucune étape en cours", href: "#/agents" }),
      UX.stat("À traiter par toi", att.n, { tone: att.n ? "hot" : "good", sub: att.n ? "voir ce qui attend" : "rien ne t'attend", scroll: att.n ? "attention" : "" }),
      UX.stat("Carte graphique", gpuTxt, { sub: (o.gpu && o.gpu.card && o.gpu.card.total_mb) ? `${go(o.gpu.card.used_mb || 0)} / ${go(o.gpu.card.total_mb)}` : "", href: "#/ressources" }),
    ].join("")}</div>`);
    UX.fill(root, "attention", att.n ? UX.panel("Demande ton intervention", att.html, { sub: `${att.n}` }) : "");
    const top = w.slice(0, 4);
    UX.fill(root, "working", UX.panel("Agents au travail", top.length ? `<div class="ux-grid">${top.map((x) => agentCard(x)).join("")}</div>${w.length > 4 ? `<div style="margin-top:10px"><a class="ux-link" href="#/agents">Voir les ${w.length} agents →</a></div>` : ""}` : UX.empty(pause ? "L'usine est en pause : personne ne travaille." : "Aucun agent n'est au travail pour l'instant."), { sub: w.length ? `${w.length} en cours` : "" }));
    const media = (prod && prod.media) || [];
    const del = (prod && prod.deliverables) || [];
    UX.fill(root, "results", UX.panel("Derniers résultats", media.length || del.length ? `<div class="ux-gallery">${[...del.slice(0, 2), ...media].slice(0, 8).map(UX.media).join("")}</div><div style="margin-top:10px"><a class="ux-link" href="#/studio/galerie">Ouvrir la galerie →</a></div>` : UX.empty("Aucune production pour l'instant."), { href: "#/resultats" }));
    UX.fill(root, "projets", projetsPanel(a));
    const live = [...ask, ...run].slice(0, 6);
    const spByT = Object.fromEntries(a.special.map((s) => [s.ticket_id, s]));
    const projNames = projNamesOf(a);
    UX.fill(root, "missions", UX.panel("Missions en file", live.length ? `<div class="ux-list">${live.map((t) => missionRow(t, spByT[t.id], false, projNames)).join("")}</div><div style="margin-top:8px"><a class="ux-link" href="#/missions">Toutes les missions →</a></div>` : UX.empty("Aucune mission active."), {}));
    const c = (o.gpu && o.gpu.card) || {};
    const pct = c.total_mb ? Math.round((100 * (c.used_mb || 0)) / c.total_mb) : null;
    UX.fill(root, "resources", UX.panel("Ressources", `<div class="ux-list">
      ${UX.row({ icon: "cpu", title: c.name || "Carte graphique", sub: pct != null ? `mémoire ${pct} % · calcul ${Math.round(Number(c.util) || 0)} %` : "mesure indisponible", meta: gpuTxt, href: "#/ressources" })}
      ${UX.row({ icon: "models", title: "Modèles", sub: (o.gpu && (o.gpu.models || []).length) ? `${o.gpu.models.length} chargé${o.gpu.models.length > 1 ? "s" : ""} sur la carte` : "aucun modèle de l'usine chargé", href: "#/models" })}
      ${pause ? UX.row({ tone: "warn", title: "Usine en pause", sub: "la reprise est dans la barre du haut" }) : ""}</div>`, {}));
    const ev = ((jr && jr.entries) || []).filter((e) => ["delivered", "blocked", "decided"].includes(e.category)).slice(0, 6);
    UX.fill(root, "events", UX.panel("Événements importants", ev.length ? `<div class="ux-list">${ev.map((e) => UX.row({ tone: { delivered: "ok", blocked: "err", decided: "warn" }[e.category], title: e.title, sub: e.actor, meta: UX.ago(e.at), href: e.href })).join("")}</div><div style="margin-top:8px"><a class="ux-link" href="#/journal">Journal complet →</a></div>` : UX.empty("Rien d'important récemment."), {}));
    root.title = state;
  }

  // ------------------------------------------------------------ MISSIONS
  const M_TABS = [["en-cours", "En file"], ["a-decider", "À décider"], ["terminees", "Terminées"], ["echecs", "Échecs"], ["planifiees", "Planifiées"]];
  async function missions(arg, arg2, tab) {
    const cur = M_TABS.some(([k]) => k === tab) ? tab : "en-cours";
    const root = UX.mount("missions", () => `${UX.region("head")}<div class="ux-stack">${UX.region("compose")}${UX.region("tabs")}${UX.region("list")}</div>`);
    const [a, plan] = await Promise.all([D.activity(), D.missions()]);
    paintBadges(a);
    const spByT = Object.fromEntries(a.special.map((s) => [s.ticket_id, s]));
    const projNames = projNamesOf(a);
    const groups = { "en-cours": a.tickets.filter((t) => TICKET_GROUP(t) === "run" || TICKET_GROUP(t) === "pause"), "a-decider": a.tickets.filter((t) => TICKET_GROUP(t) === "ask"), terminees: a.tickets.filter((t) => TICKET_GROUP(t) === "done"), echecs: a.tickets.filter((t) => TICKET_GROUP(t) === "fail") };
    UX.fill(root, "head", UX.head("Missions", "Ce que tu as demandé à l'usine, de l'idée à la livraison. Chaque ligne ouvre le détail, les étapes et les preuves.", `<a class="ux-link" href="#/tickets?tab=produits">Derniers produits →</a><a class="ux-link" href="#/tickets">Toutes les productions (vue détaillée) →</a><a class="ux-link" href="#/ordre">Ordre de la file →</a>`));
    if (root.dataset.fresh) {
      UX.fill(root, "compose", UX.composerHtml({ id: "missions", placeholder: "Nouvelle mission : décris le résultat attendu, les contraintes, ce qui prouve que c'est réussi…", projects: UX.projectsOf(a), line: "", rows: 4 }));
      UX.wireComposer(root, "missions", { onDone: (r) => { cache.act = null; location.hash = `#/tickets/${r.ticket.id}`; } });
    }
    UX.fill(root, "tabs", UX.seg(M_TABS.filter(([k]) => k !== "planifiees" || (plan && plan.length)).map(([k, l]) => ({ key: k, label: l, href: hashOf("/missions", { tab: k === "en-cours" ? "" : k }), n: k === "planifiees" ? (plan || []).length : (groups[k] || []).length })), cur));
    let body;
    if (cur === "planifiees") {
      body = (plan || []).length ? `<div class="ux-list">${plan.map((m) => UX.row({ icon: "events", title: m.name || m.text || m.id, sub: m.schedule || m.every || m.daily || "", meta: m.next_at ? `prochaine : ${when(m.next_at)}` : (m.enabled === false ? "en pause" : "") })).join("")}</div>` : UX.empty("Aucune mission planifiée.");
    } else {
      let list = groups[cur] || [];
      if (cur === "en-cours") {
        const ord = await api("/api/ordre").catch(() => null);
        const rank = new Map(((ord && ord.items) || []).map((x, i) => [x.id, i]));
        list = list.slice().sort((x, y) => (rank.has(x.id) ? rank.get(x.id) : 1e9) - (rank.has(y.id) ? rank.get(y.id) : 1e9));
      }
      body = list.length ? `<div class="ux-list">${list.slice(0, 80).map((t) => missionRow(t, spByT[t.id], cur === "en-cours", projNames)).join("")}</div>${list.length > 80 ? `<div class="ux-note" style="margin-top:10px">${list.length - 80} missions plus anciennes : voir « Toutes les productions ».</div>` : ""}` : UX.empty({ "en-cours": "Aucune mission en cours : lance-en une ci-dessus.", "a-decider": "Rien n'attend ta décision.", terminees: "Aucune mission terminée.", echecs: "Aucun échec : tout ce qui a été lancé est passé ou continue." }[cur]);
    }
    UX.fill(root, "list", UX.panel(M_TABS.find(([k]) => k === cur)[1], body, {}));
    if (cur === "en-cours") UX.wireOrderDrag(root);
  }
  setInterval(() => typeof liveTick === "function" && liveTick("missions", 8000), 5000);
  setInterval(() => typeof liveTick === "function" && liveTick("accueil", 8000), 5000);
  setInterval(() => typeof liveTick === "function" && liveTick("agentsLive", 8000), 5000);

  // ------------------------------------------------------------ AGENTS (supervision, sans intervention requise)
  const A_TABS = [["activite", "Activité"], ["equipe", "Équipe"], ["relations", "Relations"], ["historique", "Historique"]];
  async function agentsLive(arg, arg2, tab) {
    const cur = A_TABS.some(([k]) => k === tab) ? tab : "activite";
    const root = UX.mount("agents", () => `${UX.region("head")}<div class="ux-stack">${UX.region("kpis")}${UX.region("tabs")}${UX.region("body")}</div>`);
    const a = await D.activity();
    paintBadges(a);
    const w = workers(a);
    const att = attentionRows(a.o);
    const live = a.special.filter((s) => !["done", "failed", "cancelled"].includes(s.status));
    const stuck = groupTriageItems(((a.o.triage && a.o.triage.items) || []).filter((i) => ["task_failed", "special_failed", "code_blocked"].includes(i.kind))).length;
    const headCopy = {
      activite: "Un agent, ici, c'est une étape de mission en cours de fabrication par un outil (ComfyUI, modèle de langage, usine de code…). Chaque carte dit : pour quelle mission, quelle étape, quelle spécialité et quel outil, depuis quand. Les agents restent autonomes ; tu consultes sans intervenir.",
      equipe: "Le quartier général de votre équipe : chaque niveau, XP et compétence est relu depuis les fiches et les missions réelles. Cliquez un agent pour ouvrir son arbre de compétences, son programme et ses preuves.",
      relations: "Qui travaille avec qui, à quelle fréquence et avec quelle réussite. La fréquence et la qualité sont deux mesures distinctes ; la complémentarité compare seulement les compétences déjà maîtrisées.",
      historique: "Les faits déjà enregistrés par l’Usine, sans reconstruction ni activité simulée.",
    };
    UX.fill(root, "head", UX.head("Agents", headCopy[cur], `<a class="ux-link" href="#/fiches">Fiches métiers des agents →</a>`));
    UX.fill(root, "kpis", cur === "activite" ? `<div class="ux-kpis">${[
      UX.stat("Agents au travail", w.length, { tone: w.length ? "live" : "" }),
      UX.stat("Missions suivies", live.length),
      UX.stat("Blocages", stuck, { tone: stuck ? "bad" : "good", sub: stuck ? "" : "aucun" }),
      UX.stat("À décider", (a.o.decisions || []).length, { tone: (a.o.decisions || []).length ? "hot" : "", href: (a.o.decisions || []).length ? "#/talk?tab=decider" : "" }),
    ].join("")}</div>` : "");
    UX.fill(root, "tabs", UX.seg(A_TABS.map(([k, l]) => ({ key: k, label: l, href: hashOf("/agents", { tab: k === "activite" ? "" : k }) })), cur));
    if (cur === "activite") {
      // Sous-agents : les autres étapes de la mission de chaque agent actif (lues à la demande, une fois par mission).
      const tids = [...new Set(w.filter((x) => x.kind === "step").map((x) => x.ticket_id))].slice(0, 6);
      const detail = Object.fromEntries(await Promise.all(tids.map(async (id) => [id, await D.ticketTasks(id)])));
      const subsOf = (x) => ((detail[x.ticket_id] && detail[x.ticket_id].tasks) || []).filter((t) => t.id !== x.key && t.capability !== "plan.request" && !t.superseded && t.status !== "cancelled");
      const working = w.length ? `<div class="ux-grid">${w.map((x) => agentCard(x, subsOf(x))).join("")}</div>` : UX.empty("Aucun agent n'est au travail.");
      const queued = live.filter((s) => !s.current).slice(0, 8);
      const blockers = stuck || att.n ? `${att.html}${live.filter((s) => s.state === "blocked").map((s) => UX.row({ tone: "err", title: titreFr(s.title), sub: s.state_reason || "bloquée", href: `#/tickets/${s.ticket_id}` })).join("")}` : UX.empty("Aucun blocage.");
      UX.fill(root, "body", `<div class="ux-cols"><div class="ux-stack">${UX.panel("Au travail", working, { sub: `${w.length}` })}${UX.panel("En attente de leur tour", queued.length ? `<div class="ux-list">${queued.map((s) => UX.row({ tone: s.state === "waiting_gpu" ? "warn" : "", title: titreFr(s.title), sub: (SP_STATE[s.state] || [, s.state])[1] + (s.state_reason ? ` · ${s.state_reason}` : ""), href: `#/tickets/${s.ticket_id}` })).join("")}</div>` : UX.empty("File vide."), {})}</div>
        <div class="ux-stack">${UX.panel("Blocages et décisions", blockers, {})}${UX.panel("Productions récentes", await recentList(), {})}</div></div>`);
    } else if (cur === "equipe") {
      const team = await softApi("/api/equipe");
      if (team && window.UsineEquipe) {
        UX.fill(root, "body", window.UsineEquipe.hqHtml(team));
        window.UsineEquipe.wireHq(team);
      } else {
        const d = await softApi("/api/agent-profiles");
        const ps = (d && d.profiles) || [];
        UX.fill(root, "body", UX.panel("Équipe d'agents", ps.length ? `<div class="ux-list">${ps.map((p) => UX.row({ icon: "agents", title: p.agent_name ? `${p.agent_name} — ${p.agent_role || ""}` : ((p.profession && p.profession.title) || p.agent_id), sub: `${(p.profession && p.profession.mandate) || ""}`.slice(0, 120), meta: `${(p.methods || []).length} méthodes · ${(p.missions || []).length} missions`, href: `#/agents/${encodeURIComponent(p.agent_id)}` })).join("")}</div>` : UX.empty("Aucune fiche d'agent."), { sub: `${ps.length}` }));
      }
    } else if (cur === "relations") {
      const team = await softApi("/api/equipe");
      if (team && window.UsineEquipe) {
        UX.fill(root, "body", window.UsineEquipe.relationsHtml(team));
        window.UsineEquipe.wireRelations(team);
      } else {
        UX.fill(root, "body", UX.panel("Relations entre agents", UX.empty("Les relations ne sont pas disponibles pour l’instant."), {}));
      }
    } else {
      const j = await softApi("/api/journal?limit=60");
      const es = (j && j.entries) || [];
      UX.fill(root, "body", UX.panel("Historique de l'activité", es.length ? `<div class="jr-list">${journalList(es)}</div>` : UX.empty("Rien dans le journal."), {}));
    }
  }
  async function recentList() {
    const p = await D.products(6);
    const m = (p && p.media) || [];
    return m.length ? `<div class="ux-gallery" style="grid-template-columns:repeat(auto-fill,minmax(120px,1fr))">${m.map(UX.media).join("")}</div>` : UX.empty("Aucune production.");
  }

  window.UX = UX;
  // 26/12 (the owner) : ecran dedie « Derniers resultats » — le titre de la section de l'accueil y mene.
  const RES_TABS = [["", "Tout"], ["image", "Images"], ["video", "Videos"], ["audio", "Audio"], ["glb", "3D"], ["livraison", "Livraisons"]];
  let resType = "";
  async function resultats() {
    const root = UX.mount("resultats", () => `${UX.region("head")}${UX.region("filters")}${UX.region("grid")}`);
    const d = await D.products(120);
    const media = (d && d.media) || [], del = (d && d.deliverables) || [];
    const all = [...del, ...media].sort((x, y) => new Date(y.created_at || 0) - new Date(x.created_at || 0));
    UX.fill(root, "head", UX.head("Derniers résultats", "Tous les médias et livrables produits, du plus récent au plus ancien — le dernier fichier de chaque nom, par mission.", `<a class="ux-link" href="#/studio/galerie">Galerie Studio →</a>`));
    const count = (ty) => (ty ? all.filter((x) => x.type === ty).length : all.length);
    UX.fill(root, "filters", `<div class="ux-chips" style="margin-bottom:14px">${RES_TABS.map(([k, l]) => `<button type="button" class="ux-chip${resType === k ? " on" : ""}" data-rt="${k}">${esc(l)} · ${count(k)}</button>`).join("")}</div>`);
    const shown = resType ? all.filter((x) => x.type === resType) : all;
    UX.fill(root, "grid", shown.length ? `<div class="ux-gallery">${shown.map(UX.media).join("")}</div><div class="small off" style="margin-top:10px">${shown.length} élément${shown.length > 1 ? "s" : ""}${resType ? " pour ce filtre" : ""} — le dernier fichier de chaque nom, par mission. Un clic ouvre la mission avec toutes ses versions et ses preuves.</div>` : UX.empty("Aucun résultat pour ce filtre."));
    if (!root._wired) {
      root._wired = true;
      root.addEventListener("click", (e) => { const b = e.target.closest("[data-rt]"); if (b) { resType = b.dataset.rt; render(); } });
    }
  }
  window.UsineStudio = Object.assign(window.UsineStudio || {}, { spaces: Object.assign((window.UsineStudio || {}).spaces || {}, { accueil, missions, agentsLive, resultats }), D, cache });
})();
