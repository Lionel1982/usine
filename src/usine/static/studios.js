// Espaces de travail de l'interface « studio » : Studio Création, Studio Dev, Règnes, Ressources, Paramètres.
// Comme ux.js : aucune donnée inventée, tout vient des routes existantes ; les fonctions d'app.js sont lues à l'appel.
// Chaque espace est indépendant : il s'inscrit dans window.UsineStudio.spaces et ne connaît que UX et D.
(function () {
  "use strict";
  const UX = window.UX, ST_ = window.UsineStudio;
  const D = ST_.D, cache = ST_.cache;
  const ico = (n, s) => window.UsineShell.icon(n, s);
  const alive = (root) => root.isConnected;

  // ============================================================ STUDIO CRÉATION
  // Un outil par type de production, chacun avec son espace et ses réglages. Les réglages sont écrits en clair dans la
  // demande (« Contraintes : … ») : l'usine choisit seule le moteur et le workflow d'après les capacités qu'elle a.
  const PARAM = (label, opts) => ({ label, opts });
  const TOOLS = [
    { id: "image", label: "Image", icon: "image", line: "image", caps: ["media.image"], hint: "Décris l'image : sujet, style, lumière, cadrage…", types: ["image"], match: ["image"], params: [PARAM("Format", ["", "Carré (1:1)", "Portrait (3:4)", "Paysage (16:9)"])] },
    { id: "edition", label: "Édition", icon: "edit", line: "image-edit", caps: ["media.image"], needFile: true, accept: "image/*", hint: "Joins l'image à retoucher, puis décris la modification voulue…", types: ["image"], match: ["image-edit"], params: [PARAM("Fidélité", ["", "Garder le reste de l'image à l'identique", "Interprétation libre"])] },
    { id: "video", label: "Vidéo", icon: "video", line: "video", caps: ["media.video"], hint: "Décris la vidéo : scène, ambiance, mouvements de caméra…", types: ["video"], match: ["video"], params: [PARAM("Durée", ["", "5 secondes", "10 secondes", "30 secondes", "60 secondes"]), PARAM("Format", ["", "Paysage 16:9", "Vertical 9:16"])] },
    { id: "animation", label: "Animation", icon: "anim", line: "animate-image", caps: ["media.video"], needFile: true, accept: "image/*", hint: "Joins l'image à mettre en mouvement, puis décris l'animation…", types: ["video"], match: ["animate-image"], params: [PARAM("Durée", ["", "5 secondes", "10 secondes"])] },
    { id: "audio", label: "Audio", icon: "audio", line: "", prefix: "Audio : ", caps: ["audio.voice", "audio.sfx", "audio.sfx_real"], hint: "Voix off, bruitage, ambiance : décris le son voulu…", types: ["audio"], match: [], params: [PARAM("Type", ["", "Voix off", "Bruitage", "Ambiance sonore"])] },
    { id: "musique", label: "Musique", icon: "music", line: "", prefix: "Musique : ", caps: ["audio.music"], hint: "Genre, ambiance, instruments, usage (menu de jeu, générique…)…", types: ["audio"], match: [], params: [PARAM("Durée", ["", "30 secondes", "1 minute", "2 minutes"])] },
    { id: "3d", label: "3D", icon: "cube", line: "model-3d", caps: ["3d.refine", "photo.scene", "scene.assemble3d", "3d.parametric.scad"], accept: "image/*", hint: "Décris l'objet ou la figurine. Une photo ou un croquis peut servir de référence.", types: ["glb"], match: ["model-3d"], params: [PARAM("Sortie", ["", "Figurine imprimable en résine", "Modèle pour jeu (GLB)"])] },
  ];
  const TOOL_OF = Object.fromEntries(TOOLS.map((t) => [t.id, t]));
  const GAL = [["", "Tout"], ["image", "Images"], ["video", "Vidéos"], ["audio", "Audio"], ["glb", "3D"], ["livraison", "Livraisons"]];
  const galState = { type: "", project: "", tier: "", view: "visible", group: false };

  const enginesOf = (cmp, caps) => ((cmp && cmp.components) || []).filter((c) => (c.capabilities || []).some((x) => caps.includes(x.name)));
  const engineOk = (c) => c.enabled !== false && c.available !== false;

  async function studioCreation(tool) {
    const id = tool === "galerie" ? "galerie" : TOOL_OF[tool] ? tool : "image";
    const root = UX.mount("creation", () => `${UX.region("head")}${UX.region("tools")}<div data-r="main"></div>`);
    const [a, cmp] = await Promise.all([D.activity(), D.components()]);
    const t = TOOL_OF[id];
    UX.fill(root, "head", UX.head("Studio Création", "Une interface par type de production. Tu décris, l'usine choisit le moteur et le workflow selon les capacités disponibles : aucun nœud à manipuler.", ""));
    UX.fill(root, "tools", `<nav class="ux-tools" aria-label="Outils de création">${TOOLS.map((x) => {
      const eng = enginesOf(cmp, x.caps), ok = eng.some(engineOk);
      return `<a class="ux-tool${x.id === id ? " on" : ""}" href="#/studio/${x.id}" title="${ok ? "Moteur disponible" : eng.length ? "Moteurs indisponibles pour l'instant" : "Aucun moteur déclaré"}">${ico(x.icon, 17)}${x.label}<span class="dot${ok ? "" : " off"}"></span></a>`;
    }).join("")}<a class="ux-tool${id === "galerie" ? " on" : ""}" href="#/studio/galerie">${ico("gallery", 17)}Galerie</a></nav>`);
    const host = root.querySelector('[data-r="main"]');
    if (id === "galerie") return gallery(root, host);
    // Les zones du bas sont recréées quand on change d'outil ; le texte en cours d'écriture est gardé par outil (brouillon).
    if (host.dataset.tool !== id) {
      host.dataset.tool = id;
      host.innerHTML = `<div class="ux-cols"><div class="ux-stack">${UX.region("composer")}${UX.region("engines")}</div><div class="ux-stack">${UX.region("live")}${UX.region("made")}</div></div>`;
      host._h = null;
      const params = t.params.map((p) => `<select data-param="${esc(p.label)}" aria-label="${esc(p.label)}">${p.opts.map((o) => `<option value="${esc(o)}">${esc(o || `${p.label} : auto`)}</option>`).join("")}</select>`).join("");
      UX.fill(host, "composer", UX.panel(t.label, UX.composerHtml({ id: `studio-${id}`, placeholder: t.hint, projects: UX.projectsOf(a), line: null, accept: t.accept || "", needFile: !!t.needFile, extra: params ? `<div class="bar-row">${params}</div>` : "", cta: "Créer", rows: 5 }), {}));
      UX.wireComposer(host, `studio-${id}`, {
        lineFixed: t.line, titlePrefix: t.prefix || "", needFile: !!t.needFile,
        compose: (txt, form) => {
          if (!txt) return "";
          const cons = [...form.querySelectorAll("[data-param]")].filter((s) => s.value).map((s) => `${s.dataset.param} : ${s.value}`);
          return cons.length ? `${txt}\n\nContraintes : ${cons.join(" ; ")}.` : txt;
        },
        onDone: () => { cache.act = null; render(); },
      });
    }
    const eng = enginesOf(cmp, t.caps);
    UX.fill(host, "engines", UX.panel("Moteurs", eng.length ? `<div class="ux-list">${eng.map((c) => UX.row({ tone: engineOk(c) ? "ok" : "err", title: c.name || c.id, sub: engineOk(c) ? (c.availability && c.availability !== "not checked yet" ? c.availability : "disponible") : (c.enabled === false ? "désactivé" : c.availability || "indisponible") })).join("")}</div><div class="small off" style="margin-top:8px">L'usine choisit le moteur et le workflow à chaque mission, selon la disponibilité, la mémoire de la carte et ses essais précédents.</div>` : UX.empty("Aucun moteur déclaré pour cet outil."), { sub: t.caps.join(" · ") }));
    const mine = a.special.filter((s) => (t.match.length ? t.match.includes(s.line) : (t.prefix && String(s.title).startsWith(t.prefix))) && !["done", "cancelled"].includes(s.status));
    UX.fill(host, "live", UX.panel("En cours dans cet outil", mine.length ? `<div class="ux-list">${mine.map((s) => {
      const m = s.media, pct = m && m.total ? Math.round((100 * (m.fait || 0)) / m.total) : null;
      return `<a class="ux-row" href="#/tickets/${esc(s.ticket_id)}"><span class="main"><b>${esc(titreFr(s.title))}</b><span>${esc((SP_STATE[s.state] || [, s.status])[1])}${s.current ? ` · ${esc(titreFr(s.current))}` : ""}${pct != null ? ` · ${m.fait || 0}/${m.total}` : ""}</span></span>${UX.dot(s.status === "failed" ? "err" : s.state === "blocked" ? "err" : "run")}</a>`;
    }).join("")}</div>` : UX.empty("Rien en cours ici."), {}));
    const prod = await D.products(60);
    const items = ((prod && prod.media) || []).filter((m) => t.types.includes(m.type)).slice(0, 12);
    UX.fill(host, "made", UX.panel("Dernières productions", items.length ? `<div class="ux-gallery" style="grid-template-columns:repeat(auto-fill,minmax(130px,1fr))">${items.map(UX.media).join("")}</div>` : UX.empty("Aucune production de ce type."), { actions: `<a class="ux-link" href="#/studio/galerie">Galerie →</a>` }));
  }

  async function gallery(root, host) {
    if (host.dataset.tool !== "galerie") { host.dataset.tool = "galerie"; host.innerHTML = `${UX.region("filters")}${UX.region("grid")}`; }
    const d = await D.products(120, galState.project);
    const media = (d && d.media) || [], del = (d && d.deliverables) || [];
    const all = [...del, ...media].sort((x, y) => new Date(y.created_at || 0) - new Date(x.created_at || 0));
    const byType = galState.type ? all.filter((m) => m.type === galState.type) : all;
    // visibilité : par défaut on ne voit que les productions visibles (l'oeil), avec « Masquées » et « Toutes » en filtre
    const nHidden = byType.filter((m) => UX.isHidden(m)).length;
    const byView = galState.view === "all" ? byType : galState.view === "hidden" ? byType.filter((m) => UX.isHidden(m)) : byType.filter((m) => !UX.isHidden(m));
    const tierCount = (t) => byView.filter((m) => (t === "none" ? !UX.tierOf(m) : UX.tierOf(m) === t)).length;
    const shown = galState.tier ? byView.filter((m) => (galState.tier === "none" ? !UX.tierOf(m) : UX.tierOf(m) === galState.tier)) : byView;
    const count = (ty) => (ty ? all.filter((m) => m.type === ty).length : all.length);
    const projects = (d && d.projects) || [];
    const TIER_CHIPS = [["", `Tous paliers · ${byView.length}`], ...UX.TIERS.map((t) => [t, `${t} · ${tierCount(t)}`]), ["none", `Sans note · ${tierCount("none")}`]];
    const VIEWS = [["visible", "Visibles"], ["hidden", `Masquées · ${nHidden}`], ["all", "Toutes"]];
    UX.fill(host, "filters", `<div class="ux-actions" style="margin-bottom:10px;justify-content:space-between"><div class="ux-chips">${GAL.map(([k, l]) => `<button type="button" class="ux-chip${galState.type === k ? " on" : ""}" data-gal="${k}">${l} · ${count(k)}</button>`).join("")}</div>
      <select id="gal-project" aria-label="Projet"><option value="">Tous les projets</option>${projects.map((p) => `<option value="${esc(p.id)}"${galState.project === p.id ? " selected" : ""}>${esc(p.name)} (${p.count})</option>`).join("")}</select></div>
      <div class="ux-actions" style="margin-bottom:14px;justify-content:space-between"><div class="ux-chips" aria-label="Palier">${TIER_CHIPS.map(([k, l]) => `<button type="button" class="ux-chip tier-chip${galState.tier === k ? " on" : ""}${UX.TIERS.includes(k) ? ` t${k}` : ""}" data-tier="${k}">${l}</button>`).join("")}<label class="small off" style="display:flex;gap:6px;align-items:center;margin-left:10px"><input type="checkbox" id="gal-group"${galState.group ? " checked" : ""}> Grouper par palier</label></div>
      <div class="ux-chips" aria-label="Visibilité">${VIEWS.map(([k, l]) => `<button type="button" class="ux-chip${galState.view === k ? " on" : ""}" data-view="${k}">${l}</button>`).join("")}</div></div>`);
    const grid = (list) => `<div class="ux-gallery">${list.map(UX.media).join("")}</div>`;
    let body;
    if (!shown.length) body = UX.empty(galState.view === "visible" && nHidden ? `Aucune production visible pour ce filtre (${nHidden} masquée${nHidden > 1 ? "s" : ""}).` : "Aucune production pour ce filtre.");
    else if (galState.group && !galState.tier) {
      const groups = [...UX.TIERS, "none"].map((t) => [t, shown.filter((m) => (t === "none" ? !UX.tierOf(m) : UX.tierOf(m) === t))]).filter(([, l]) => l.length);
      body = groups.map(([t, l]) => `<h3 class="ux-tier-h"><span class="ux-tier ${t === "none" ? "none" : `t${t}`}">${t === "none" ? "–" : `<b>${t}</b>`}</span>${t === "none" ? "Sans note" : `Palier ${t}`} · ${l.length}</h3>${grid(l)}`).join("");
    } else body = grid(shown);
    UX.fill(host, "grid", shown.length ? `${body}<div class="small off" style="margin-top:10px">${shown.length} élément${shown.length > 1 ? "s" : ""} — le dernier fichier de chaque nom, par mission. Un clic ouvre la mission ; l'œil masque ou réaffiche toute la mission ; la pastille est la note du juge (S 98-100, A 90-98, B 80-90, C 70-80, D sous 70).</div>` : body);
    if (!host._wired) {
      host._wired = true;
      host.addEventListener("click", (e) => {
        const b = e.target.closest("[data-gal]"); if (b) { galState.type = b.dataset.gal; render(); return; }
        const t = e.target.closest("[data-tier]"); if (t) { galState.tier = t.dataset.tier; render(); return; }
        const v = e.target.closest("[data-view]"); if (v) { galState.view = v.dataset.view; render(); }
      });
      host.addEventListener("change", (e) => {
        if (e.target.id === "gal-project") { galState.project = e.target.value; render(); }
        if (e.target.id === "gal-group") { galState.group = e.target.checked; render(); }
      });
      document.addEventListener("ux:visibility", () => { if (host.isConnected && host.dataset.tool === "galerie") render(); });
    }
  }
  setInterval(() => typeof liveTick === "function" && liveTick("studioCreation", 8000), 5000);

  // ============================================================ STUDIO DEV
  const DEV_FILTERS = [["actifs", "Actifs"], ["valider", "À valider"], ["bloque", "Bloqués"], ["tout", "Tout"]];
  const devFilter = () => sessionStorage.getItem("usine.devfilter") || "actifs";
  const keepTk = (f, s) => (f === "tout" ? true : f === "valider" ? s === "a_valider" : f === "bloque" ? s === "bloque" : ["en_cours", "a_valider", "bloque", "a_faire"].includes(s));
  const ST_TONE = { en_cours: "run", a_valider: "warn", bloque: "err", fait: "ok", a_faire: "", abandonne: "", decoupe: "" };
  const roleOf = (e) => (/architecte|planif/.test(e.etape || "") ? "Architecte" : /redacteur|rédacteur/.test(e.etape || "") ? "Rédacteur" : /relecture/.test(e.etape || "") ? "Relecteur" : /controle|contrôle|lint|non_regression|juge/.test(e.etape || "") ? "Contrôleur" : /capture|design/.test(e.etape || "") ? "Vérificateur visuel" : /simplif|decoup|redecoup/.test(e.etape || "") ? "Découpeur" : "Développeur");
  const pretty = (p) => ((window.UsineStudio.names || {})[p]) || String(p).replace(/[-_]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

  function devTree(a, codes, sel) {
    const f = devFilter();
    const live = Object.fromEntries((a.o.code || []).map((c) => [c.project, c]));
    const rows = codes.map((c) => {
      const tks = (c.tickets || []).filter((t) => keepTk(f, t.statut));
      const counts = (c.tickets || []).reduce((m, t) => ((m[t.statut] = (m[t.statut] || 0) + 1), m), {});
      const hot = (counts.a_valider || 0) + (counts.en_cours || 0);
      return `<details class="ux-tree-proj" ${sel.project === c.project || hot ? "open" : ""}><summary>${ico("folder", 16)}<a href="#/dev/${esc(c.project)}" style="color:inherit;text-decoration:none">${esc(pretty(c.project))}</a>${live[c.project] && live[c.project].current ? UX.dot("run") : ""}<span class="n">${counts.a_valider ? `${counts.a_valider} à valider · ` : ""}${(c.tickets || []).length}</span></summary>
        ${tks.slice(0, 40).map((t) => `<a class="ux-tk${sel.project === c.project && sel.id === t.id ? " on" : ""}" href="#/dev/${esc(c.project)}/${esc(t.id)}">${UX.dot(ST_TONE[t.statut])}<span class="t">${esc(t.titre)}</span><code>${esc(t.id)}</code></a>`).join("") || `<div class="small off" style="padding:4px 22px">Rien dans ce filtre.</div>`}
        ${tks.length > 40 ? `<div class="small off" style="padding:4px 22px">+ ${tks.length - 40} autres</div>` : ""}</details>`;
    }).join("");
    return `<div class="ux-chips">${DEV_FILTERS.map(([k, l]) => `<button type="button" class="ux-chip${f === k ? " on" : ""}" data-devf="${k}">${l}</button>`).join("")}</div>${rows || UX.empty("Aucun projet de code.")}`;
  }

  async function studioDev(project, id, tab) {
    const root = UX.mount("dev", () => `${UX.region("head")}<div class="ux-dev"><aside class="ux-dev-side">${UX.region("tree")}</aside><div class="ux-stack" data-r="work"></div></div>`);
    const [a, codes] = await Promise.all([D.activity(), D.code(), D.names()]);
    const list = (codes || []).slice().sort((x, y) => (y.tickets || []).filter((t) => ["a_valider", "en_cours"].includes(t.statut)).length - (x.tickets || []).filter((t) => ["a_valider", "en_cours"].includes(t.statut)).length);
    UX.fill(root, "head", UX.head("Studio Dev", "Tes projets de code, les agents qui y travaillent, leurs plans, leurs modifications, leurs tests et leurs livraisons.", `<a class="ux-link" href="#/valider">Tickets à valider →</a><a class="ux-link" href="#/git">Git →</a>`));
    UX.fill(root, "tree", devTree(a, list, { project, id }));
    if (!root._wired) {
      root._wired = true;
      root.addEventListener("click", (e) => { const b = e.target.closest("[data-devf]"); if (b) { sessionStorage.setItem("usine.devfilter", b.dataset.devf); render(); } });
    }
    const work = root.querySelector('[data-r="work"]');
    if (!project) return devHome(root, a, list);
    if (!id) return devProject(root, a, list.find((c) => c.project === project), project);
    return devTicket(root, project, id, tab);
  }

  function devHome(root, a, list) {
    const all = list.flatMap((c) => (c.tickets || []).map((t) => ({ ...t, project: c.project })));
    const by = (s) => all.filter((t) => t.statut === s);
    const row = (t) => UX.row({ tone: ST_TONE[t.statut], title: t.titre, sub: `${pretty(t.project)} · ${t.id}`, href: `#/dev/${t.project}/${t.id}` });
    const cur = (a.o.code || []).filter((c) => c.current);
    UX.fill(root, "work", `<div class="ux-kpis">${[
      UX.stat("En cours", cur.length, { tone: cur.length ? "live" : "", sub: "agents de code au travail" }),
      UX.stat("À valider", by("a_valider").length, { tone: by("a_valider").length ? "hot" : "good", href: "#/valider" }),
      UX.stat("Bloqués", by("bloque").length, { tone: by("bloque").length ? "bad" : "good" }),
      UX.stat("À faire", by("a_faire").length),
    ].join("")}</div>
    ${UX.panel("Agents de code au travail", cur.length ? `<div class="ux-grid">${cur.map((c) => UX.agentCard({ kind: "code", project: c.project, ticket_id: c.current.id, mission: `${pretty(c.project)} · ${c.current.titre}`, title: phaseFr(c.current.phase || ""), cap: "software.change", engine: "usine de code", essai: c.current.essai, sinceS: c.current.phase_depuis_s, paused: c.paused })).join("")}</div>` : UX.empty("Aucun agent de code n'écrit en ce moment."), {})}
    ${UX.panel("À valider", by("a_valider").length ? `<div class="ux-list">${by("a_valider").slice(0, 12).map(row).join("")}</div>` : UX.empty("Rien à valider."), {})}
    ${UX.panel("Bloqués", by("bloque").length ? `<div class="ux-list">${by("bloque").slice(0, 12).map(row).join("")}</div>` : UX.empty("Aucun ticket bloqué."), {})}`);
  }

  function filesTree(tickets) {
    const m = new Map();
    for (const t of tickets) for (const f of t.fichiers || []) { const e = m.get(f) || []; e.push(t); m.set(f, e); }
    const dirs = new Map();
    for (const [f, ts] of m) { const d = f.includes("/") ? f.slice(0, f.lastIndexOf("/")) : "."; (dirs.get(d) || dirs.set(d, []).get(d)).push([f, ts]); }
    return [...dirs.entries()].sort((x, y) => x[0].localeCompare(y[0]));
  }

  async function devProject(root, a, c, project) {
    if (!c) return UX.fill(root, "work", UX.panel(pretty(project), UX.empty("Projet de code introuvable."), {}));
    const liveC = (a.o.code || []).find((x) => x.project === project);
    const tks = c.tickets || [];
    const cnt = (s) => tks.filter((t) => t.statut === s).length;
    const tl = (s, n) => tks.filter((t) => t.statut === s).slice(0, n).map((t) => UX.row({ tone: ST_TONE[s], title: t.titre, sub: t.id, href: `#/dev/${project}/${t.id}` })).join("");
    const folders = filesTree(tks.filter((t) => ["en_cours", "a_valider", "bloque", "a_faire"].includes(t.statut)));
    UX.fill(root, "work", `${UX.head(pretty(project), liveC ? (liveC.current ? `En ce moment : ${phaseFr(liveC.current.phase || "")}` : liveC.paused ? "En pause" : "Aucun ticket en cours") : "", liveC ? pauseControl(liveC) : "")}
      <div class="ux-kpis">${[UX.stat("En cours", cnt("en_cours"), { tone: cnt("en_cours") ? "live" : "" }), UX.stat("À valider", cnt("a_valider"), { tone: cnt("a_valider") ? "hot" : "good" }), UX.stat("Bloqués", cnt("bloque"), { tone: cnt("bloque") ? "bad" : "good" }), UX.stat("À faire", cnt("a_faire")), UX.stat("Faits", cnt("fait"), { tone: "good" })].join("")}</div>
      <div class="ux-cols"><div class="ux-stack">
        ${UX.panel("Livraisons à valider", cnt("a_valider") ? `<div class="ux-list">${tl("a_valider", 12)}</div>` : UX.empty("Rien à valider."), {})}
        ${UX.panel("En cours et prochains", `<div class="ux-list">${tl("en_cours", 6)}${tl("a_faire", 8)}</div>` || UX.empty("Rien."), {})}
        ${cnt("bloque") ? UX.panel("Bloqués", `<div class="ux-list">${tl("bloque", 10)}</div>`, {}) : ""}</div>
      <div class="ux-stack">
        ${UX.panel("Modifications", `<div data-r="git">${UX.empty("Lecture de l'état git…")}</div>`, { sub: "dépôt" })}
        ${UX.panel("Fichiers suivis par les tickets", folders.length ? folders.slice(0, 24).map(([d, fs]) => `<details class="ux-tree-proj"><summary>${ico("folder", 15)}<span>${esc(d)}</span><span class="n">${fs.length}</span></summary>${fs.map(([f, ts]) => `<div class="ux-tk" title="${esc(ts.map((t) => t.id).join(", "))}"><span class="t">${esc(f.split("/").pop())}</span><code>${esc(ts[0].id)}</code></div>`).join("")}</details>`).join("") : UX.empty("Aucun fichier ciblé par un ticket ouvert."), { sub: "tickets ouverts" })}</div></div>`);
    const g = await D.gitOf(project);
    if (!alive(root)) return;
    const el = root.querySelector('[data-r="git"]'); if (!el) return;
    el.innerHTML = g ? `<div class="small off" style="margin-bottom:8px">Branche <b>${esc(g.branche)}</b> · intégration <code>${esc(g.integration || "—")}</code></div>
      ${(g.travail || []).length ? `<div class="ux-sub">Fichiers modifiés non enregistrés</div>${(g.travail || []).slice(0, 12).map((f) => `<div class="ux-file"><div class="row"><code>${esc(f.chemin)}</code><span class="small off">${esc(f.etat || "")}</span><button class="ghost small" data-diff="${esc(project)}|${esc(f.chemin)}">voir le diff</button></div><pre class="log diff ux-diff" hidden></pre></div>`).join("")}` : `<div class="small off">Aucun fichier modifié hors tickets.</div>`}
      <div class="ux-sub">Derniers enregistrements</div><div class="ux-list">${(g.commits_main || []).slice(0, 5).map((x) => UX.row({ icon: "git", title: x.message, sub: `${x.sha} · ${x.auteur || ""}`, meta: x.quand })).join("") || UX.empty("Aucun.")}</div>` : UX.empty("État git indisponible.");
  }

  const actCode = (p, id, action, extra = {}) => api(`/api/code/${encodeURIComponent(p)}/tickets/${encodeURIComponent(id)}`, { action, by: "the owner", ...extra });
  async function devTicket(root, p, id, tab) {
    const d = await softApi(`/api/code/${encodeURIComponent(p)}/tickets/${encodeURIComponent(id)}`);
    if (!d) return UX.fill(root, "work", UX.panel(id, UX.empty("Ticket introuvable."), {}));
    const t = d.ticket, st = t.statut;
    const TABS = [["conversation", "Conversation"], ["plan", "Plan"], ["modifs", "Modifications"], ["tests", "Tests"], ["livraison", "Livraison"]];
    const cur = TABS.some(([k]) => k === tab) ? tab : (st === "a_valider" ? "livraison" : "conversation");
    const head = `<div class="ux-head"><div><h1>${esc(t.titre)}</h1><p>${esc(p)} · ${esc(t.id)} · ${codePill(st)}${d.en_cours ? ` · <b>${esc(phaseFr((d.etat_usine && d.etat_usine.phase) || ""))}</b>` : ""} ${esc(d.fait_par || "")}</p></div><div class="ux-actions"><a class="ux-link" href="#/code/${esc(p)}/${esc(id)}">Fiche complète →</a></div></div>`;
    const seg = UX.seg(TABS.map(([k, l]) => ({ key: k, label: l, href: hashOf(`/dev/${p}/${id}`, { tab: k === "conversation" ? "" : k }) })), cur);
    let body = "";
    if (cur === "conversation") {
      const ev = (d.journal || []).map((e) => [e, sayCode(e)]).filter(([, s]) => s);
      body = UX.panel("Conversation avec les agents", `<div class="ux-chat">${ev.map(([e, s]) => `<div class="ux-msg"><span class="av">${ico("agents", 15)}</span><div class="b"><small>${roleOf(e)} · ${esc((e.t || "").slice(5, 16).replace("T", " "))}${e.essai ? ` · essai ${esc(e.essai)}` : ""}</small>${s}</div></div>`).join("") || UX.empty("Aucun échange pour ce ticket.")}</div>
        ${st === "bloque" ? `<div class="ux-composer" style="margin-top:14px"><textarea id="dev-note" rows="2" placeholder="Donner une piste à l'analyse (facultatif)…"></textarea><div class="bar-row"><span style="flex:1"></span><button class="ghost" id="dev-relance">Relancer tel quel</button><button class="primary" id="dev-analyse">Demander une analyse</button></div></div>` : ""}`, { sub: `${ev.length} échanges` });
    } else if (cur === "plan") {
      const kids = (d.sous_tickets || []).map((x) => UX.row({ tone: ST_TONE[x.statut], title: x.titre, sub: x.id, href: `#/dev/${p}/${x.id}` })).join("");
      body = `${UX.panel("De quoi il s'agit", `<pre class="ux-pre">${esc(d.spec || "—")}</pre>`, {})}
        ${d.plan_ticket ? UX.panel("Plan de l'architecte", `<pre class="ux-pre">${esc(d.plan_ticket)}</pre>`, {}) : ""}
        ${d.plan ? UX.panel(`Plan d'origine ${t.origine ? `(${t.origine})` : ""}`, `<pre class="ux-pre">${esc(d.plan)}</pre>`, {}) : ""}
        ${d.parent || kids ? UX.panel("Découpage", `${d.parent ? `<div class="ux-list">${UX.row({ icon: "target", title: `Ticket d'origine : ${d.parent.titre || d.parent.id}`, href: `#/dev/${p}/${d.parent.id}` })}</div>` : ""}${kids ? `<div class="ux-list">${kids}</div>` : ""}`, {}) : ""}`;
    } else if (cur === "modifs") {
      const commits = d.commits || [];
      body = `${UX.panel("Code livré", commits.length ? commits.map((c) => `<div class="ux-file"><div class="row"><b style="flex:1">${esc(c.message)}</b><span class="small off">${c.dans_main ? "dans main" : "pas encore dans main"} · ${esc(c.sha)} · ${esc(c.quand)}</span></div><pre class="ux-diff">${esc(c.fichiers)}</pre></div>`).join("") : UX.empty("Aucune modification enregistrée pour ce ticket."), {})}
        ${UX.panel("Fichiers du ticket", (t.fichiers || []).length ? `<div class="ux-list">${t.fichiers.map((f) => UX.row({ icon: "code", title: f.split("/").pop(), sub: f })).join("")}</div>` : UX.empty("Aucun."), {})}
        ${(d.bloquants || []).length ? `<div class="ux-note warn">${d.bloquants.length} fichier(s) à toi, non enregistrés, bloquent la validation. Voir la fiche complète.</div>` : ""}`;
    } else if (cur === "tests") {
      const cr = d.controles_relances;
      body = `${UX.panel("Tests du ticket", (t.controles || []).length ? `<div class="ux-list">${t.controles.map((c) => UX.row({ icon: "flask", title: typeof c === "string" ? c : c.cmd })).join("")}</div>` : UX.empty("Aucun test propre au ticket."), { actions: `<button class="ghost small" id="dev-ctl">Relancer les contrôles</button>` })}
        ${pipeline(d)}
        ${cr ? UX.panel("Derniers contrôles relancés", `<div class="ux-note ${cr.ok ? "" : "err"}">${cr.ok ? "Verts" : "Rouges"} le ${esc(cr.t)}</div>${(cr.resultats || []).map((r) => `<details><summary class="small">${esc(r.cmd)} · code ${esc(r.code)}</summary><pre class="ux-diff">${esc(r.sortie)}</pre></details>`).join("")}`, {}) : ""}
        ${(d.tentatives || []).length ? UX.panel("Essais", d.tentatives.map((x) => `<details><summary>Essai ${esc(x.essai)} · ${esc(x.t)} · ${x.echec ? `<span style="color:var(--err)">raté : ${esc(x.echec)}</span>` : `<span style="color:var(--ok)">réussi</span>`}</summary>${x.extrait ? `<pre class="ux-diff">${esc(x.extrait)}</pre>` : ""}</details>`).join(""), {}) : ""}
        ${(d.captures || []).length ? UX.panel("Ce que l'usine a vu à l'écran", d.captures.map((n) => `<a href="/code-captures/${esc(p)}/${esc(id)}/${esc(n)}" target="_blank"><img src="/code-captures/${esc(p)}/${esc(id)}/${esc(n)}" alt="${esc(n)}" style="max-width:100%;border:1px solid var(--border);border-radius:10px;margin-top:8px"></a>`).join(""), {}) : ""}`;
    } else {
      body = st === "a_valider" ? `${resumeCard(d, p)}<div class="ux-actions"><button class="ghost" id="dev-ctl">Relancer les contrôles</button><button class="primary" id="dev-valider">Valider et livrer</button><span class="small off" id="dev-busy"></span></div><div class="small off">En cas de conflit ou de fichier à toi non enregistré, la validation te renvoie vers la fiche complète.</div>`
        : st === "fait" ? UX.panel("Livré", resultBox(d.validation_tableau, p) || UX.empty("Livré."), {})
          : st === "bloque" ? UX.panel("Bloqué", `<div class="ux-note err">${esc(t.raison_blocage || "Bloqué sans raison notée.")}</div>${t.dernier_retour ? `<pre class="ux-diff">${esc(t.dernier_retour)}</pre>` : ""}`, {})
            : UX.panel(ST[st] || st, UX.empty(d.en_cours ? "L'usine travaille dessus : la livraison viendra à la fin des tests." : "Pas encore livré."), {});
    }
    UX.fill(root, "work", `${head}${seg}${body}`);
    const busy = (txt) => { const b = root.querySelector("#dev-busy"); if (b) b.textContent = txt; root.querySelectorAll("button").forEach((x) => (x.disabled = !!txt)); };
    root.querySelector("#dev-ctl")?.addEventListener("click", async () => { busy("les tests tournent, cela peut prendre quelques minutes…"); try { const r = await actCode(p, id, "controles"); toast(r.ok ? "Contrôles verts" : "Contrôles rouges : voir l'onglet Tests"); } catch (e) { if (!isStale(e)) console.error(e); } busy(""); render(); });
    const v = root.querySelector("#dev-valider"); if (v) armed(v, async () => { busy("fusion en cours…"); try { const r = await actCode(p, id, "valider"); toast(r.message || "Livré"); } catch (e) { if (!isStale(e)) toast("Validation refusée : ouvre la fiche complète pour trancher"); } busy(""); render(); });
    root.querySelector("#dev-relance")?.addEventListener("click", async () => { try { await actCode(p, id, "relancer"); toast(`${id} remis dans la file`); } catch (e) { if (!isStale(e)) console.error(e); } render(); });
    root.querySelector("#dev-analyse")?.addEventListener("click", async () => { try { await actCode(p, id, "analyse", { note: root.querySelector("#dev-note")?.value || "" }); toast("Analyse demandée"); } catch (e) { if (!isStale(e)) console.error(e); } render(); });
  }
  setInterval(() => typeof liveTick === "function" && liveTick("studioDev", 8000), 5000);

  // ============================================================ RÈGNES
  // Un espace de projet : l'usine de code, les livraisons, les productions et le connecteur du jeu. Il ne contient rien de
  // propre au jeu : il retrouve les projets dont le nom contient « règnes » et affiche leurs données.
  async function regnes() {
    const root = UX.mount("regnes", () => `${UX.region("head")}<div class="ux-stack">${UX.region("kpis")}<div class="ux-cols"><div class="ux-stack">${UX.region("code")}${UX.region("made")}</div><div class="ux-stack">${UX.region("agents")}${UX.region("conn")}</div></div></div>`);
    const [a, codes, cmp] = await Promise.all([D.activity(), D.code(), D.components(), D.names()]);
    const isR = (s) => /regnes/i.test(String(s || "").normalize("NFD").replace(/[\u0300-\u036f]/g, ""));
    const mine = (codes || []).filter((c) => isR(c.project));
    const proj = a.projects.filter((p) => isR(p.id) || isR(p.name));
    UX.fill(root, "head", UX.head("Règnes", "Le jeu et ses chaînes de production : code, cartes, images, vidéos, livraisons. Tout vient des projets Règnes enregistrés dans l'usine.", `<a class="ux-link" href="#/projects">Projets →</a>`));
    if (!mine.length && !proj.length) {
      UX.fill(root, "kpis", UX.panel("Aucun projet Règnes", UX.empty("Aucun projet dont le nom contient « Règnes » n'est enregistré dans l'usine."), {}));
      return;
    }
    const all = mine.flatMap((c) => (c.tickets || []).map((t) => ({ ...t, project: c.project })));
    const n = (s) => all.filter((t) => t.statut === s).length;
    const liveC = (a.o.code || []).filter((c) => isR(c.project));
    const missions = a.tickets.filter((t) => proj.some((p) => p.id === t.project_id));
    UX.fill(root, "kpis", `<div class="ux-kpis">${[
      UX.stat("En cours", liveC.filter((c) => c.current).length, { tone: liveC.some((c) => c.current) ? "live" : "", sub: liveC.some((c) => c.paused) ? "pause demandée" : "" }),
      UX.stat("À valider", n("a_valider"), { tone: n("a_valider") ? "hot" : "good", href: n("a_valider") ? "#/valider/" + (mine[0] || {}).project : "" }),
      UX.stat("Bloqués", n("bloque"), { tone: n("bloque") ? "bad" : "good" }),
      UX.stat("À faire", n("a_faire")),
      UX.stat("Missions de production", missions.length),
    ].join("")}</div>`);
    UX.fill(root, "code", UX.panel("Usine de code", mine.map((c) => {
      const lc = liveC.find((x) => x.project === c.project);
      const tk = (s, k) => c.tickets.filter((t) => t.statut === s).slice(0, k).map((t) => UX.row({ tone: ST_TONE[s], title: t.titre, sub: t.id, href: `#/dev/${c.project}/${t.id}` })).join("");
      return `<div class="ux-spread" style="display:flex;justify-content:space-between;align-items:center;margin:4px 0 6px"><b>${esc(pretty(c.project))}</b>${lc ? pauseControl(lc) : ""}</div>
        <div class="small off" style="margin-bottom:6px">${lc && lc.current ? `En ce moment : ${esc(phaseFr(lc.current.phase || ""))} — ${esc(lc.current.titre || "")}` : c.state && c.state.phase ? esc(c.state.phase) : ""}</div>
        <div class="ux-list">${tk("a_valider", 5)}${tk("en_cours", 3)}${tk("bloque", 4)}${tk("a_faire", 4)}</div><div style="margin:6px 0 12px"><a class="ux-link" href="#/dev/${esc(c.project)}">Ouvrir dans le Studio Dev →</a></div>`;
    }).join("") || UX.empty("Pas d'usine de code pour ce projet."), {}));
    const pr = proj[0];
    const prod = pr ? await D.products(12, pr.id) : null;
    const media = [...((prod && prod.deliverables) || []), ...((prod && prod.media) || [])];
    UX.fill(root, "made", UX.panel("Productions", media.length ? `<div class="ux-gallery" style="grid-template-columns:repeat(auto-fill,minmax(140px,1fr))">${media.slice(0, 12).map(UX.media).join("")}</div>` : UX.empty("Aucune production rattachée au projet."), {}));
    const w = UX.workers(a).filter((x) => isR(x.mission) || isR(x.project) || missions.some((m) => m.id === x.ticket_id));
    UX.fill(root, "agents", UX.panel("Agents au travail", w.length ? `<div class="ux-grid">${w.map((x) => UX.agentCard(x)).join("")}</div>` : UX.empty("Aucun agent n'y travaille en ce moment."), {}));
    const conn = ((cmp && cmp.components) || []).filter((c) => isR(c.id) || isR(c.name));
    UX.fill(root, "conn", UX.panel("Connecteur du jeu", conn.length ? `<div class="ux-list">${conn.map((c) => UX.row({ tone: engineOk(c) ? "ok" : "err", title: c.name || c.id, sub: c.availability || "", meta: `${(c.capabilities || []).length} capacités`, href: "#/components?tab=connecteurs" })).join("")}</div>` : UX.empty("Aucun connecteur Règnes déclaré."), {}));
  }
  setInterval(() => typeof liveTick === "function" && liveTick("regnes", 10000), 5000);

  // ============================================================ RESSOURCES
  async function ressources() {
    const root = UX.mount("ressources", () => `${UX.region("head")}<div class="ux-stack">${UX.region("kpis")}<div class="ux-cols"><div class="ux-stack">${UX.region("gpu")}${UX.region("models")}</div><div class="ux-stack">${UX.region("engines")}${UX.region("comfy")}</div></div></div>`);
    const [a, eng, cf, chrome] = await Promise.all([D.activity(), D.engines(), D.comfyui(), D.chrome()]);
    const o = a.o, g = o.gpu || {}, c = g.card || {};
    const used = Number(c.used_mb || 0), total = Number(c.total_mb || 0), pct = total ? Math.round((100 * used) / total) : 0;
    const res = (chrome && chrome.resources) || o.resources || {};
    UX.fill(root, "head", UX.head("Ressources", "Ce que l'usine a sous la main : carte graphique, modèles chargés, moteurs. Les détails techniques sont à un clic.", `<a class="ux-link" href="#/chiffres">Chiffres et santé →</a>`));
    UX.fill(root, "kpis", `<div class="ux-kpis">${[
      UX.stat("Carte graphique", (GPU_STATE_FR[(o.gpu_state || {}).state] || [, "—"])[1], { sub: c.name || "" }),
      UX.stat("Mémoire carte", total ? `${pct} %` : "—", { sub: total ? `${go(used)} / ${go(total)}` : "mesure indisponible", tone: pct > 90 ? "bad" : pct > 75 ? "hot" : "" }),
      UX.stat("Calcul carte", `${Math.round(Number(c.util) || 0)} %`),
      UX.stat("ComfyUI", cf ? (cf.alive ? "en marche" : cf.installed ? "arrêté" : "absent") : "—", { tone: cf && cf.alive ? "good" : "" }),
    ].join("")}</div>`);
    UX.fill(root, "gpu", UX.panel("Carte graphique", `<div class="ux-bar" style="height:8px"><i style="width:${pct}%"></i></div><div class="small off" style="margin-top:6px">${total ? `${go(used)} utilisés sur ${go(total)}${res.gpu_vram_mb && res.gpu_vram_mb.reserved ? ` · dont ${go(res.gpu_vram_mb.reserved)} réservés par l'usine` : ""}` : "Mesure indisponible."}</div>
      <div style="margin-top:10px">${(g.models || []).length ? (g.models || []).map((m) => UX.row({ icon: "models", title: m.name || m, sub: m.size_mb ? go(m.size_mb) : "" })).join("") : UX.empty("Aucun modèle de l'usine n'est chargé sur la carte.")}</div>`, {}));
    UX.fill(root, "models", UX.panel("Modèles et rôles", `<div class="ux-list">${UX.row({ icon: "models", title: "Modèles par rôle", sub: "planificateur, rédacteur, codeur, juge…", href: "#/models" })}${UX.row({ icon: "flask", title: "Bancs d'essai", sub: "mesures des modèles sur les tâches de l'usine", href: "#/models" })}</div>`, {}));
    const en = (eng && eng.engines) || {};
    const ol = en.ollama, cu = en.comfyui;
    UX.fill(root, "engines", UX.panel("Moteurs locaux", eng ? `<div class="ux-list">${ol ? UX.row({ tone: ol.reachable ? "ok" : "err", title: "Ollama (modèles de texte)", sub: ol.reachable ? ((ol.models || []).length ? ol.models.map((m) => m.name).join(", ") : "aucun modèle chargé") : "injoignable", meta: ol.vram_mb ? go(ol.vram_mb) : "" }) : ""}${cu ? UX.row({ tone: cu.reachable ? "ok" : "err", title: "ComfyUI (images, vidéos, 3D)", sub: cu.reachable ? `${cu.running || 0} en cours · ${cu.pending || 0} en attente` : "injoignable" }) : ""}</div>${eng.ram && eng.ram.total_mb ? `<div class="small off" style="margin-top:8px">Mémoire vive : ${go(eng.ram.total_mb - (eng.ram.free_mb || 0))} utilisés sur ${go(eng.ram.total_mb)}</div>` : ""}` : UX.empty("État des moteurs indisponible."), {}));
    UX.fill(root, "comfy", UX.panel("ComfyUI", cf ? `<div class="ux-list">${UX.row({ tone: cf.alive ? "ok" : "err", title: cf.alive ? "ComfyUI répond" : cf.installed ? "ComfyUI est arrêté" : "ComfyUI n'est pas installé", sub: cf.url || cf.dir || "" })}${UX.row({ icon: "anim", title: "Workflows, modèles et redémarrage", sub: "gestion complète de ComfyUI", href: "#/comfyui" })}</div>` : UX.empty("ComfyUI : état indisponible."), {}));
  }

  // ============================================================ PARAMÈTRES
  async function parametres() {
    const root = UX.mount("parametres", () => `${UX.region("head")}<div class="ux-stack" style="max-width:820px">${UX.region("look")}${UX.region("modes")}${UX.region("usine")}</div>`);
    const [modes, chrome] = await Promise.all([softApi("/api/modes"), softApi("/api/chrome")]);
    const th = window.UsineShell.theme();
    UX.fill(root, "head", UX.head("Paramètres", "Apparence, mode de travail des projets, version de l'usine."));
    UX.fill(root, "look", UX.panel("Apparence", `<div class="ux-set"><div class="l"><b>Thème</b><span>Sombre par défaut ; « Système » suit celui de Windows.</span></div><div class="ux-seg" id="set-theme">${[["dark", "Sombre"], ["light", "Clair"], ["auto", "Système"]].map(([k, l]) => `<button type="button" data-theme="${k}" class="${th === k ? "on" : ""}">${l}</button>`).join("")}</div></div>
      <div class="ux-set"><div class="l"><b>Langue</b><span>Français ou anglais (le contenu produit garde sa langue).</span></div><button type="button" class="ghost" id="set-lang">Changer de langue</button></div>
      <div class="ux-set"><div class="l"><b>Barre latérale</b><span>Réduite aux icônes ou ouverte.</span></div><button type="button" class="ghost" id="set-side">Réduire / ouvrir</button></div>
      <div class="ux-set"><div class="l"><b>Statistiques d'usage</b><span>Écrans visités, clics et temps de chargement, gardés seulement dans ce navigateur.</span></div><a class="ghost button" href="#/usage">Voir mon usage</a></div>
      <div class="ux-set"><div class="l"><b>Raccourcis</b><span><kbd>Ctrl</kbd> + <kbd>K</kbd> recherche et navigation · <kbd>Ctrl</kbd> + <kbd>Entrée</kbd> lance la mission en cours d'écriture.</span></div></div>`, {}));
    const keys = Object.keys(modes || {});
    UX.fill(root, "modes", UX.panel("Mode de travail par projet", keys.length ? keys.map((k) => `<div class="ux-set"><div class="l"><b>${esc(k === "(sans projet)" ? "Demandes sans projet" : pretty(k))}</b><span>${modes[k] === "auto" ? "Automatique : l'usine retente seule ce qui échoue." : "Manuel : rien ne repart sans ton accord."}</span></div><div class="ux-seg" data-mode-of="${esc(k)}">${[["auto", "Auto"], ["manuel", "Manuel"]].map(([m, l]) => `<button type="button" data-mode="${m}" class="${modes[k] === m ? "on" : ""}">${l}</button>`).join("")}</div></div>`).join("") : UX.empty("Aucun projet."), {}));
    const v = chrome && chrome.version;
    UX.fill(root, "usine", UX.panel("Usine", `<div class="ux-set"><div class="l"><b>Version</b><span>${esc((v && v.loaded) || "—")}${v && v.pending && v.pending.length ? ` · ${v.pending.length} changement(s) en attente de redémarrage` : ""}</span></div><button type="button" class="ghost" id="set-restart">↻ Redémarrer l'usine</button></div>`, {}));
    if (!root._wired) {
      root._wired = true;
      root.addEventListener("click", async (e) => {
        const th = e.target.closest("[data-theme]"); if (th) { window.UsineShell.setTheme(th.dataset.theme); root.querySelectorAll("[data-theme]").forEach((b) => b.classList.toggle("on", b === th)); return; }
        const md = e.target.closest("[data-mode]");
        if (md) { try { await api("/api/modes", { project: md.parentElement.dataset.modeOf, mode: md.dataset.mode }); toast("Mode enregistré"); } catch (er) { if (!isStale(er)) console.error(er); } render(); return; }
        if (e.target.closest("#set-lang")) document.getElementById("lang-toggle")?.click();
        else if (e.target.closest("#set-side")) document.getElementById("side-toggle")?.click();
        else if (e.target.closest("#set-restart")) document.getElementById("restart-factory")?.click();
      });
    }
  }

  Object.assign(ST_.spaces, { studioCreation, studioDev, regnes, ressources, parametres });
})();
