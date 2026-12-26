// Usine dashboard. Vanilla JS, no build step. Five spaces, all refreshed live from /api/stream.
"use strict";

const L = {
  status: {
    new: "nouvelle", analyzing: "analyse", planned: "planifiée", closed: "close",
    draft: "brouillon", active: "en file", paused: "suspendu", waiting_decision: "attend une décision",
    done: "terminé", failed: "échec", cancelled: "annulé",
    pending: "en attente", ready: "prête", running: "en cours", succeeded: "réussie", blocked: "bloquée",
    interrupted: "interrompue", needs_decision: "question posée", open: "ouverte", answered: "répondue", withdrawn: "retirée",
  },
  wave: (n) => (n === 0 ? "INDÉPENDANTES" : `VAGUE ${n + 1}`),
};

const $ = (sel, el = document) => el.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const pill = (s) => `<span class="pill s-${esc(s)}">${esc(L.status[s] || s)}</span>`;
// Exécution terminée ≠ livrable ≠ réussite (outcome.py) : un ticket « terminé » n'est une réussite que si ses critères sont prouvés.
const OUTCOME_TONE = { succeeded: "ok", verified: "warn", produced: "warn", executed: "warn", failed: "err", in_progress: "run", cancelled: "off" };
const outcomePill = (o) => (o && o.outcome && o.outcome !== "in_progress" && o.outcome !== "cancelled"
  ? `<span class="pill s-outcome-${esc(o.outcome)} tone-${OUTCOME_TONE[o.outcome] || "wait"}" title="${esc(o.outcome_reason || "")}">${esc(o.outcome_label || o.outcome)}</span>` : "");
const cap = (c) => `<span class="cap">${esc(c)}</span>`;
const time = (iso) => (iso ? new Date(iso).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" }) : "");
const when = (iso) => (iso ? new Date(iso).toLocaleString("fr-FR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "");
const dur = (s) => (s == null ? "" : s < 60 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`);

// ------------------------------------------------------------------ navigation & requêtes
// Chaque rendu (clic de menu, onglet, rafraîchissement live) ouvre une génération. Une réponse
// d'une génération précédente est annulée et ne peut plus écrire dans la page : sans ce garde,
// la réponse tardive de la Galaxie écrasait l'écran Journal sur lequel on venait de cliquer.

let navGen = 0;
let navCtl = null;

function staleNavigation() {
  const e = new Error("navigation changée");
  e.name = "StaleNavigation";
  return e;
}
const isStale = (e) => !!(e && e.name === "StaleNavigation");
function beginNavigation() {
  navGen += 1;
  if (navCtl) { try { navCtl.abort(); } catch (_) { /* déjà terminé */ } }
  navCtl = new AbortController();
  return navGen;
}

async function api(path, body) {
  const gen = navGen, signal = navCtl ? navCtl.signal : undefined;
  let r;
  try {
    r = await fetch(path, { ...(body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}), ...(signal ? { signal } : {}) });
  } catch (e) { if (gen !== navGen) throw staleNavigation(); throw e; }
  let data;
  try { data = await r.json(); } catch (e) { if (gen !== navGen) throw staleNavigation(); throw e; }
  if (gen !== navGen) throw staleNavigation();
  if (!r.ok) { toast(data.error || r.statusText); throw new Error(data.error); }
  return data;
}

// Comme api(), mais tolère un 404 (backlog absent, dépôt non configuré) en renvoyant null.
async function softApi(path) {
  const gen = navGen, signal = navCtl ? navCtl.signal : undefined;
  let r;
  try { r = await fetch(path, signal ? { signal } : undefined); } catch (e) { if (gen !== navGen) throw staleNavigation(); throw e; }
  if (gen !== navGen) throw staleNavigation();
  if (!r.ok) return null;
  let data;
  try { data = await r.json(); } catch (e) { if (gen !== navGen) throw staleNavigation(); throw e; }
  if (gen !== navGen) throw staleNavigation();
  return data;
}

function toast(text) {
  const t = document.createElement("div");
  t.className = "toast"; t.textContent = window.UsineI18n?.translate(text) ?? text;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), 4000);
}

// ------------------------------------------------------------------ router

const state = { route: "", selectedTask: null, projects: [], tab: "", params: {} };
// Mémorise la dernière étape ouverte par lien profond (#/tickets/<id>?vue=plan&task=<id>) pour ne
// pas réimposer la sélection quand l'utilisateur clique un autre nœud ou ferme le panneau.
let lastTaskParamKey = "";
// Même principe pour le lien « Projet » de la carte héros : #/projects?projet=<id> ouvre ce projet
// une fois, sans empêcher de cliquer ensuite un autre projet dans la liste.
let lastProjectParamKey = "";
const spaces = { overview, ordre, tickets, ticketView, lineageView, codeTicketView, valider, benchView, components, models, comfyui, projects, code, git: gitView, talk, journal, agents, chiffres: chiffresView };
// Les espaces « studio » (shell.js, ux.js, studios.js) s'inscrivent eux-mêmes : la navigation reste découplée du runtime.
Object.assign(spaces, (window.UsineStudio && window.UsineStudio.spaces) || {});

function parseRoute() {
  let h = location.hash.replace(/^#/, "") || "/";
  const qi = h.indexOf("?");
  const params = {};
  if (qi >= 0) {
    new URLSearchParams(h.slice(qi + 1)).forEach((v, k) => { params[k] = v; });
    h = h.slice(0, qi) || "/";
  }
  state.params = params;
  const tab = params.tab || "";
  if (h.startsWith("/tickets/")) return ["ticketView", h.split("/")[2], "", tab];
  let sm;
  if ((sm = h.match(/^\/dev(?:\/([^/]+)(?:\/([^/]+))?)?$/))) return ["studioDev", sm[1] || "", sm[2] || "", tab];
  if ((sm = h.match(/^\/studio(?:\/([a-z0-9]+))?$/))) return ["studioCreation", sm[1] || "", "", tab];
  if (/^\/versions\/[\w-]+$/.test(h)) return ["lineageView", h.split("/")[2], "", tab];
  if (/^\/bench\/[\w.-]+$/.test(h)) return ["benchView", h.split("/")[2], "", tab];
  if (/^\/agents\/[a-z0-9_-]+$/.test(h)) return ["agents", h.split("/")[2], "", tab];
  // 18/12 (the owner: « quand je clique sur tickets à valider ça ne fait rien »): #/valider and #/valider/<projet> list them
  if (/^\/(valider|code)(\/[^/]+)?$/.test(h) && (h.startsWith("/valider") || h.split("/").length === 3)) return ["valider", h.split("/")[2] || "", "", tab];
  if (/^\/code\/[^/]+\/[^/]+$/.test(h)) { const [, , p, id] = h.split("/"); return ["codeTicketView", p, id, tab]; }
  return [{ "/": "accueil", "/accueil": "accueil", "/parcours": "parcours", "/cockpit": "overview", "/missions": "missions", "/fiches": "agents", "/regnes": "regnes", "/ressources": "ressources", "/parametres": "parametres", "/usage": "usage", "/tickets": "tickets", "/resultats": "resultats", "/ordre": "ordre", "/productions": "tickets", "/components": "components", "/models": "models", "/comfyui": "comfyui", "/projects": "projects", "/code": "code", "/fabrique": "code", "/git": "git", "/talk": "talk", "/journal": "journal", "/agents": "agentsLive", "/chiffres": "chiffres" }[h] || "accueil", "", "", tab];
}

// Barre d'onglets commune : liens (l'URL porte l'onglet) ou boutons (état local à la vue).
function tabBar(items, active) {
  return `<nav class="tabs" role="tablist">${items.map((t) => {
    const on = t.key === active;
    const n = t.n != null && t.n !== "" ? ` <span class="tab-n">${esc(t.n)}</span>` : "";
    const attrs = `class="tab${on ? " on" : ""}" role="tab" aria-selected="${on ? "true" : "false"}"`;
    return t.href
      ? `<a ${attrs} href="${esc(t.href)}">${esc(t.label)}${n}</a>`
      : `<button type="button" ${attrs} data-tab-key="${esc(t.key)}">${esc(t.label)}${n}</button>`;
  }).join("")}</nav>`;
}
const hashOf = (path, params = {}) => {
  const clean = Object.fromEntries(Object.entries(params).filter(([, v]) => v != null && v !== ""));
  const qs = new URLSearchParams(clean).toString();
  return `#${path}${qs ? `?${qs}` : ""}`;
};
// Les quatre espaces de la barre supérieure. Chaque sous-vue reste joignable par son ancienne URL.
const PRODUCTION_TABS = [["demandes", "Demandes", "#/tickets"], ["produits", "Derniers produits", "#/tickets?tab=produits"], ["code", "Tickets de code", "#/tickets?tab=code"], ["decoupages", "Découpages", "#/tickets?tab=decoupages"], ["archives", "Archives", "#/tickets?tab=archives"], ["ordre", "Ordre", "#/ordre"]];
const productionTabs = (active, counts = {}) => tabBar(PRODUCTION_TABS.map(([key, label, href]) => ({ key, label, href, n: counts[key] })), active);
const SYSTEM_TABS = [["models", "Modèles", "#/models"], ["comfyui", "ComfyUI", "#/comfyui"], ["components", "Compétences", "#/components"], ["agents", "Fiches des agents", "#/fiches"], ["chiffres", "Chiffres", "#/chiffres"]];
const systemTabs = (active) => tabBar(SYSTEM_TABS.map(([key, label, href]) => ({ key, label, href })), active);
const codeSpaceTabs = (active) => tabBar([{ key: "code", label: "Tickets de code", href: "#/code" }, { key: "git", label: "Git", href: "#/git" }], active);
const VIEW_TITLES = { resultats: "Derniers résultats", overview: "Cockpit", ordre: "Ordre de la file", tickets: "Productions", components: "Compétences", models: "Modèles", comfyui: "ComfyUI", projects: "Projets", code: "Fabrique", git: "Git", talk: "Communication", journal: "Journal", agents: "Agents", chiffres: "Chiffres", valider: "Tickets à valider", ticketView: "Ticket", lineageView: "Versions", codeTicketView: "Ticket de code", benchView: "Banc d’essai", accueil: "Accueil", parcours: "Parcours", missions: "Missions", agentsLive: "Agents", studioDev: "Studio Dev", studioCreation: "Studio Création", regnes: "Règnes", ressources: "Ressources", parametres: "Paramètres", usage: "Usage" };

let renderRunning = false;
let lastLiveAt = 0;
let lastRenderDoneAt = Date.now();
let liveTimer = null;
let livePending = false;
let lastViewKey = "";

async function render() {
  const gen = beginNavigation();
  const [space, arg, arg2, tab] = parseRoute();
  if (space !== "ticketView") lastTaskParamKey = "";
  if (space !== "projects") lastProjectParamKey = "";
  state.tab = tab || "";
  window.UsineShell?.setActive(space, state.params);
  if (!["ticketView", "lineageView"].includes(space)) document.getElementById("popin")?.remove();
  if (!["codeTicketView", "git"].includes(space)) delete $("#main").dataset.view;
  const key = `${space}|${arg || ""}|${arg2 || ""}|${tab || ""}`;
  const changed = key !== lastViewKey;
  lastViewKey = key;
  renderRunning = true;
  try {
    // Retour immédiat au clic : la page ne reste plus figée sur l'écran précédent pendant 1 à 20 s.
    // Les onglets de Missions restent affichés pendant le chargement (la page de données met parfois plusieurs secondes à arriver).
    const loadTabs = space === "tickets" ? productionTabs(TICKET_TABS.some(([k]) => k === tab) ? tab : "demandes") : space === "ordre" ? productionTabs("ordre") : "";
    if (changed) $("#main").innerHTML = `${loadTabs}<div class="view-loading" role="status" aria-live="polite"><span class="spin"></span> ${esc(VIEW_TITLES[space] || "Chargement")}…</div>`;
    await spaces[space](arg, arg2, tab);
    window.UsineI18n?.apply(document.getElementById("main"));
    refreshTopbar();
  } catch (e) {
    if (!isStale(e)) console.error(e);
  } finally {
    if (gen === navGen) {
      renderRunning = false;
      lastRenderDoneAt = Date.now();
      if (livePending) { livePending = false; scheduleLiveRefresh(); }
    }
  }
}

// Les événements du flux arrivent par rafales (jusqu'à 26 en une seconde en pleine production).
// On coalesce : au plus un rafraîchissement toutes les 2 s, jamais pendant qu'un rendu tourne,
// jamais dans un onglet caché. Une action utilisateur (render()) n'est pas concernée.
function scheduleLiveRefresh(immediate = false) {
  if (document.hidden) return;
  clearTimeout(liveTimer);
  const wait = immediate ? 0 : Math.max(250, lastLiveAt + 2000 - Date.now());
  liveTimer = setTimeout(() => {
    liveTimer = null;
    if (document.hidden) return;
    if (renderRunning) { livePending = true; return; }
    lastLiveAt = Date.now();
    render();
  }, wait);
}
// La fiche d'équipe détaillée contient des plis, une zone de collage et des actions : un
// rafraîchissement automatique effacerait la lecture ou la saisie. Elle a son bouton Actualiser.
function liveRefreshAllowed() {
  const [space, arg] = parseRoute();
  return !(space === "agents" && arg);
}
// Rattrapage pour les espaces que le flux ne couvre pas entièrement (fichiers écrits par l'usine de code).
function liveTick(space, ms) {
  if (document.hidden || renderRunning) return;
  if (parseRoute()[0] !== space) return;
  if (!liveRefreshAllowed()) return;
  // Un rendu utilisateur vient de rafraîchir les données : inutile de repayer la requête tout de suite.
  if (Date.now() - Math.max(lastLiveAt, lastRenderDoneAt) < ms) return;
  scheduleLiveRefresh(true);
}
window.addEventListener("visibilitychange", () => { if (!document.hidden && liveRefreshAllowed()) scheduleLiveRefresh(true); });

window.addEventListener("hashchange", () => { state.selectedTask = null; closeCmd(); closeActivity(); render(); });

// ------------------------------------------------------------------ live events

function connect() {
  const es = new EventSource("/api/stream");
  es.onopen = () => { $("#live").classList.remove("off"); $("#live-label").textContent = "en direct"; };
  es.onerror = () => { $("#live").classList.add("off"); $("#live-label").textContent = "reconnexion…"; };
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    const [space, arg] = parseRoute();
    if (space === "agents" && arg) return;
    if (space === "ticketView" && ev.ticket_id && ev.ticket_id !== arg) return;
    if (space === "codeTicketView" || space === "git" || space === "benchView" || space === "studioDev") return; // the code factory writes files, not events; a re-render would wipe what is typed
    if (space === "components") return; // la Galaxie (Cytoscape) se recharge par son bouton Actualiser ; un événement ne doit pas détruire la carte
    if (space === "tickets" && state.params.tab === "produits") return; // la galerie est lourde : elle a son bouton Actualiser, on ne la recharge pas sous les doigts
    scheduleLiveRefresh();
  };
}

// ------------------------------------------------------------------ barre supérieure, activité, recherche
function setDecisionBadge(n) {
  const b = document.getElementById("top-decisions");
  if (b) { b.hidden = !n; b.textContent = `${n} décision${n > 1 ? "s" : ""}`; }
}
function applyTopbarPause(g) {
  const active = !!(g && g.active);
  const st = document.getElementById("top-state"); if (st) st.classList.toggle("paused", active);
  const pl = document.getElementById("top-pause-label"); if (pl) pl.textContent = active ? " · en pause" : "";
  const pb = document.getElementById("pause-top"); if (pb) {
    pb.textContent = active ? "▶ Reprendre" : "⏸ Pause";
    // 23/12 (audit UX): say what the button covers; the step already running ends first
    pb.title = active ? "L'usine est en pause : aucune nouvelle étape ne démarre. Reprendre relance la file." : "Met toute l'usine en pause (demandes et tickets de code) : l'étape en cours se termine, rien de nouveau ne démarre. Les pauses par projet se règlent dans Fabrique.";
  }
}
// La puissance de la carte est un flux : on garde les dernières mesures pour dessiner les barres
// d'historique et on met à jour l'aiguille/les arcs sans redessiner la page.
const GPU_HISTORY = [];
function paintPower(c) {
  const g = c.gpu || {}, card = g.card || {}, r = c.resources?.gpu_vram_mb || {};
  const util = Math.max(0, Math.min(100, Math.round(Number(card.util) || 0)));
  const used = Number(card.used_mb || 0), total = Number(r.total || card.total_mb || 0);
  const model = (g.models || [])[0];
  const prog = (model && model.name) || (g.media ? "ComfyUI" : "Aucun modèle de l'usine chargé");
  const busyGpu = !!(model || g.media);
  const setT = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
  setT("power-util", String(util));
  setT("power-prog", prog);
  setT("power-ram", used ? `${go(used)} utilisés / ${go(total)}` : (total ? go(total) : "—"));
  const needle = document.getElementById("power-needle");
  if (needle) needle.style.transform = `rotate(${(-90 + util * 1.8).toFixed(1)}deg)`;
  const arc = document.getElementById("power-arc"); if (arc) arc.setAttribute("stroke-dasharray", `${util} 100`);
  setT("power-state-label", busyGpu ? "calcul en cours" : (c.pause_globale?.active ? "en pause" : "au repos"));
  const pulse = document.getElementById("power-pulse"); if (pulse) pulse.classList.toggle("on", busyGpu);
  document.documentElement.style.setProperty("--speed-color", util >= 70 ? "var(--err)" : util >= 30 ? "var(--accent)" : "var(--info)");
  const ring = document.getElementById("top-gpu-ring"); if (ring) ring.style.setProperty("--pct", String(util));
  const memPct = total ? Math.max(0, Math.min(100, Math.round((100 * used) / total))) : 0;
  const memFill = document.getElementById("power-mem-fill"); if (memFill) memFill.style.width = `${memPct}%`;
  setT("power-mem-pct", total ? `${memPct} %` : "");
  const bars = document.getElementById("power-bars");
  if (bars) {
    GPU_HISTORY.push(util);
    if (GPU_HISTORY.length > 28) GPU_HISTORY.shift();
    const n = GPU_HISTORY.length;
    bars.innerHTML = GPU_HISTORY.map((v, i) => {
      const ago = (n - 1 - i) * 4;
      return `<i style="height:${Math.max(6, v)}%" title="${ago ? `il y a ${ago} s` : "maintenant"} · ${v} %"${i === n - 1 ? ' class="now"' : ""}></i>`;
    }).join("");
    bars.setAttribute("aria-label", `Historique de charge : ${GPU_HISTORY.map((v) => `${v} %`).join(", ")}`);
    setT("power-history-note", n > 1 ? `${n} relevés · un toutes les 4 s · hauteur = charge 0–100 %` : "Premier relevé — la charge sera tracée à chaque rafraîchissement (4 s).");
  }
}
function applyRestartPending(r) {
  let bar = document.getElementById("restart-pending");
  if (!r) { if (bar) bar.remove(); return; }
  if (!bar) {
    bar = document.createElement("div"); bar.id = "restart-pending"; bar.className = "restart-pending";
    bar.innerHTML = '<span class="rp-text"></span> <button type="button" class="rp-go"></button>';
    bar.querySelector(".rp-go").addEventListener("click", () => restartFromBanner(bar));
    document.querySelector("header.topbar")?.after(bar);
  }
  bar.dataset.waiting = r.waiting_for || "";
  bar.querySelector(".rp-text").textContent = `Redémarrage en attente — ${(r.reasons || []).join(" ; ")}.` + (r.waiting_for ? ` Attend la fin de : ${r.waiting_for}.` : " Rien en cours : il peut avoir lieu maintenant.");
  // 23/12 (the owner): one click from the banner. Nothing running: same action and confirmation as « Redémarrer l'usine ».
  // Something running: the button says what would be cut.
  const go1 = bar.querySelector(".rp-go"); go1.textContent = r.waiting_for ? "Redémarrer quand même" : "Redémarrer maintenant";
  go1.title = r.waiting_for ? `Coupe ce qui est en cours : ${r.waiting_for}` : "Rien n'est en cours : l'usine redémarre tout de suite.";
}
async function restartFromBanner(bar) {
  const waiting = bar.dataset.waiting;
  if (!waiting) { await askFactoryRestart(); return; }
  if (!confirm(`Redémarrer quand même ?\n\nCeci sera coupé et repris plus tard :\n${waiting}`)) return;
  try { await api("/api/factory/restart", { confirm: true, force: true }); watchRestart(); }
  catch (e) { restartBanner(`<b>Redémarrage refusé.</b> <span>${esc(e.message || e)}</span>`); setTimeout(() => restartBanner(null), 15000); }
}
// Ce que l'usine a installé seule : la raison, « Annuler » (retour arrière) et « Vu ».
function applyAcquisitions(list) {
  let box = document.getElementById("acquisitions");
  if (!list || !list.length) { if (box) box.remove(); return; }
  if (!box) { box = document.createElement("div"); box.id = "acquisitions"; document.querySelector("header.topbar")?.after(box); }
  const key = list.map((n) => n.id).join(",");
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.replaceChildren(...list.map((n) => {
    const row = document.createElement("div");
    row.className = "restart-pending";
    const text = document.createElement("span");
    text.textContent = `Nouvel outil ajouté par l'usine : ${n.package}. ${n.why} Source : ${n.source || "locale"}. ${n.size_mb ? `Taille : ${n.size_mb} Mo. ` : ""}Test : ${n.test}. `;
    const button = (label, action, done) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = "btn"; b.textContent = label;
      b.onclick = async () => {
        b.disabled = true;
        try { await api(`/api/capability-notices/${n.id}/${action}`, {}); box.dataset.key = ""; if (done) toast(done); await refreshTopbar(); }
        catch (e) { b.disabled = false; toast(e.message); }
      };
      return b;
    };
    row.append(text, button("Annuler l'installation", "undo", `Retrait de ${n.package} pris en compte.`), " ", button("Vu", "ack"));
    return row;
  }));
}
function applyChrome(c) {
  try { paintVersion(c.version); } catch (e) { console.error("version", e); }
  applyRestartPending(c.restart_pending);
  applyAcquisitions(c.acquisitions);
  paintLastRestart(c.started_at);
  const r = c.resources?.gpu_vram_mb || {};
  const card = c.gpu?.card || {};
  const util = Math.round(Number(card.util) || 0);
  const tgt = document.getElementById("top-gpu-text");
  const usedMb = Number(card.used_mb) || 0, totalMb = Number(card.total_mb) || Number(r.total) || 0;
  if (tgt) tgt.textContent = totalMb ? `CG ${go(usedMb)} / ${go(totalMb)} · activité ${util} %` : "CG —";
  const tg = document.getElementById("top-gpu");
  if (tg) tg.title = totalMb ? `Carte graphique : ${go(usedMb)} utilisés sur ${go(totalMb)} (tous programmes, ComfyUI compris) · dont ${go(r.reserved || 0)} réservés par l'usine pour ses modèles · activité de calcul ${util} %` : "Carte graphique inconnue";
  setDecisionBadge(c.decisions || 0);
  applyTopbarPause(c.pause_globale);
  paintPower(c);
}
async function refreshTopbar() {
  try { applyChrome(await api("/api/chrome")); } catch (e) { if (!isStale(e)) console.error(e); }
}
setInterval(() => { if (!document.hidden) refreshTopbar(); }, 4000);

// Le chrono de l'étape en cours avance sans attendre le prochain événement serveur.
function tickLiveElapsed() {
  document.querySelectorAll("#hero-elapsed, [data-elapsed-start]").forEach((el) => {
    const at = el.dataset.elapsedStart || el.dataset.startedAt; if (!at) return;
    const s = Math.max(0, (Date.now() - new Date(at).getTime()) / 1000);
    el.textContent = `${el.dataset.elapsedPrefix || "depuis"} ${dur(s)}`;
  });
}
setInterval(tickLiveElapsed, 1000);

document.getElementById("pause-top")?.addEventListener("click", async (e) => {
  const b = e.currentTarget; if (b.disabled) return; b.disabled = true;
  try {
    const g = await api("/api/pause-globale");
    if (g.active) {
      await api("/api/reprise-globale", {});
      toast("L'usine reprend");
    } else {
      const probe = await api("/api/pause-globale", { until: "manuel" });
      if (probe.needs_confirmation && !confirm(globalPauseAsk(probe))) return;
      const r = await api("/api/pause-globale", { until: "manuel", confirm: true });
      toast(`Usine en pause${r.unloaded?.ollama?.length ? ` : ${r.unloaded.ollama.length} modèle(s) déchargé(s)` : ""}`);
    }
    await refreshTopbar(); render();
  } catch (err) { console.error(err); } finally { b.disabled = false; }
});

function closeActivity() {
  const d = document.getElementById("activity-drawer"); if (!d) return;
  d.classList.remove("open"); d.setAttribute("aria-hidden", "true");
  const sc = document.getElementById("activity-scrim"); if (sc) sc.hidden = true;
}
async function openActivity() {
  const d = document.getElementById("activity-drawer"), sc = document.getElementById("activity-scrim"), body = document.getElementById("activity-body");
  if (!d || !body) return;
  closeCmd(); sc.hidden = false; d.classList.add("open"); d.setAttribute("aria-hidden", "false");
  body.innerHTML = `<div class="empty"><span class="spin"></span> Lecture de l'activité…</div>`;
  try {
    const [jr, dec] = await Promise.all([api("/api/journal?limit=24"), api("/api/decisions")]);
    const decisions = dec.length ? `<h3 class="drawer-sub">À décider · ${dec.length}</h3><div class="feed">${dec.map(decisionCard).join("")}</div>` : "";
    body.innerHTML = `${decisions}<h3 class="drawer-sub">Activité récente</h3><div class="jr-list">${journalList((jr.entries || []).slice(0, 24))}</div>`;
  } catch (e) { if (!isStale(e)) body.innerHTML = `<div class="card empty">Activité indisponible : ${esc(e.message || e)}</div>`; }
}
document.getElementById("activity-open")?.addEventListener("click", openActivity);
document.getElementById("activity-close")?.addEventListener("click", closeActivity);
document.getElementById("activity-scrim")?.addEventListener("click", closeActivity);

let cmdItems = [], cmdIndex = 0, cmdData = null;
const CMD_PAGES = [
  ...(window.UsineShell ? window.UsineShell.ALL.map((n) => ({ label: n.label, sub: "Espace", href: n.href })) : []),
  { label: "Studio Création · Galerie", sub: "Espace", href: "#/studio/galerie" },
  { label: "Cockpit détaillé", sub: "Page", href: "#/cockpit" },
  { label: "Productions · Demandes", sub: "Page", href: "#/tickets" },
  { label: "Productions · Tickets de code", sub: "Page", href: "#/tickets?tab=code" },
  { label: "Productions · Projets", sub: "Page", href: "#/projects" },
  { label: "Fabrique · Tickets de code", sub: "Page", href: "#/fabrique" },
  { label: "Fabrique · Git", sub: "Page", href: "#/git" },
  { label: "Système · Modèles", sub: "Page", href: "#/models" },
  { label: "Système · ComfyUI", sub: "Page", href: "#/comfyui" },
  { label: "Système · Compétences (Galaxie)", sub: "Page", href: "#/components" },
  { label: "Fiches des agents", sub: "Page", href: "#/fiches" },
  { label: "Système · Chiffres", sub: "Page", href: "#/chiffres" },
  { label: "Journal", sub: "Page", href: "#/journal" },
  { label: "Activité récente", sub: "Ouvrir le tiroir", run: () => openActivity() },
  { label: "Nouvelle demande", sub: "Créer", run: () => openNewRequest() },
];
function closeCmd() { const c = document.getElementById("cmd"); if (c) c.hidden = true; }
function runCmdItem(i) {
  const it = cmdItems[i]; if (!it) return;
  closeCmd();
  if (it.run) it.run(); else location.hash = it.href;
}
function renderCmd() {
  const q = (document.getElementById("cmd-input")?.value || "").toLowerCase().trim();
  const all = [...CMD_PAGES];
  if (cmdData) {
    for (const p of cmdData.projects) all.push({ label: p.name || p.id, sub: "Projet", href: "#/projects", extra: p.description || "", hay: `${p.id} ${p.name} ${p.description || ""}` });
    for (const t of cmdData.tickets) all.push({ label: t.title || t.id, sub: `Production · ${L.status[t.status] || t.status || ""}`, href: `#/tickets/${t.id}`, hay: `${t.id} ${t.title} ${t.project_id || ""}` });
  }
  cmdItems = all.filter((it) => !q || `${it.label} ${it.sub || ""} ${it.extra || ""} ${it.hay || ""}`.toLowerCase().includes(q)).slice(0, 14);
  if (cmdIndex >= cmdItems.length) cmdIndex = 0;
  const host = document.getElementById("cmd-results"); if (!host) return;
  host.innerHTML = cmdItems.map((it, i) => `<button type="button" class="cmd-row${i === cmdIndex ? " on" : ""}" data-cmd-i="${i}" role="option"><span><b>${esc(it.label)}</b><small>${esc(it.sub || "")}</small></span><span class="small off">↵</span></button>`).join("") || `<div class="empty">Aucun résultat.</div>`;
  host.querySelectorAll("[data-cmd-i]").forEach((b) => b.addEventListener("click", () => runCmdItem(Number(b.dataset.cmdI))));
}
async function openCmd() {
  const c = document.getElementById("cmd"); if (!c) return;
  closeActivity(); c.hidden = false;
  const inp = document.getElementById("cmd-input"); if (inp) { inp.value = ""; inp.focus(); }
  cmdIndex = 0; renderCmd();
  if (!cmdData) {
    try {
      const [ts, ps] = await Promise.all([api("/api/tickets?resume=1"), api("/api/projects?resume=1")]);
      cmdData = { tickets: ts || [], projects: ps || [] };
      renderCmd();
    } catch (e) { if (!isStale(e)) console.error(e); }
  }
}
document.getElementById("search-open")?.addEventListener("click", openCmd);
document.getElementById("cmd-close")?.addEventListener("click", closeCmd);
document.getElementById("cmd")?.addEventListener("click", (e) => { if (e.target === e.currentTarget) closeCmd(); });
document.getElementById("cmd-input")?.addEventListener("input", () => { cmdIndex = 0; renderCmd(); });
document.getElementById("cmd-input")?.addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") { e.preventDefault(); cmdIndex = Math.min(cmdItems.length - 1, cmdIndex + 1); renderCmd(); document.querySelector(".cmd-row.on")?.scrollIntoView({ block: "nearest" }); }
  else if (e.key === "ArrowUp") { e.preventDefault(); cmdIndex = Math.max(0, cmdIndex - 1); renderCmd(); document.querySelector(".cmd-row.on")?.scrollIntoView({ block: "nearest" }); }
  else if (e.key === "Enter") { e.preventDefault(); runCmdItem(cmdIndex); }
});
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openCmd(); }
  else if (e.key === "Escape") { closeCmd(); closeActivity(); }
});

// ------------------------------------------------------------------ shared pieces

// 15/12 (the owner: « un bouton en haut à gauche dans le menu qui ouvre une popin avec tous les champs, comme un ticket Jira »)
function syncRequestProjectFields() {
  const form = $("#form-request"); if (!form) return;
  const creates = form.elements.project_id.value === "__new__";
  const box = $("#new-project-fields"); if (box) box.hidden = !creates;
  if (form.elements.new_project_name) form.elements.new_project_name.required = creates;
}

async function openNewRequest(projectId) {
  const dlg = $("#nr-dialog"), form = $("#form-request");
  const sel = form.elements.project_id, keep = projectId !== undefined ? projectId : sel.value;
  const projects = await api("/api/projects?resume=1");
  sel.innerHTML = `<option value="">Sans projet</option><option value="__new__">＋ Créer un nouveau projet…</option>` + projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("");
  sel.value = [...sel.options].some((o) => o.value === keep) ? keep : "";
  syncRequestProjectFields();
  if (!dlg.open) dlg.showModal();
  window.UsineI18n?.apply(dlg);
  (sel.value === "__new__" ? form.elements.new_project_name : form.elements.title).focus();
}

// 23/12 (lot 1 « photos entrantes ») : vignette + pourquoi la photo compte + mode (one shot / approfondi) + repères,
// par fichier. Aucune analyse automatique de l'image : c'est l'humain qui dit ce qui compte.
const INCOMING_FOCUS = [
  ["all_characters", "Tous les personnages"], ["some_characters", "Personnages en particulier"],
  ["background", "Décor / arrière-plan à reprendre"], ["animal", "Animal"], ["objects", "Objet(s)"], ["other", "Autre"],
];
const INCOMING_FOCUS_LABEL = Object.fromEntries(INCOMING_FOCUS);
let incomingObjectUrls = [];
function incomingFileRow(f, i) {
  const isImg = (f.type || "").startsWith("image/");
  let preview = `<span class="incoming-ico">▤</span>`;
  if (isImg) { const u = URL.createObjectURL(f); incomingObjectUrls.push(u); preview = `<img class="incoming-thumb" src="${u}" alt="">`; }
  const mode = isImg ? `<div class="incoming-row"><span class="small muted">Usage de la photo</span>
      <label class="inline"><input type="radio" name="incoming-mode-${i}" value="one_shot" checked> Rapide (one shot)</label>
      <label class="inline"><input type="radio" name="incoming-mode-${i}" value="deep"> Analyse approfondie</label></div>` : "";
  const focus = isImg ? `<div class="incoming-row"><span class="small muted">Ce qui compte dans cette photo</span>
      ${INCOMING_FOCUS.map(([k, l]) => `<label class="inline"><input type="checkbox" name="incoming-focus-${i}" value="${k}"> ${esc(l)}</label>`).join("")}
      <input class="small" data-focus-note="${i}:some_characters" placeholder="Lesquels ? (ex. : celui de gauche…)" hidden>
      <input class="small" data-focus-note="${i}:other" placeholder="Précisez…" hidden></div>` : "";
  return `<div class="incoming-file" data-incoming="${i}"><div class="incoming-head">${preview}<b>${esc(f.name)}</b></div>
    <textarea class="small" data-incoming-comment rows="2" placeholder="Pourquoi cette photo est importante ?"></textarea>${mode}${focus}</div>`;
}
function incomingFileRows(form) {
  const host = $("#incoming-files", form); if (!host) return;
  incomingObjectUrls.forEach((u) => URL.revokeObjectURL(u)); incomingObjectUrls = [];
  const files = [...(form.elements.files?.files || [])];
  host.innerHTML = files.map(incomingFileRow).join("");
  host.querySelectorAll("input[type=checkbox][name^='incoming-focus-']").forEach((cb) => {
    cb.addEventListener("change", () => {
      const i = cb.name.split("-").pop();
      for (const key of ["some_characters", "other"]) {
        const on = host.querySelector(`input[name="incoming-focus-${i}"][value="${key}"]`)?.checked;
        const field = host.querySelector(`[data-focus-note="${i}:${key}"]`);
        if (field) field.hidden = !on;
      }
    });
  });
  window.UsineI18n?.apply(host);
}
$("#form-request").addEventListener("change", (e) => {
  if (e.target && e.target.name === "files") incomingFileRows(e.currentTarget);
});
$("#new-request").addEventListener("click", () => openNewRequest());
$("#request-project")?.addEventListener("change", () => syncRequestProjectFields());
document.querySelectorAll("#nr-dialog [data-close]").forEach((b) => b.addEventListener("click", () => $("#nr-dialog").close()));
$("#form-request").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.currentTarget, fd = new FormData(form), send = form.querySelector("button[type=submit]");
  await pressed(send, "Envoi…", async () => {
    const files = [];
    for (let i = 0; i < form.elements.files.files.length; i++) {
      const f = form.elements.files.files[i];
      const b64 = await new Promise((ok) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(",")[1]); r.readAsDataURL(f); });
      const isImg = (f.type || "").startsWith("image/");
      const row = form.querySelector(`[data-incoming="${i}"]`);
      const comment = row ? String(row.querySelector("[data-incoming-comment]")?.value || "").trim() : "";
      const checkedMode = form.querySelector(`input[name="incoming-mode-${i}"]:checked`);
      const mode = isImg && checkedMode ? checkedMode.value : "one_shot";
      const focus = isImg ? [...form.querySelectorAll(`input[name="incoming-focus-${i}"]:checked`)].map((x) => x.value) : [];
      const focusNotes = {};
      if (isImg) form.querySelectorAll(`[data-focus-note^="${i}:"]`).forEach((el) => { const v = String(el.value || "").trim(); if (v) focusNotes[el.dataset.focusNote.split(":")[1]] = v; });
      files.push({ name: f.name, data: b64, comment, mode, focus, focus_notes: focusNotes });
    }
    const creates = fd.get("project_id") === "__new__";
    const newProject = creates ? { name: String(fd.get("new_project_name") || "").trim(), description: String(fd.get("new_project_description") || "").trim() } : null;
    if (creates && !newProject.name) throw new Error("Donne un nom au nouveau projet");
    const res = await api("/api/requests", {
      title: fd.get("title"), text: fd.get("text"), line: fd.get("line"), kind: fd.get("kind"),
      project_id: creates ? "" : fd.get("project_id"), priority: Number(fd.get("priority")), files,
      ...(newProject ? { new_project: newProject } : {}),
    });
    form.reset(); syncRequestProjectFields(); incomingFileRows(form); $("#nr-dialog").close();
    toast(res.new_project ? `Demande créée · projet « ${res.new_project.name} »` : "Demande créée");
    location.hash = `#/tickets/${res.ticket.id}`;
    return true;
  }, "Créée");
  send.disabled = false; send.textContent = "Créer la demande";
});

// 15/12 (the owner: « manque un bouton annuler / supprimer, peut être un choix quand on annule ») : resolves to
// "cancel", "delete" or "" (nothing). For an already cancelled request a plain confirmation is enough.
function askCancel(title) {
  const dlg = $("#del-dialog");
  $("#del-what").textContent = title;
  return new Promise((ok) => {
    const done = (v) => { dlg.close(); dlg.onclose = null; ok(v); };
    dlg.querySelectorAll("[data-del]").forEach((b) => (b.onclick = () => done(b.dataset.del)));
    dlg.onclose = () => ok("");
    dlg.showModal();
  });
}
const confirmDelete = (title) => confirm(`Supprimer définitivement « ${title} » ?\n\nLa demande, ses étapes et son historique sont effacés. Impossible à retrouver.`);

function decisionCard(d) {
  const opts = d.options.map((o, i) =>
    `<button class="${i === d.recommended ? "rec" : ""}" data-decide="${esc(d.id)}" data-choice="${i}" title="${esc(o.consequence)}">${esc(o.label)}${i === d.recommended ? " ★" : ""}</button>`).join("");
  return `<div class="msg decision"><div class="meta">Décision · <a href="#/tickets/${esc(d.ticket_id)}">${esc(d.ticket_title || d.ticket_id)}</a></div>
    <div>${esc(d.question)}</div><div class="opts">${opts}</div></div>`;
}

document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-decide]");
  if (b) { const ok = await pressed(b, "Envoi…", async () => { await api(`/api/decisions/${b.dataset.decide}`, { choice: Number(b.dataset.choice), by: "the owner" }); toast("Décision envoyée"); return true; }, "Envoyée"); if (ok) setTimeout(render, 900); }
});

function thumbs(arts) {
  if (!arts.length) return `<div class="empty">Rien de produit pour l'instant.</div>`;
  return `<div class="thumbs">${arts.map((a) => `<a class="thumb" data-artifact="${esc(a.id)}" href="/artifacts/${esc(a.id)}" target="_blank" title="${esc(a.name)} v${a.version}">
    ${a.kind === "image" ? `<img src="/artifacts/${esc(a.id)}" alt="">` : `<div class="ico">${{ audio: "♪", video: "▶", json: "{ }", code_patch: "±", text: "¶", report: "¶" }[a.kind] || "▤"}</div>`}
    <div class="t">${esc(a.name)} · v${a.version}</div></a>`).join("")}</div>`;
}

// 23/12 (lot 1) : fichiers entrants d'une demande (jamais des livrables) : miniature cliquable pour une image,
// lien pour les autres, commentaire de l'humain, mode d'analyse et repères cochés.
function incomingFilesHtml(req) {
  const files = (req && req.incoming_files) || [];
  if (!files.length) return "";
  return `<div class="incoming-list">${files.map((f) => {
    const isImg = f.kind === "image" || String(f.mime || "").startsWith("image/");
    const thumb = isImg ? `<a href="${esc(f.url)}" target="_blank" rel="noopener"><img class="incoming-thumb" src="${esc(f.url)}" alt="${esc(f.name)}"></a>` : `<a class="incoming-file-link" href="${esc(f.url)}" target="_blank" rel="noopener">${esc(f.name)}</a>`;
    const focus = (f.focus || []).map((k) => esc(INCOMING_FOCUS_LABEL[k] || k)).join(", ");
    const notes = Object.entries(f.focus_notes || {}).map(([k, v]) => `${esc(INCOMING_FOCUS_LABEL[k] || k)} : ${esc(v)}`).join(" · ");
    const mode = f.mode === "deep" ? "Analyse approfondie" : "Rapide (one shot)";
    return `<div class="incoming-item">${thumb}<div class="incoming-body"><b>${esc(f.name)}</b>${f.comment ? `<div class="small incoming-comment">${esc(f.comment)}</div>` : ""}<div class="small muted">${esc(mode)}${focus ? " · " + focus : ""}${notes ? " · " + notes : ""}</div></div></div>`;
  }).join("")}</div>`;
}

// ------------------------------------------------------------------ 1. overview

const PHASE_FR = { "développeur": "le modèle écrit le code", "contrôles": "lance les tests du ticket", "lint": "relecture automatique du code", "non-régression": "vérifie que rien d'autre n'est cassé", "non-régression (référence)": "mesure l'état de départ des tests", "relecture": "un relecteur IA relit le changement", "capture": "prend une capture de l'écran", "design": "vérifie le rendu à l'écran", "juge du test": "vérifie que le test lui-même est juste", "simplification de la spec": "simplifie la consigne", "redécoupage": "redécoupe le ticket en plus petits", "amélioration des règles": "tire des règles de l'échec pour le prochain essai", "revue de plan": "relit le plan de l'architecte après deux échecs", "attente": "attend du travail prêt", "en pause (banc)": "en pause (banc des modèles)" };
const phaseFr = (p) => PHASE_FR[p] || (p.startsWith("rédacteur") ? "écrit de nouveaux tickets " + p.slice(9) : p.startsWith("planificateur") ? "prépare un plan " + p.slice(13) : p);
const hm = (t) => (t ? String(t).slice(11, 16) : "");
const dayHm = (t) => { if (!t) return ""; const d = String(t).slice(0, 10), today = new Date().toLocaleDateString("sv-SE"); return d === today ? hm(t) : `${d.slice(8, 10)}/${d.slice(5, 7)} ${hm(t)}`; };
const mins = (s) => (s == null ? "" : s < 3600 ? `${Math.max(1, Math.round(s / 60))} min` : `${Math.floor(s / 3600)} h ${String(Math.round((s % 3600) / 60)).padStart(2, "0")}`);

function phaseSteps(phase) {
  const L = PIPE.filter(([k]) => k !== "validation");
  const i = L.findIndex(([, , , ph]) => ph && phase.startsWith(ph) && !(ph === "non-régression" && phase.includes("référence")));
  return `<div class="psteps">${L.map(([, label], j) => `<span class="pstep ${i < 0 ? "" : j < i ? "done" : j === i ? "now" : ""}">${esc(label)}</span>`).join("")}</div>`;
}

// 15/12 (the owner: « finit son essai... son essai de quoi ? »)
const pauseWhy = (c) => (c.pause?.manual ? `En pause depuis ${c.pause.since} (à ta demande), ${c.pause.until_txt ? `reprise automatique à ${c.pause.until_txt}` : "reprise à ton clic"}` : c.pause?.bench ? `Pause depuis ${c.pause.since} : mesure des modèles en cours` : c.pause ? `Pause depuis ${c.pause.since} : ${c.pause.reason || "demandée à la main"}` : "En pause");

const state_modes = () => state.modes || {};
function nowCard(c) {
  const link = (id) => `#/code/${esc(c.project)}/${esc(id)}`;
  const pill = c.error ? `<span class="pill s-failed">illisible</span>` : c.paused ? `<span class="pill s-waiting_decision">en pause</span>` : c.alive ? `<span class="pill s-active">en marche</span>` : `<span class="pill s-failed">arrêtée ?</span>`;
  const cur = c.current;
  // 16/12 (the owner: « l'impression que l'usine travaille sur 2 sujets »): say who is on the card; while it writes new
  // tickets the last ticket's number and title are not shown any more
  const writing = cur && /^(rédacteur|planificateur)/.test(cur.phase || "");
  // 17/12 : « sans la carte » s'affichait toujours, la variable locale cachait l'état global ; on compare au ticket qui tient la carte
  const onCardNow = state.card === "code" && (!state.card_job || state.card_job.ticket === cur?.id);
  const onCard = onCardNow ? "sur la carte graphique" : "sans la carte en ce moment";
  const hero = cur ? `<a class="hero" href="${writing ? "#/tickets" : link(cur.id)}">
      <div class="spread"><div class="hero-id"><span class="spin"></span> ${writing ? "Préparation" : esc(cur.id)}</div><span class="small ${onCardNow ? "" : "off"}">${onCard}</span></div>
      <div class="hero-title">${writing ? "Écriture de nouveaux tickets" : esc(cur.titre || "(sans titre)")}</div>
      <div class="hero-meta">En ce moment : <b>${esc(phaseFr(cur.phase))}</b>${cur.essai ? ` · essai ${esc(cur.essai)}` : ""}${cur.phase_depuis_s != null ? ` · depuis ${mins(cur.phase_depuis_s)}` : ""}${cur.debut ? ` · commencé à ${hm(cur.debut)}` : ""}</div>
      ${phaseSteps(cur.phase)}
      ${cur.fichiers?.length && !writing ? `<div class="small off">Fichiers : ${cur.fichiers.map(esc).join(", ")}</div>` : ""}</a>`
    : `<div class="hero idle"><div class="hero-title">${c.error ? esc(c.error) : c.paused ? `${pauseWhy(c)}. Aucun ticket en cours, rien à finir : elle reprendra toute seule.` : `Pas de ticket en cours${c.phase ? ` (${esc(phaseFr(c.phase))})` : ""}.`}${!c.error && !c.paused && /^(rédacteur|planificateur)/.test(c.phase || "") && state.card === "code" ? `<div class="small" style="margin-top:6px">Utilise la carte graphique en ce moment.</div>` : ""}</div></div>`;
  const [n1, ...rest] = c.next || [];
  const next = n1 ? `<div class="next"><span class="muted small">Ensuite</span> <a href="${link(n1.id)}"><b>${esc(n1.id)}</b> ${esc(n1.titre)}</a>${rest.length ? `<div class="small off">puis ${rest.map((t) => `<a href="${link(t.id)}">${esc(t.id)}</a> ${esc(t.titre.slice(0, 50))}`).join(" · ")}</div>` : ""}<div class="small off">${c.ready_count} ticket(s) prêt(s) dans la file</div></div>`
    : `<div class="next small muted">Ensuite : rien de prêt, l'usine écrira de nouveaux tickets au prochain tour.</div>`;
  const paused = c.paused && cur ? `<div class="small" style="margin:-4px 0 10px">${esc(pauseWhy(c))}. Elle finit d'abord le ticket ${esc(cur.id)} (${esc(phaseFr(cur.phase))}), puis attend.</div>` : "";
  return `<div class="card now-card${c.backlog ? " has-gauge" : ""}">${gauge(c.backlog)}<div class="spread"><h2>${FLOW.app_code} · ${esc(c.project)}</h2><span class="row head-ctl">${modeSelect(c.project, state_modes())}${pauseControl(c)}${pill}</span></div>${hero}${paused}${next}</div>`;
}

// 18/12 (the owner: « mettre en pause facilement un pipeline complet pour qu'il ne prenne pas la main en journée »)
const PAUSE_UNTIL = [["manuel", "jusqu'à mon clic"], ["+60", "1 h"], ["+180", "3 h"], ["12:30", "12 h 30"], ["19:00", "19 h"], ["22:00", "22 h"], ["07:00", "demain 7 h"]];
const pauseSelect = (key) => `<select data-pause-until="${esc(key)}" title="Reprise automatique">${PAUSE_UNTIL.map(([v, t]) => `<option value="${v}">${v === "manuel" ? t : "reprise dans " + t}</option>`).join("").replace(/reprise dans (12 h 30|19 h|22 h|demain 7 h)/g, "reprise à $1")}</select>`;
function pauseControl(c) {
  if (c.paused && !c.pause?.manual) return "";  // the model bench holds the factory: it resumes by itself
  if (c.paused) return `<button class="pause-btn on" data-pause="resume" data-project="${esc(c.project)}" title="Reprendre le pipeline maintenant">▶ Reprendre</button>`;
  return `<span class="pause-ctl">${pauseSelect(c.project)}<button class="pause-btn" data-pause="pause" data-project="${esc(c.project)}" title="Finit l'essai en cours, ne prend rien de nouveau, libère la carte graphique">⏸ Mettre en pause</button></span>`;
}
function pauseBar(code) {
  const live = code.filter((c) => !c.error);
  if (!live.length) return "";
  const manual = live.filter((c) => c.paused && c.pause?.manual);
  const running = live.filter((c) => !c.paused);
  const info = manual.length ? `<b>${manual.length === live.length ? "Tout le pipeline est en pause" : "En pause : " + manual.map((c) => esc(c.project)).join(", ")}</b> — ${esc(pauseWhy(manual[0]))}` : `<span class="small off">Le pipeline travaille : carte graphique et processeur sont pris par ${running.map((c) => esc(c.project)).join(" et ") || "l'usine"}.</span>`;
  return `<div class="card pause-bar${manual.length ? " paused" : ""}"><div class="spread"><span>${info}</span><span class="row">${running.length ? `<span class="pause-ctl">${pauseSelect("tous")}<button class="pause-btn" data-pause="pause" data-project="tous">⏸ Tout mettre en pause</button></span>` : ""}${manual.length ? `<button class="pause-btn on" data-pause="resume" data-project="tous">▶ Tout reprendre</button>` : ""}</span></div></div>`;
}
// 19/12 (the owner: « un gros bouton pause sur l'usine : je la coupe complètement et je suis sûr qu'elle ne charge rien en CG »)
function globalPauseCard(g) {
  if (g?.active) {
    const i = g.info || {};
    const loaded = (g.loaded || []).length ? `<div class="gp-warn">⚠ Un modèle est encore sur la carte (${(g.loaded || []).map(esc).join(", ")}) : il est déchargé dans quelques secondes.</div>` : "";
    return `<div class="card gpause on"><div class="gp-title">⏸ PAUSE ACTIVE</div>
      <div class="gp-sub">Toute l'usine est coupée depuis ${esc(i.since || "?")} (${esc(i.by || "the owner")}) : aucun projet ne travaille et rien ne charge la carte graphique. ${i.until_txt ? `Reprise automatique à ${esc(i.until_txt)}.` : "Elle reprend à ton clic."}</div>
      ${g.busy ? `<div class="gp-warn">Un travail se termine encore : il est interrompu au prochain appel à la carte.</div>` : ""}${loaded}
      <div class="row"><button class="gp-btn resume" data-gpause="resume">▶ Reprendre l'usine</button></div></div>`;
  }
  return `<div class="card gpause"><div class="spread"><div><div class="gp-title">Pause globale</div>
    <div class="gp-sub">Coupe tous les projets d'un coup et décharge la carte graphique (Ollama et ComfyUI). Rien ne la rechargera tant que la pause dure.</div></div>
    <span class="pause-ctl">${pauseSelect("globale")}<button class="gp-btn" data-gpause="pause">⏸ PAUSE GLOBALE</button></span></div></div>`;
}
function globalPauseAsk(p) {
  const w = p.will_cut || {}, L = [];
  if (w.card) L.push(`le travail sur la carte : « ${w.card.title || w.card.ticket || w.card.label || "?"} »${w.card.model ? ` (${w.card.model})` : ""}, interrompu (l'essai n'est pas compté)`);
  if (w.comfyui) L.push(`ComfyUI : ${w.comfyui.running} calcul(s) en cours et ${w.comfyui.waiting} en file annulés`);
  if ((w.steps || []).length) L.push(`étapes de demandes en cours, remises en file : ${w.steps.map((x) => `« ${x} »`).join(", ")}`);
  if ((w.ollama_models || []).length) L.push(`modèles Ollama déchargés : ${w.ollama_models.join(", ")}`);
  return `Mettre TOUTE l'usine en pause ?\n\nCe qui sera coupé maintenant :\n• ${L.join("\n• ")}\n\nRien ne rechargera la carte tant que la pause dure.\nNon couvert : ${(p.not_covered || [])[0] || ""}.`;
}
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-gpause]");
  if (!b) return;
  b.disabled = true;
  try {
    if (b.dataset.gpause === "resume") {
      await api("/api/reprise-globale", {});
      toast("L'usine reprend");
    } else {
      const until = b.parentElement.querySelector("[data-pause-until]")?.value || "manuel";
      const probe = await api("/api/pause-globale", { until });
      if (probe.needs_confirmation && !confirm(globalPauseAsk(probe))) return;
      const r = await api("/api/pause-globale", { until, confirm: true });
      const n = (r.unloaded?.ollama || []).length;
      toast(`Usine en pause : ${n ? `${n} modèle(s) déchargé(s)` : "aucun modèle sur la carte"}${r.cut?.card ? ", travail interrompu" : ""}`);
    }
    render();
  } catch (err) { console.error(err); } finally { b.disabled = false; }
});
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-pause]");
  if (!b) return;
  const { pause, project } = b.dataset;
  const all = project === "tous";
  const until = b.parentElement.querySelector("[data-pause-until]")?.value || "manuel";
  const url = all ? (pause === "pause" ? "/api/pause" : "/api/reprise") : `/api/code/${project}/${pause === "pause" ? "pause" : "reprise"}`;
  if (await pressed(b, "…", async () => { await api(url, pause === "pause" ? { until } : {}); return true; })) {
    toast(pause === "pause" ? `${all ? "Pipeline" : project} : pause demandée, l'essai en cours se termine` : `${all ? "Pipeline" : project} : reprise`);
    render();
  }
});

function statsCard(c) {
  const s = c.stats || {};
  const k = (label, val, sub = "", href = "") => `<${href ? `a href="${href}"` : "div"} class="kpi">${`<span class="muted small">${label}</span><b>${val}</b>${sub ? `<span class="small off">${sub}</span>` : ""}`}</${href ? "a" : "div"}>`;
  const pct = s.reussite_7j == null ? "—" : `${s.reussite_7j} %`;
  const models = (s.modeles_7j || []).map((m) => `<div class="spread small"><span>${esc(m.modele)}</span><span class="muted">${m.essais} essai(s)${m.reussis == null ? "" : ` · ${m.reussis} valide(s)${m.essais ? ` (${Math.round(100 * m.reussis / m.essais)} %)` : ""}`}</span></div>`).join("") || `<div class="small off">aucun essai sur 7 jours</div>`;
  return `<div class="card"><div class="spread"><h2>Statistiques · ${esc(c.project)}</h2><span class="small off">7 derniers jours</span></div>
    <div class="kpis tight">
      ${k("Livrés aujourd'hui", s.livres_aujourdhui ?? 0, `${s.livres_7j ?? 0} sur 7 jours`)}
      ${k("Livrés sans blocage", pct, `${s.livres_7j ?? 0} livrés / ${(s.livres_7j ?? 0) + (s.bloques_7j ?? 0)} traités (pas la qualité)`)}
      ${k("Temps moyen", s.duree_moyenne_min == null ? "—" : `${s.duree_moyenne_min} min`, s.essais_moyens == null ? "" : `${s.essais_moyens} essai(s) en moyenne`)}
      ${k("À valider", s.a_valider ?? 0, s.a_valider ? "par toi, en un clic" : "rien en attente", `#/valider/${encodeURIComponent(c.project)}`)}
      ${k("Bloqués", s.bloques ?? 0, s.bloques ? "à regarder" : "aucun", "#/tickets")}
      ${k("Aujourd'hui", `${s.essais_aujourdhui ?? 0} essais`, s.jetons_aujourdhui ? `${Math.round(s.jetons_aujourdhui / 1000)} k jetons` : "")}
    </div>
    <div class="grid g2 tight"><div><h3>Modèles utilisés</h3>${models}</div>
      <div><h3>File</h3><div class="spread small"><span>À faire</span><b>${s.a_faire ?? 0}</b></div><div class="spread small"><span>Faits (total)</span><b>${s.faits ?? 0}</b></div><div class="spread small"><span>Validés par toi (7 j)</span><b>${s.valides_7j ?? 0}</b></div>${s.seul_10_derniers != null ? `<div class="spread small"><span>Finis sans aide (10 derniers)</span><b>${s.seul_10_derniers} %</b></div>` : ""}</div></div></div>`;
}

// 14/12: what an image / video / workflow made in ComfyUI is doing right now (shot N of M, step, end, files)
function mediaProgress(m) {
  if (!m) return "";
  const pct = m.total ? Math.round((100 * (m.fait || 0)) / m.total) : 0;
  const unit = { video: "plan", image: "image", workflow: "étape" }[m.sorte] || "étape";
  const head = m.total > 1 ? `${unit} ${Math.min((m.fait || 0) + (m.termine ? 0 : 1), m.total)} sur ${m.total} · ` : "";
  const end = m.fin_estimee && !m.termine ? ` · fin estimée vers ${new Date(m.fin_estimee * 1000).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })}` : "";
  const files = (m.fichiers || []).length ? `<div class="small off">Déjà faits : ${m.fichiers.slice(-8).map(esc).join(", ")}${m.fichiers.length > 8 ? ` (et ${m.fichiers.length - 8} autres)` : ""}</div>` : "";
  return `<div style="margin-top:6px"><div class="spread small"><span><b>${head}${esc(m.etape || "")}</b>${end}</span><span class="muted">${m.fait || 0}/${m.total || 1} fait(s)</span></div>
    <div class="bar"><i style="width:${pct}%;background:var(--accent)"></i></div>${files}</div>`;
}

// 15/12 (the owner: « quand je fais une demande spéciale, il n'y a rien », puis « moche »): the requests sent to the factory
// (image, video, figurine, workflow, cards, data...), drawn like the code factories: one hero for what runs, short rows for the rest
const LINE_FR = { video: ["🎬", "Vidéo"], "animate-image": ["🎞️", "Image animée"], "model-3d": ["🗿", "Figurine 3D"], "image-edit": ["🖌️", "Retouche"], image: ["🖼️", "Image"], workflow: ["⚙️", "Workflow ComfyUI"], cards: ["🃏", "Cartes"], "data-app": ["📊", "Données"], code: ["💻", "Code"] };
const RECIPE_LINE = { "short-video": "video", image: "image", "python-data-app": "data-app", "card-game-expansion": "cards" };
const lineOf = (r) => LINE_FR[r.line || RECIPE_LINE[r.recipe]] || ["✨", "Demande"];
const STEP_CLS = { succeeded: "done", cancelled: "off", running: "now", failed: "fail", blocked: "fail" };
const localHm = (iso) => { if (!iso) return ""; const d = new Date(iso), today = new Date().toDateString() === d.toDateString(); return today ? time(iso) : when(iso); };
const ENDED = ["done", "failed", "cancelled"];
// 16/12 (the owner : « il faut qu'on améliore les termes ») : les quatre files de l'usine (usine/flows.py)
const FLOW = { app_live: "Applications · direct", app_code: "Applications · évolution", project: "Projets", factory: "Usine" };
const REQ_KIND = { bug: "Bug", modification: "Modification", nouveaute: "Nouveauté" };
const kindChip = (k) => (REQ_KIND[k] ? `<span class="kind kind-${esc(k)}">${esc(REQ_KIND[k])}</span>` : "");
const flowChip = (f) => (FLOW[f] ? `<span class="flow flow-${esc(f)}">${esc(FLOW[f])}</span>` : "");
// la jauge d'un backlog : des traits empilés, sans chiffre ; un clic ouvre le backlog
// 17/12 : un trait par demande vivante (à faire, en cours, bloquée) ; les bloquées sont en bas et en rouge
const gauge = (b) => (b ? `<a class="gauge" href="#/code" title="${b.open} demande(s) en vie${b.blocked ? `, dont ${b.blocked} bloquée(s)` : ""}" aria-label="Demandes de l'application">${[5, 4, 3, 2, 1].map((i) => `<i class="${i <= (b.blocked || 0) ? "blocked" : b.level >= i ? "on" : ""}"></i>`).join("")}</a>` : "");
function preemptLine(p) {
  if (!p || Date.now() / 1000 - p.at > 600) return "";
  const did = p.action === "wait" ? `attente ${p.wait_s} s` : "coupé";
  return `<div class="card-job"><div><b>Demande directe</b> « ${esc(p.for)} » : <b>${did}</b> (${esc(p.what)})<div class="small off">${p.action === "cut" ? "le travail coupé repart en file, sans essai compté" : "puis elle prend la place"}</div></div></div>`;
}
function factoryCard(items) {
  if (!items?.length) return "";
  return `<div class="card"><h2>Usine · amélioration continue</h2><div class="list">${items.map((i) => `<div><b>${esc(i.id)}</b> ${esc(i.title)} <span class="small off">${esc(i.where)}</span></div>`).join("")}</div></div>`;
}
// 15/12 (the owner: « comment je peux avoir 2 trucs en même temps ? ... savoir laquelle est traitée par la CG ») : several
// requests can be open, but ONE task at a time holds the graphics card. That one gets the coloured hero; the others say
// why they wait (the card is taken, in the queue, blocked since...).
const SP_STATE = {
  gpu: ["sp-gpu", "sur la carte graphique"],
  running: ["sp-run", "en cours, sans la carte graphique"],
  waiting_gpu: ["sp-wait", "attend la carte graphique"],
  queued: ["sp-queue", "en file"],
  blocked: ["sp-block", "bloquée"],
};
// 15/12 (the owner: « une grosse horloge pour montrer que c'est en attente, ou alors un lapin blanc qui regarde sa montre »)
const RABBIT = `<svg class="rabbit" viewBox="0 0 64 64" aria-label="en attente" role="img">
  <g class="ears"><ellipse cx="24" cy="12" rx="4" ry="11" fill="#f4f1ea" stroke="#8a8478"/><ellipse cx="24" cy="12" rx="1.6" ry="7.5" fill="#e9b7b0"/>
  <ellipse cx="34" cy="11" rx="4" ry="11" transform="rotate(14 34 11)" fill="#f4f1ea" stroke="#8a8478"/><ellipse cx="34" cy="11" rx="1.6" ry="7.5" transform="rotate(14 34 11)" fill="#e9b7b0"/></g>
  <ellipse cx="29" cy="46" rx="14" ry="15" fill="#f4f1ea" stroke="#8a8478"/>
  <path d="M17 40 q12 6 24 0 l-2 14 q-10 4 -20 0z" fill="#b5473a" opacity=".85"/>
  <circle cx="29" cy="28" r="10" fill="#f4f1ea" stroke="#8a8478"/>
  <circle cx="26" cy="27" r="1.3" fill="#333"/><circle cx="33" cy="27" r="1.3" fill="#333"/><ellipse cx="29.5" cy="31" rx="1.5" ry="1" fill="#e9b7b0"/>
  <path d="M38 44 q6 -1 9 1" stroke="#8a8478" stroke-width="3" fill="none" stroke-linecap="round"/>
  <g class="watch"><path d="M50 37 v-3" stroke="#9a7a22" stroke-width="1.5"/><circle cx="50" cy="46" r="9" fill="#e8c05a" stroke="#9a7a22" stroke-width="1.5"/><circle cx="50" cy="46" r="7" fill="#fffdf5"/>
  <line class="hand" x1="50" y1="46" x2="50" y2="40.5" stroke="#333" stroke-width="1.3" stroke-linecap="round"/>
  <line x1="50" y1="46" x2="53.5" y2="46" stroke="#333" stroke-width="1.3" stroke-linecap="round"/></g>
</svg>`;
// 15/12 (the owner: « les textes d'étapes anglais doivent être en français »): the step titles the recipes and the engine write
const TITRES = {
  "Verdict du juge": "Verdict du juge", "Understand the request and plan the work": "Comprendre la demande et préparer le plan", "Understand what to add and plan it": "Comprendre ce qu'il faut ajouter et préparer le plan",
  "Plan the work again (the first plan failed)": "Refaire le plan (le premier a échoué)",
  "Split the request into child tickets": "Découper la demande en plusieurs tickets",
  "Read the existing cards": "Lire les cartes existantes", "Read the game rules": "Lire les règles du jeu",
  "Bring the game code into the work": "Récupérer le code du jeu", "Design the new series": "Concevoir la nouvelle série",
  "Implement the new cards in the game": "Écrire les nouvelles cartes dans le jeu", "Run the game tests": "Lancer les tests du jeu",
  "Simulate games with the new cards": "Simuler des parties avec les nouvelles cartes", "Simulate again": "Simuler de nouveau",
  "Check the balance": "Vérifier l'équilibre", "Package the series": "Rassembler la série", "Integrate the series into the game": "Intégrer la série au jeu",
  "Make the image(s) with the Studio": "Créer les images avec le Studio", "Make the image(s) in ComfyUI": "Créer les images dans ComfyUI",
  "Package the image(s)": "Rassembler les images", "Storyboard, shots and assembly of the video": "Découpage, plans et montage de la vidéo",
  "Package the video": "Rassembler la vidéo", "Understand the data file": "Lire le fichier de données",
  "Write the program and its tests": "Écrire le programme et ses tests", "Run the tests": "Lancer les tests",
  "Run the program on the real file": "Lancer le programme sur le vrai fichier", "Package the result": "Rassembler le résultat",
};
const titreFr = (t) => TITRES[t] || String(t || "")
  .replace(/^Repair after failed test \(round (\d+)\)$/, "Réparer après un test raté (tour $1)")
  .replace(/^Run the tests \(round (\d+)\)$/, "Lancer les tests (tour $1)");

// 15/12 (the owner: « on a l'impression que tout est vert alors qu'on en est pas là »): say when an old plan was dropped
function planNote(r) {
  const dead = r.steps.filter((x) => x.status === "replaced");
  if (!dead.length) return "";
  const bad = dead.find((x) => x.reason.includes("(failed:"));
  return `<span class="sp-note">⚠ ${bad ? `« ${esc(titreFr(bad.title))} » a échoué. ` : ""}${dead.length} étape${dead.length > 1 ? "s restent" : " reste"} à faire : l'usine doit d'abord refaire un plan.</span>`;
}
// 15/12 (the owner: « moche » : a raw Python error in yellow and the steps in a heap): one sentence, a progress bar, the
// step list and the technical text folded under « Voir le détail » (kept open across the live refreshes)
const OPEN_DETAILS = new Set();
document.addEventListener("toggle", (e) => {
  const k = e.target.dataset?.key;
  if (k) e.target.open ? OPEN_DETAILS.add(k) : OPEN_DETAILS.delete(k);
}, true);
const STEP_MARK = { succeeded: "✓", running: "▸", failed: "✕", blocked: "✕", replaced: "↻" };
function specialProgress(r) {
  const kept = r.steps.filter((x) => x.status !== "cancelled");
  const done = kept.filter((x) => x.status === "succeeded").length;
  const bar = kept.length ? `<div class="sp-bar">${kept.map((x) => `<i class="${STEP_CLS[x.status] || ""}" title="${esc(titreFr(x.title))}"></i>`).join("")}</div>` : "";
  return { kept, bar, count: kept.length ? `${done} étape${done > 1 ? "s" : ""} faite${done > 1 ? "s" : ""} sur ${kept.length}` : "" };
}
function specialDetail(r, kept, error) {
  const steps = kept.length ? `<ol class="sp-steps">${kept.map((x) => `<li class="${STEP_CLS[x.status] || ""}"><span>${STEP_MARK[x.status] || "·"}</span>${esc(titreFr(x.title))}${x.status === "replaced" ? ` <em>à refaire</em>` : ""}</li>`).join("")}</ol>` : "";
  const note = planNote(r);
  if (!steps && !note && !error) return "";
  const key = r.ticket_id || r.request;
  return `<details class="sp-more" data-key="${esc(key)}" ${OPEN_DETAILS.has(key) ? "open" : ""}><summary>Voir le détail</summary>${note}${steps}
    ${error ? `<div class="sp-tech">${esc(fr(error))}</div>` : ""}</details>`;
}
function specialLink(r) {
  return r.ticket_id ? `#/tickets/${esc(r.ticket_id)}` : "#/tickets";
}
function specialItem(r, g) {
  const [ico, line] = lineOf(r);
  const cur = r.steps.find((x) => x.status === "running");
  const failed = r.steps.find((x) => x.status === "failed");
  const doing = r.status === "new" ? "reçue, l'usine la lit" : cur ? titreFr(cur.title) : r.current ? titreFr(r.current) : !r.planned ? "choisit la ligne de production" : "prochaine étape";
  const { kept, bar, count } = specialProgress(r);
  const next = kept.find((x) => x.status !== "succeeded" && x !== cur);
  const [cls, label] = SP_STATE[r.state] || SP_STATE.queued;
  return `<div class="hero ${cls}"><a class="sp-link" href="${specialLink(r)}">
      <div class="spread"><div class="hero-id">${r.state === "gpu" ? `<span class="spin"></span>` : ""} ${ico} ${esc(line)}${r.workflow ? ` · ${esc(r.workflow)}` : ""}</div><span class="sp-badge">${label}</span></div>
      <div class="hero-title">${flowChip(r.flow)}${kindChip(r.kind)} ${esc(r.title || r.request.slice(0, 90))}</div>
      <div class="sp-now">${esc(doing)}</div>${bar}
      <div class="sp-meta"><span>${count}${next ? ` · ensuite : ${esc(titreFr(next.title))}` : ""}</span><span>envoyée ${dayHm(r.created_at)}</span></div>
      ${r.state_reason ? `<div class="sp-why">${esc(r.state_reason)}</div>` : ""}${mediaProgress(r.media)}</a>
      ${specialDetail(r, kept, r.detail || failed?.reason)}</div>`;
}
function specialWait(r) {
  const [ico, line] = lineOf(r);
  const [cls, label] = SP_STATE[r.state] || SP_STATE.queued;
  const { kept, bar, count } = specialProgress(r);
  const why = r.state_reason ? esc(fr(r.state_reason)) : r.state === "blocked" ? "bloquée" : "démarre quand son tour vient";
  const waits = r.state === "waiting_gpu" || r.state === "queued";
  return `<div class="sp-wait-card ${cls}">
      ${waits ? RABBIT : `<span class="sp-stop">⏸</span>`}
      <div class="sp-body"><a class="sp-link" href="${specialLink(r)}">
        <div class="sp-head"><b>${ico} ${flowChip(r.flow)}${kindChip(r.kind)} ${esc(r.title || r.request.slice(0, 90))}</b><span class="sp-badge">${label}</span></div>
        <div class="sp-why">${why.charAt(0).toUpperCase() + why.slice(1)}</div>${bar}
        <div class="sp-meta"><span>${esc(line)}${count ? ` · ${count}` : ""}</span><span>dernier mouvement ${dayHm(r.since)}</span></div></a>
        ${specialDetail(r, kept, r.detail)}</div></div>`;
}
// 16/12 (the owner) : un sujet en panne s'analyse, se relance ou retourne au backlog ; « Corriger IA » confie la réparation à Claude
const btnSubject = (id, action, label, off = false, cls = "ghost") => `<button class="${cls} small" data-subject="${esc(id)}" data-action="${action}" ${off ? "disabled" : ""}>${label}</button>`;
function troubleCard(r) {
  const s = r.atelier || {}, waiting = s.analyse === "demandee", fixing = s.correction === "demandee";
  const { bar, count } = specialProgress(r);
  const [ico, line] = lineOf(r);
  const state = fixing ? "Correction demandée à Claude : la demande repartira après le redémarrage de l'usine."
    : waiting ? "Analyse IA en cours : on attend le verdict."
    : s.verdict ? `Verdict : ${s.verdict}` : "";
  return `<div class="trouble"><a class="sp-link" href="${specialLink(r)}">
      <div class="spread"><b>${ico} ${flowChip(r.flow)}${kindChip(r.kind)} ${esc(r.title || r.request.slice(0, 90))}</b><span class="sp-badge">en panne</span></div>
      ${bar}<div class="small off">${esc(line)}${count ? ` · ${count}` : ""}${r.cause ? ` · ${esc(r.cause)}` : ""}</div></a>
      ${state ? `<div class="small trouble-state">${waiting || fixing ? `<span class="spin"></span> ` : ""}${esc(state)}</div>` : ""}
      <div class="row trouble-actions">${btnSubject(r.ticket_id, "analyse", "Analyse IA", waiting || fixing)}${btnSubject(r.ticket_id, "resume", "Reprendre maintenant", waiting)}${btnSubject(r.ticket_id, "backlog", "Remettre au backlog", waiting)}${btnSubject(r.ticket_id, "accepter", "Accepter avec réserve", waiting)}${btnSubject(r.ticket_id, "corriger", "Corriger IA", waiting || fixing, "primary")}</div></div>`;
}
const modeSelect = (key, modes, label = "Relance") => `<label class="mode small off" title="Auto : quand le code de l'usine a changé, ce qui était en panne est retenté une fois. Manuel : seulement à ton clic.">${label}
  <select data-mode="${esc(key)}"><option value="auto"${(modes || {})[key] !== "manuel" ? " selected" : ""}>auto</option><option value="manuel"${(modes || {})[key] === "manuel" ? " selected" : ""}>manuel</option></select></label>`;
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-subject]");
  if (!b) return;
  const { subject, action } = b.dataset;
  const said = { analyse: "Analyse demandée", resume: "Demande relancée", backlog: "Remise au backlog", corriger: "Correction demandée à Claude" }[action];
  let said2 = said;
  if (await pressed(b, "…", async () => { const r = await api(`/api/subjects/${subject}`, { action }); if (r && r.note) said2 = r.note; return true; })) { toast(said2); render(); }
});
document.addEventListener("change", async (e) => {
  const s = e.target.closest("[data-mode]");
  if (!s) return;
  await api("/api/modes", { project: s.dataset.mode, mode: s.value });
  toast(`${s.dataset.mode} : relance ${s.value === "auto" ? "automatique" : "manuelle"}`);
});

function specialCard(o) {
  const all = o.special || [];
  const aside = all.filter((r) => r.atelier?.backlog && !["done", "cancelled"].includes(r.status));
  const live = all.filter((r) => !ENDED.includes(r.status) && !r.atelier?.backlog);
  const trouble = all.filter((r) => r.status === "failed" && !r.atelier?.backlog);
  const ended = all.filter((r) => r.status === "done").slice(0, 4);
  const big = live.filter((r) => r.state === "gpu" || r.state === "running" || r.status === "new");
  const small = live.filter((r) => !big.includes(r));
  const n = (st) => live.filter((r) => r.state === st).length;
  const parts = [n("gpu") && `<span class="pill sp-gpu">${n("gpu")} sur la carte</span>`, n("running") && `<span class="pill sp-run">${n("running")} en cours</span>`,
    n("waiting_gpu") + n("queued") && `<span class="pill sp-wait">${n("waiting_gpu") + n("queued")} en attente</span>`, n("blocked") && `<span class="pill sp-block">${n("blocked")} bloquée${n("blocked") > 1 ? "s" : ""}</span>`].filter(Boolean);
  const head = parts.length ? `<span class="row">${parts.join("")}</span>` : `<span class="pill s-pending">au repos</span>`;
  const body = big.map((r) => specialItem(r, o.gpu)).join("") || (small.length ? "" : `<div class="hero idle"><div class="hero-title">Rien en cours.</div></div>`);
  const waiting = small.length ? `<div class="sp-sub">En attente</div>${small.map(specialWait).join("")}` : "";
  const rows = ended.map((r) => { const [ico, line] = lineOf(r); return `<a class="sp-row" href="#/tickets/${esc(r.ticket_id)}">
      <span class="sp-ico">${ico}</span><span class="sp-t"><b>${esc(r.title || r.request)}</b><span class="small off">${esc(line)}${r.cause ? ` · <span class="sp-cause" title="${esc(r.cause_detail)}">${esc(r.cause)}</span>` : ""}</span></span>
      <span class="sp-st ${r.outcome === "succeeded" ? "ok" : r.status === "done" && r.outcome !== "failed" ? "warn" : "err"}" title="${esc(r.outcome_reason || "")}">${r.status === "done" ? esc(r.outcome_label || "terminée") : "échec"}<span class="small off">${localHm(r.updated_at)}</span></span></a>`; }).join("");
  return `<div class="card now-card"><div class="spread"><h2>Demandes · direct et projets</h2>${head}</div>
    <div class="small off" style="margin:-2px 0 6px">L'usine de code et les demandes avancent en même temps ; la carte graphique ne génère que pour une seule à la fois.</div>${body}
    ${waiting ? `<div class="sp-waits">${waiting}</div>` : ""}
    ${trouble.length ? `<div class="sp-sub">En panne</div>${trouble.map(troubleCard).join("")}` : ""}
    ${aside.length ? `<details class="fold" data-key="aside" ${OPEN_DETAILS.has("aside") ? "open" : ""}><summary class="small">Au backlog (${aside.length})</summary>${aside.map((r) => `<div class="spread trouble"><a href="${specialLink(r)}">${esc(r.title || r.request.slice(0, 90))}</a>${btnSubject(r.ticket_id, "resume", "Reprendre maintenant")}</div>`).join("")}</details>` : ""}
    ${rows ? `<div class="next"><span class="muted small">Dernières livrées</span><div class="sp-rows">${rows}</div></div>` : ""}
    <div class="row modes">${Object.keys(o.modes || {}).filter((k) => !(o.code || []).some((c) => c.project === k)).map((k) => modeSelect(k, o.modes, `Relance ${k === "demandes" ? "demandes sans projet" : k}`)).join("")}</div></div>`;
}

// 15/12 (the owner: « ça manque de jauges pour montrer à quel point la CG est occupée par un modèle, par un jeu etc. »)
const KIND = { model: ["var(--accent)", "modèle de code"], comfy: ["var(--info)", "ComfyUI"], app: ["var(--warn)", "application ou jeu"], system: ["var(--text-off)", "Windows"], other: ["var(--border)", "autres"] };
// 16/12 (the owner: « je ne vois pas ce qui est sur la carte et en cours », « je ne peux pas décider de stopper »)
function cardJob(g) {
  const x = state.card_job;
  const stop = `<button data-card="stop">Arrêter</button>`;
  const lines = [];
  if (x) {
    const who = x.owner === "code" ? `Usine de code${x.project ? ` · ${x.project}` : ""}` : "Demande";
    const what = [x.ticket, x.title, x.step].filter(Boolean).join(" · ");
    const bits = [x.role ? phaseFr(String(x.role)) : "", x.model || x.label.replace(/^usine (web )?/, ""), `depuis ${mins(Math.max(0, Date.now() / 1000 - x.since))}`].filter(Boolean);
    lines.push(`<div><span class="sp-dot"></span><b>${esc(who)}</b> ${esc(what)}<div class="small off">${bits.map(esc).join(" · ")}</div></div>${x.stopping ? `<span class="small">arrêt en cours…</span>` : stop}`);
  } else if (g?.media) lines.push(`<div><span class="sp-dot"></span><b>ComfyUI${g.media.externe ? " · programme extérieur" : ""}</b> ${esc(g.media.raison || "fabrique un média")}</div>${stop}`);
  else lines.push(`<div class="muted">Aucun travail de l'usine sur la carte en ce moment.</div>`);
  if (state.preempt) lines.push(preemptLine(state.preempt));
  if (state.code_stopped) lines.push(`<div>L'usine de code est arrêtée à ta demande.</div><button data-card="resume">Reprendre</button>`);
  return lines.map((l) => (l.startsWith('<div class="card-job">') ? l : `<div class="card-job">${l}</div>`)).join("");
}
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-card]");
  if (!b) return;
  if (b.dataset.card === "stop" && !confirm("Arrêter ce qui est sur la carte ? Rien n'est perdu : le travail reste en file, tu le reprends quand tu veux.")) return;
  b.disabled = true;
  await api(`/api/card/${b.dataset.card}`, { confirm: true });
  setTimeout(render, 700);
});
function gpuCard(g, res) {
  const c = g?.card;
  if (!c) return `<div class="card"><h2>Carte graphique</h2><div class="small muted">${res.gpu_vram_mb.total ? `${go(res.gpu_vram_mb.total)} déclarés, utilisation réelle illisible (nvidia-smi absent).` : "Pas de carte détectée."}</div></div>`;
  const models = (g.models || []).map((m) => m.name).join(", ");
  let progs = (g.programs || []).map((p) => ({ ...p, label: p.kind === "model" && models ? `Ollama · ${models}` : p.name }));
  const big = progs.filter((p) => p.vram_mb >= 300 || p.util >= 3);
  const small = progs.filter((p) => !big.includes(p));
  if (small.length) big.push({ label: `Autres (${small.length} programmes)`, kind: "other", vram_mb: small.reduce((a, p) => a + p.vram_mb, 0), util: Math.min(100, small.reduce((a, p) => a + p.util, 0)) });
  const pct = (mb) => Math.max(0, Math.min(100, (100 * mb) / c.total_mb));
  const free = Math.max(0, c.total_mb - c.used_mb);
  const seg = big.filter((p) => p.vram_mb > 0).map((p) => `<i style="width:${pct(p.vram_mb)}%;background:${KIND[p.kind][0]}" title="${esc(p.label)} : ${go(p.vram_mb)}"></i>`).join("");
  const rows = big.map((p) => `<div class="gp-row"><span class="gp-dot" style="background:${KIND[p.kind][0]}"></span><span class="gp-n" title="${esc(KIND[p.kind][1])}">${esc(p.label)}</span>
      <span class="gp-v">${p.vram_mb ? go(p.vram_mb) : "—"}</span><span class="gp-u"><span class="bar"><i style="width:${Math.round(p.util)}%;background:${KIND[p.kind][0]}"></i></span></span><span class="gp-p">${Math.round(p.util)} %</span></div>`).join("");
  const holder = (state.special || []).find((r) => r.state === "gpu");
  const why = state.bench && !g.media ? `<span class="sp-dot"></span><b>Mesure des modèles en cours</b> (depuis ${esc(state.bench.since)}) : elle utilise la carte pour comparer les modèles.` : holder && !g.media ? `<span class="sp-dot"></span><b>Travaille pour</b> : ${esc(holder.title || holder.request.slice(0, 80))}` : g.media ? (g.media.externe ? `<b>ComfyUI travaille pour un programme extérieur</b> : ${esc(g.media.raison || "")}. Ce n'est pas un ticket de l'usine : elle attend qu'il libère la carte.` : `<b>ComfyUI travaille pour l'usine</b> : ${esc(g.media.raison || "")}. Les tickets de code attendent.`)
    : g.lease ? `Réservée par ${esc(g.lease.owner)}${g.lease.reason ? ` : ${esc(g.lease.reason)}` : ""}.` : "";
  return `<div class="card"><div class="spread"><h2>Carte graphique</h2><span class="small off">${esc(c.name)}</span></div>
    ${cardJob(g)}
    <div class="gauges">
      <div><div class="spread small"><span class="muted">Mémoire</span><b>${go(c.used_mb)} / ${go(c.total_mb)}</b></div>
        <div class="bar big stack">${seg || `<i style="width:${pct(c.used_mb)}%"></i>`}</div><div class="small off">${go(free)} libres</div></div>
      <div><div class="spread small"><span class="muted">Calcul</span><b>${c.util} %</b></div>
        <div class="bar big"><i style="width:${c.util}%;background:${c.util > 90 ? "var(--warn)" : "var(--accent)"}"></i></div><div class="small off">${c.util > 90 ? "à fond" : c.util > 40 ? "occupée" : "calme"}</div></div>
    </div>
    ${rows ? `<div class="gp"><div class="gp-row gp-h small off"><span></span><span>Programme</span><span>Mémoire</span><span>Calcul</span><span></span></div>${rows}</div>` : `<div class="small off">Part de chaque programme : lecture en cours…</div>`}
    ${why ? `<div class="small" style="margin-top:8px">${why}</div>` : ""}
    ${clearButtons()}</div>`;
}

// 18/12 (the owner: « je veux un bouton vider ComfyUI, vider CG »): two buttons, on the home card and on the ComfyUI page.
const clearButtons = () => `<div class="row clear-row"><button class="ghost small" data-clear="comfyui" title="Annule les calculs en cours et en file dans ComfyUI, puis décharge ses modèles">Vider ComfyUI</button>
  <button class="ghost small" data-clear="gpu" title="Décharge les modèles d'Ollama et de ComfyUI de la carte graphique, sans arrêter aucun programme">Vider la carte (CG)</button></div>`;
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-clear]");
  if (!b) return;
  const kind = b.dataset.clear, path = kind === "comfyui" ? "/api/comfyui/clear" : "/api/gpu/clear";
  b.disabled = true;
  try {
    const probe = await api(path, {});
    if (probe.needs_confirmation) {
      const q = probe.queue, busy = (probe.busy || []).map((x) => `« ${x} »`).join(", ");
      const ask = kind === "comfyui"
        ? `Annuler ${q.running} calcul(s) en cours et ${q.waiting} en file dans ComfyUI ?${busy ? `\n${busy} sera mise en pause.` : ""}`
        : `Vider la carte ? ${busy} utilise la carte : ses modèles seront rechargés au prochain appel.`;
      if (!confirm(ask)) return;
    }
    const r = await api(path, { confirm: true });
    toast(kind === "comfyui"
      ? `ComfyUI vidé : ${r.cleared.running} calcul(s) annulé(s), ${r.cleared.waiting} retiré(s) de la file`
      : `Carte vidée : ${r.ollama.length ? `${r.ollama.length} modèle(s) Ollama déchargé(s)` : "aucun modèle Ollama chargé"}${r.comfyui ? ", ComfyUI libéré" : ""}`);
    setTimeout(render, 700);
  } catch (err) { console.error(err); } finally { b.disabled = false; }
});

function todoCard(o) {
  const lines = [];
  for (const c of o.code || []) {
    for (const id of c.a_valider || []) lines.push(`<div class="spread"><a href="#/code/${esc(c.project)}/${esc(id)}"><b>${esc(id)}</b> à valider</a><span class="pill s-waiting_decision">à toi</span></div>`);
    for (const t of c.bloques || []) lines.push(`<div><div class="spread"><a href="#/code/${esc(c.project)}/${esc(t.id)}"><b>${esc(t.id)}</b> ${esc(t.titre)}</a><span class="pill s-failed">bloqué</span></div>${t.raison && t.raison !== "BLOCKED" ? `<div class="small muted">${esc(t.raison)}</div>` : ""}</div>`);
  }
  // one line per request: the step that failed, the ones waiting for it only counted
  const bySubject = {};
  for (const t of o.problems) (bySubject[t.ticket_id] = bySubject[t.ticket_id] || []).push(t);
  for (const list of Object.values(bySubject)) {
    const t = list.find((x) => x.status === "failed") || list[0], more = list.length - 1;
    lines.push(`<div><div class="spread"><a href="#/tickets/${esc(t.ticket_id)}"><b>${esc(t.ticket_title)}</b></a>${pill(t.status)}</div><div class="small muted">${esc(t.title)} : ${esc(fr(t.status_reason))}${more ? ` · ${more} étape${more > 1 ? "s" : ""} en attente derrière` : ""}</div></div>`);
  }
  return `<div class="card"><h2>Ce qui attend quelqu'un</h2><div class="feed">${o.decisions.map(decisionCard).join("")}</div><div class="list">${lines.join("") || (o.decisions.length ? "" : `<div class="empty">Rien n'attend ni toi ni personne.</div>`)}</div></div>`;
}

function deliveriesCard(o) {
  const icon = { zip: "📦 livrable", projet: "📁 projet", page: "🌐 résultat", doc: "📄 doc", rapport: "🧪 rapport de tests" };
  const code = (o.code || []).filter((c) => c.derniers?.length).map((c) => `<div class="deliv-group"><div class="spread"><h3>Code · ${esc(c.project)}</h3><a class="small" href="#/code">tout voir</a></div>
    ${c.derniers.map((t) => `<div class="deliv"><a href="#/code/${esc(c.project)}/${esc(t.id)}"><b>${esc(t.id)}</b> ${esc(t.titre)}</a><span class="small off">${{ fait: "validé", a_valider: "livré, à valider", bloque: "bloqué", a_faire: "remis dans la file" }[t.statut] || esc(t.statut)} · ${dayHm(t.t)}</span></div>`).join("")}</div>`);
  const other = (o.deliveries || []).map((g) => `<div class="deliv-group"><div class="spread"><h3>${esc(g.name)}</h3>${g.project ? `<a class="small" href="#/projects">voir le projet</a>` : ""}</div>
    ${g.items.slice(0, 5).map((it) => `<div class="deliv"><div><a href="#/tickets/${esc(it.ticket_id)}"><b>${esc(it.title)}</b></a> ${it.status !== "done" ? pill(it.status) : ""} <span class="small off">${when(it.when)}</span></div>
      <div class="row">${it.files.map((f) => `<a class="chip" href="/artifacts/${esc(f.id)}" target="_blank" title="${esc(f.name)}">${icon[f.role] || esc(f.name)}</a>`).join("") || `<span class="small off">${it.count} fichier(s) de travail</span>`}</div></div>`).join("")}</div>`);
  const all = [...code, ...other];
  return `<div class="card"><h2>Dernières livraisons</h2>${all.join("") || `<div class="empty">Rien de livré pour l'instant.</div>`}</div>`;
}

function projectCard(p, t) {
  if (!p || !p.available) return "";
  const files = (p.files || []).map((f) =>
    `<li><a href="${esc(f.url)}" target="_blank">${esc(f.path)}</a> <span class="small off">v${esc(f.version)} · ${esc(String(f.size_bytes))} o</span></li>`).join("");
  const preuves = (p.preuves || []).map((a) =>
    `<li><a href="${esc(a.url)}" target="_blank">${esc(a.name)}</a> <span class="small off">v${esc(a.version)} · ${esc(String(a.sha256 || "").slice(0, 12))}…</span></li>`).join("");
  const tests = p.tests?.report
    ? `<a class="chip" href="${esc(p.tests.report.url)}" target="_blank">🧪 rapport de tests</a>`
    : "";
  const versions = (p.history || []).length > 1
    ? `<div class="small" style="margin-top:8px">Versions : ${p.history.map((v) => `<a href="#/tickets/${esc(v.ticket_id)}">v${esc(v.version)}</a>`).join(" · ")}</div>`
    : "";
  return `<div class="card project-card" id="project-card">
    <div class="spread"><h3>Projet récupérable</h3><span class="small off">copie autonome v${esc(p.version)}</span></div>
    <p class="small muted" style="margin-top:4px">Copie réelle des sources, ressources et tests de cette production, indépendante de son run d'origine. Archive téléchargeable ou copie de travail sur disque.</p>
    <div class="row" style="flex-wrap:wrap;gap:8px">
      <a class="chip" href="${esc(p.archive.url)}" download="${esc(p.archive.filename)}">📦 Télécharger le projet (.zip)</a>
      ${p.entry_url ? `<a class="chip" href="${esc(p.entry_url)}" target="_blank">▶ Ouvrir le point d'entrée</a>` : ""}
      ${tests}
      <a class="chip" href="#/versions/${esc(t.id)}">🕘 Historique des versions</a>
    </div>
<details style="margin-top:10px" data-key="project-files-${esc(t.id)}" ${OPEN_DETAILS.has(`project-files-${t.id}`) ? "open" : ""}><summary class="small">${(p.files || []).length} fichiers sources · preuves et rapport de tests</summary>
      <ul class="project-files">${files}${preuves}</ul>
      <div class="small muted">Archive : ${esc(p.archive.filename)} · ${esc(String(p.archive.size_bytes))} octets · SHA-256 ${esc(String(p.archive.sha256 || "").slice(0, 12))}…</div>
    </details>
    <div class="small muted" style="margin-top:8px">Copie de travail : <code>${esc(p.workspace.path)}</code></div>
    <form id="project-resume-form" class="row" style="margin-top:12px;flex-wrap:wrap">
      <input name="text" placeholder="Ex. : ${esc(p.resume_prompt_example)}" style="flex:1;min-width:280px">
      <button class="primary" type="submit">Reprendre le développement</button>
    </form>
    <div class="small muted" style="margin-top:5px">La nouvelle version repart des fichiers de ce projet, sans génération complète ; l'original reste conservé.</div>
    ${versions}
  </div>`;
}

// 15/12 (the owner: « sur la vue d'ensemble, je veux voir les 10 prochaines tâches en queue »)
function queueCard(o, limit = 0) {
  const q = o.queue || { items: [], total: 0 };
  const shown = limit ? q.items.slice(0, limit) : q.items;
  // 23/12 (audit UX): say what the queue waits for, not only the order
  const busyCard = ["busy", "media", "reserved", "bench"].includes(o.gpu_state?.state);
  const nReady = q.items.filter((x) => x.kind === "special" && x.ready).length, nAfter = q.items.filter((x) => x.kind === "special" && !x.ready).length;
  const why = nReady + nAfter ? `<div class="small off" style="margin:2px 0 6px">Parmi les ${q.items.length} prochaines : ${nReady} prête${nReady > 1 ? "s" : ""}${busyCard ? " (la carte est occupée : elles passent dans l'ordre)" : ""} · ${nAfter} après une étape précédente</div>` : "";
  const rows = shown.map((x, i) => {
    const special = x.kind === "special";
    return `<a class="q-row" href="${special ? `#/tickets/${esc(x.id)}` : `#/code/${esc(x.project)}/${esc(x.id)}`}">
      <span class="q-n">${i + 1}</span><span class="q-src ${x.kind}">${special ? "demande spéciale" : `code · ${esc(x.project)}`}</span>
      <span class="q-t"><b>${special ? "" : `${esc(x.id)} `}${esc(special ? titreFr(x.title) : x.title)}</b>${special ? `<span class="small off">${esc(x.of)} · priorité ${x.priority}${x.ready ? (busyCard ? " · prête, attend que la carte se libère" : " · prête") : " · attend l'étape précédente"}</span>` : ""}</span></a>`;
  }).join("");
  return `<div class="card"><div class="spread"><h2>Les ${Math.max(1, shown.length)} prochaines tâches</h2><span class="small off">${q.total} en file</span></div>
    ${gpuStrip(o.gpu_state)}${why}
    ${rows ? `<div class="q-list">${rows}</div>` : `<div class="empty">La file est vide.</div>`}
    ${limit && q.total > shown.length ? `<div class="small off" style="margin-top:6px"><a href="#/tickets">Voir les ${q.total - shown.length} autres</a></div>` : ""}</div>`;
}

function benchCard(b) {
  if (!b) return "";
  const hm = (t) => new Date(t * 1000).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
  const role = ROLE_FR[b.role] ? ROLE_FR[b.role][0] : b.role;
  const waiting = b.phase === "waiting";
  const what = b.model ? `${waiting ? "Prochaine mesure" : "Mesure"} : <b>${esc(b.model)}</b>, rôle « ${esc(role)} »${b.case ? ` (cas ${esc(b.case)})` : ""}` : "Préparation de la mesure";
  const state = waiting ? `<span class="small off">En attente : ${esc(b.why || "la carte graphique se libère")}</span>` : `<span class="small">Mesure en cours</span>`;
  const eta = b.eta ? `fin estimée vers <b>${hm(b.eta)}</b>` : "fin estimée dès quelques mesures";
  return `<div class="card"><div class="spread"><h2>Banc de test des modèles</h2>${state}</div>
    <p>${what}</p>
    <div class="bar" style="height:14px;background:#2a2f3a;border-radius:7px;overflow:hidden"><div style="width:${b.percent}%;height:100%;background:#4c9aff"></div></div>
    <p class="small"><b>${b.percent} %</b> : ${b.done} mesures faites sur ${b.total}, ${eta}. Les tickets de code attendent la fin.</p></div>`;
}

// 16/12 (review of the Overview): the page says first what needs a person, once per cause, and « rien à faire » when true
const KIND_FR = { decision: "Décision", task_failed: "En panne", special_failed: "Demande échouée", code_blocked: "Ticket bloqué", to_validate: "À valider" };
// 23/12 (audit UX): the common raw English errors, said in French with what to do; the raw text stays in the tooltip
const REASON_FR = [
  [/GPU réservé : file ComfyUI occupée/i, "La carte graphique était occupée par ComfyUI. Réessayer quand la carte est libre."],
];
function reasonFr(r) {
  const raw = String(r || "");
  if (/delivery blocked: relevant artifacts lack an accepted quality control/i.test(raw)) {
    const files = ((raw.match(/quality control:\s*(.*?)(?:\s+(?:Run|Inspection)\b|$)/i) || [])[1] || "").trim().replace(/\.$/, "");
    if (/=inspected\b/i.test(files)) {
      return "Livraison bloquée : contrôle qualité déjà effectué mais non accepté. Corriger les défauts signalés par le juge, puis relancer la livraison.";
    }
    return "Livraison bloquée : un résultat n'a pas encore passé le contrôle qualité. Lancer l'inspection de l'image, puis relancer la livraison.";
  }
  const hit = REASON_FR.find(([re]) => re.test(raw)); return hit ? hit[1] : raw;
}
// identical failures (same step title and same cause) are one row with ×N, pointing at the first one
function groupTriageItems(items) {
  const groups = new Map();
  for (const i of items) {
    const key = `${i.kind}|${i.title}|${i.reason || ""}`;
    const g = groups.get(key);
    if (g) g.n += 1; else groups.set(key, { ...i, n: 1 });
  }
  return [...groups.values()];
}
function triageCard(t) {
  if (!t) return "";
  const lvl = { ok: ["s-succeeded", "tout va bien"], attention: ["s-waiting_decision", "à regarder"], problem: ["s-failed", "à réparer"] }[t.level];
  const rows = groupTriageItems(t.items).map((i) => `<a class="tri-row" href="${esc(i.href)}"${i.reason ? ` title="${esc(i.reason)}"` : ""}>
      <span class="tri-kind tri-${esc(i.kind)}">${esc(KIND_FR[i.kind] || i.kind)}</span>
      <span class="tri-t"><b>${esc(i.title)}${i.n > 1 ? ` <span class="pill">×${i.n}</span>` : ""}</b>${i.reason ? `<span class="small off">${esc(reasonFr(i.reason))}</span>` : ""}</span>
      <span class="tri-n">${i.blocked_count ? `bloque ${i.blocked_count} autre${i.blocked_count > 1 ? "s" : ""} étape${i.blocked_count > 1 ? "s" : ""}` : i.count ? `${i.count}` : ""}</span></a>`).join("");
  return `<div class="card tri tri-${esc(t.level)}"><div class="spread"><h2>${esc(t.headline)}</h2><span class="pill ${lvl[0]}">${lvl[1]}</span></div>
    ${rows ? `<div class="tri-list">${rows}</div>` : `<div class="small off" style="margin-top:4px">Aucune décision à prendre, rien en panne, rien à valider.</div>`}</div>`;
}

// 16/12: the card as an availability indicator for the agents, not only gauges
const GPU_STATE_FR = { free: ["s-succeeded", "disponible"], busy: ["s-waiting_decision", "occupée"], media: ["s-active", "ComfyUI"], reserved: ["s-waiting_decision", "réservée"], bench: ["s-active", "mesure"], unknown: ["s-pending", "inconnue"] };
const RISK_FR = { none: "", medium: "mémoire serrée", high: "mémoire presque pleine : un second modèle ne tiendra pas", conflict: "un modèle et ComfyUI se disputent la carte", unknown: "" };
function gpuStrip(a) {
  if (!a) return "";
  const [cls, word] = GPU_STATE_FR[a.state] || GPU_STATE_FR.unknown;
  const risk = RISK_FR[a.risk];
  const wait = (a.waiting || []).length ? `<span class="small off">${a.waiting.length} en attente : ${a.waiting.slice(0, 3).map((w) => esc(String(w).length > 38 ? `${String(w).slice(0, 38)}…` : String(w))).join(", ")}${a.waiting.length > 3 ? "…" : ""}</span>` : "";
  return `<div class="gpu-strip"><span class="pill ${cls}">Carte ${word}</span><b>${esc(a.label)}</b>
    ${a.free_mb == null ? "" : `<span class="small muted">${go(a.free_mb)} libres</span>`}${wait}
    ${risk ? `<span class="gpu-risk risk-${esc(a.risk)}">⚠ ${esc(risk)}</span>` : ""}</div>`;
}

// 16/12: the statistics stay one click away but no longer fill the screen: five figures, the detail folded
function statsCompact(c) {
  const s = c.stats || {};
  const kpi = (label, val, href = "", tip = "") => `<${href ? `a href="${href}"` : "div"} class="kpi kpi-s"${tip ? ` title="${esc(tip)}"` : ""}><span class="muted small">${label}</span><b>${val}</b></${href ? "a" : "div"}>`;
  const pct = s.reussite_7j == null ? "—" : `${s.reussite_7j} %`;
  const detail = statsCard(c).replace(/^<div class="card">/, '<div class="stats-detail">');
  return `<div class="card"><div class="spread"><h2>Chiffres · ${esc(c.project)}</h2><span class="small off">7 jours</span></div>
    <div class="kpis tight">${kpi("Livrés sans blocage", pct, "", `${s.livres_7j ?? 0} livrés, ${s.bloques_7j ?? 0} bloqués sur 7 jours. Ce n'est ni la qualité du résultat ni le taux d'essais valides (voir le détail par modèle).`)}${kpi("Livrés", s.livres_7j ?? 0)}${kpi("Temps moyen", s.duree_moyenne_min == null ? "—" : `${s.duree_moyenne_min} min`)}${kpi("Bloqués", s.bloques ?? 0, s.bloques ? "#/tickets" : "")}${kpi("Jetons aujourd'hui", s.jetons_aujourdhui ? `${Math.round(s.jetons_aujourdhui / 1000)} k` : "—")}</div>
    <details class="fold"><summary class="small">Détail par modèle et historique</summary>${detail}</details></div>`;
}

const OVERVIEW_TABS = [["direct", "En direct"], ["livraisons", "Livraisons & suites"], ["chiffres", "Chiffres & santé"]];

// ------------------------------------------------------------------ Cockpit : carte héros, livraisons, santé
function cockpitDeliveries(liv) {
  if (!liv) return "";
  const rows = [];
  for (const c of liv.code || []) {
    for (const t of (c.derniers || []).slice(0, 1)) rows.push({ when: t.t, title: t.titre, sub: `${c.project} · code`, href: `#/code/${encodeURIComponent(c.project)}/${encodeURIComponent(t.id)}`, ok: t.statut === "fait" });
  }
  for (const g of liv.deliveries || []) {
    for (const it of (g.items || []).slice(0, 2)) rows.push({ when: it.when, title: it.title, sub: g.name, href: `#/tickets/${encodeURIComponent(it.ticket_id)}`, ok: it.status === "done" });
  }
  rows.sort((a, b) => new Date(b.when || 0) - new Date(a.when || 0));
  const top = rows.slice(0, 4);
  return `<div class="card cockpit-deliveries"><div class="spread"><h2>Dernières livraisons</h2><a class="small" href="#/cockpit?tab=livraisons">Tout voir →</a></div>${top.length ? top.map((r) => `<div class="cd-row"><div class="cd-main"><a href="${r.href}"><b>${esc(String(r.title || "").slice(0, 90))}</b></a><span class="small off">${esc(r.sub)} · ${when(r.when)}</span></div>${r.ok ? '<span class="pill s-done">livré</span>' : '<span class="pill s-waiting_decision">à valider</span>'}</div>`).join("") : `<div class="empty">Rien livré pour l'instant.</div>`}</div>`;
}

function cockpitHealth(o) {
  const gpu = o.gpu || {}, card = gpu.card || {};
  const util = Math.max(0, Math.min(100, Math.round(Number(card.util) || 0)));
  const used = Number(card.used_mb || 0), total = Number(card.total_mb || 0);
  const model = (gpu.models || [])[0];
  const prog = (model && model.name) || (gpu.media ? "ComfyUI" : "Aucun modèle de l'usine chargé");
  const busyGpu = !!(model || gpu.media);
  const memPct = total ? Math.max(0, Math.min(100, Math.round((100 * used) / total))) : 0;
  const ticks = [0, 25, 50, 75, 100].map((v) => {
    const a = ((180 + v * 1.8) * Math.PI) / 180;
    const x1 = 100 + Math.cos(a) * 65, y1 = 112 + Math.sin(a) * 65;
    const x2 = 100 + Math.cos(a) * 74, y2 = 112 + Math.sin(a) * 74;
    return `<line class="speedo-tick" x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}"/>`;
  }).join("");
  return `<div class="card cockpit-power" id="cockpit-power">
    <div class="spread"><h2>Puissance en cours</h2><span class="power-state"><span class="pulse-dot${busyGpu ? " on" : ""}" id="power-pulse"></span><span id="power-state-label">${busyGpu ? "calcul en cours" : (o.pause_globale?.active ? "en pause" : "au repos")}</span></span></div>
    <div class="power-grid">
      <div class="speedo" id="speedo">
        <svg viewBox="0 0 200 128" role="img" aria-label="Charge de la carte graphique : ${util} %">
          <defs><linearGradient id="speed-grad" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#7fa0a3"/><stop offset=".5" stop-color="#c9884f"/><stop offset="1" stop-color="#d0705a"/></linearGradient></defs>
          <path class="speedo-bg" d="M18 112 A 82 82 0 0 1 182 112" pathLength="100"/>
          <path class="speedo-fill" id="power-arc" d="M18 112 A 82 82 0 0 1 182 112" pathLength="100" stroke-dasharray="${util} 100"/>
          ${ticks}
          <g class="speedo-needle" id="power-needle" style="transform:rotate(${(-90 + util * 1.8).toFixed(1)}deg)"><line x1="100" y1="112" x2="100" y2="38"/><circle cx="100" cy="112" r="5"/></g>
        </svg>
        <div class="speedo-read"><b id="power-util">${util}</b><span>%</span><small>charge CG</small></div>
      </div>
      <div class="power-facts">
        <div class="power-fact"><span class="off">Calcul en cours</span><b id="power-prog" title="${esc(prog)}">${esc(prog)}</b></div>
        <div class="power-fact"><span class="off">Mémoire CG occupée <span class="power-mem-pct" id="power-mem-pct">${total ? `${memPct} %` : ""}</span></span><b id="power-ram">${used ? `${go(used)} utilisés / ${go(total)}` : (total ? go(total) : "—")}</b>
          <div class="power-mem-track" role="img" aria-label="Mémoire de la carte occupée : ${memPct} %"><i id="power-mem-fill" style="width:${memPct}%"></i></div></div>
        <div class="small off">Le cadran mesure la vitesse de calcul (0–100 %), la mémoire est la place occupée sur la carte.</div>
      </div>
    </div>
    <div class="power-history" id="power-history">
      <div class="power-history-head"><span class="power-history-title">Historique de charge</span><span class="small off" id="power-history-meta">un relevé toutes les 4 s</span><span class="power-history-legend"><i></i> maintenant</span></div>
      <div class="power-bars" id="power-bars" role="img" aria-label="Historique de charge"></div>
      <div class="small off power-history-note" id="power-history-note">Premier relevé — la charge sera tracée à chaque rafraîchissement (4 s).</div>
    </div>
    <div class="power-links"><span class="off">${esc(card.name || "Carte graphique")}</span><span class="spacer"></span><a href="#/chiffres">Chiffres →</a><a href="#/models">Modèles →</a><a href="#/comfyui">ComfyUI →</a><a href="#/components">Compétences →</a></div>
  </div>`;
}

function cockpitHero(o, d) {
  const run0 = (o.running || [])[0];
  if (!run0) {
    const media = (o.gpu || {}).media;
    if (media && media.externe) {
      // 23/12: « Rien sur la carte pour l'instant » contredisait la bande GPU qui annonçait le test extérieur.
      const who = media.titre || media.ticket_id || "Programme extérieur";
      const step = media.etape ? ` — ${esc(media.etape)}` : "";
      return `<div class="card cockpit-hero quiet"><div class="eyebrow">Sur la carte</div><h2 class="hero-title">${esc(who)}</h2><div class="small muted">ComfyUI travaille pour un programme extérieur${step}. Aucune étape de l'usine n'est en cours : la file ci-dessous indique la suite.</div></div>`;
    }
    return `<div class="card cockpit-hero quiet"><div class="eyebrow">Sur la carte</div><h2 class="hero-title">Rien sur la carte pour l'instant</h2><div class="small muted">${o.code_stopped ? "L'usine de code est arrêtée à ta demande." : "Aucune étape en cours. La file ci-dessous indique la suite."}</div></div>`;
  }
  const x = run0.task, run = run0.run || {};
  const gpu = d ? taskGpu(d, x) : null;
  const startedAt = run.started_at || x.updated_at;
  const elapsed = startedAt ? Math.max(0, (Date.now() - new Date(startedAt).getTime()) / 1000) : null;
  const more = (o.running || []).length - 1;
  const projectId = d?.ticket?.project_id || d?.request?.project_id || "";
  const projectName = projectId ? ((d?.projects || []).find((p) => p.id === projectId)?.name || "") : "";
  // Certains anciens tickets pointent vers un projet qui n'est plus dans Projets : on montre
  // quand même un libellé lisible à partir de l'identifiant, sans faire croire qu'il est ouvrable.
  const projectPretty = String(projectId || "").replace(/[-_]+/g, " ").replace(/\b(2d|3d)\b/gi, (m) => m.toUpperCase()).replace(/\b\w/g, (c) => c.toUpperCase());
  const projectHtml = !d ? `<span class="hero-project none">…</span>`
    : projectName ? `<a class="hero-project" href="${esc(hashOf("/projects", { projet: projectId }))}" title="Voir le projet « ${esc(projectName)} »">${esc(projectName)}</a>`
      : projectId ? `<span class="hero-project missing" title="Ancien identifiant de projet « ${esc(projectId)} » : il n’est plus dans la liste Projets.">${esc(projectPretty)}</span>`
        : `<span class="hero-project none">Sans projet</span>`;
  return `<div class="card cockpit-hero${gpu ? " has-gpu" : ""}">${gpuGaugeHtml(gpu)}
    <div class="spread"><span class="eyebrow">Sur la carte</span><span class="pill s-running"><span class="pulse-dot on"></span> en cours</span></div>
    <div class="row" style="margin-top:8px"><span class="cap">${esc(x.capability)}</span><span class="small off">${esc(run.component_id || "")}</span></div>
    <div class="hero-project-row"><span class="hero-project-label">Projet</span>${projectHtml}</div>
    <h2 class="hero-title">${esc(titreFr(x.title))}</h2>
    <div class="small muted">${esc(String(run0.ticket_title || "").slice(0, 110))}</div>
    ${d ? progressHtml(taskProgress(d, x), "hero-prog node-prog") : ""}
    <div class="row hero-meta">${gpu ? `<span>CG <b>${esc(go(gpu.mb))}</b> ${gpu.live ? "réservés" : "demandés"} sur ${esc(go(gpu.total))}</span>` : ""}${elapsed != null ? `<span class="small muted" id="hero-elapsed" data-started-at="${esc(startedAt || "")}">depuis ${esc(dur(elapsed))}</span>` : ""}<span class="spacer"></span><a class="button primary small" href="${esc(hashOf(`/tickets/${encodeURIComponent(x.ticket_id)}`, { vue: "plan", task: x.id }))}">Voir l’étape →</a></div>
    ${more > 0 ? `<div class="small off" style="margin-top:8px">+ ${more} autre${more > 1 ? "s" : ""} étape${more > 1 ? "s" : ""} en cours — <a href="#/tickets">voir les productions</a></div>` : ""}</div>`;
}

async function overview(arg, arg2, tab) {
  const vue = OVERVIEW_TABS.some(([k]) => k === tab) ? tab : "direct";
  const calls = [api(`/api/overview?vue=${vue}`), api("/api/projects?resume=1")];
  if (vue === "direct") calls.push(api("/api/overview?vue=livraisons").catch((e) => { if (isStale(e)) throw e; return null; }));
  const [o, projects, liv] = await Promise.all(calls);
  state.projects = projects;
  // Chaque onglet ne reçoit que les blocs qui le concernent : ne touche pas aux états absents.
  if (o.card !== undefined) state.card = o.card;
  if (o.card_job !== undefined) state.card_job = o.card_job;
  if (o.code_stopped !== undefined) state.code_stopped = o.code_stopped;
  if (o.preempt !== undefined) state.preempt = o.preempt;
  if (o.modes !== undefined) state.modes = o.modes;
  if (o.special !== undefined) state.special = o.special || [];
  if (o.bench !== undefined) state.bench = o.bench;
  if (o.decisions) setDecisionBadge(o.decisions.length);
  if (o.pause_globale) applyTopbarPause(o.pause_globale);
  let runDetail = null;
  if (vue === "direct" && (o.running || []).length) {
    runDetail = await api(`/api/tickets/${encodeURIComponent(o.running[0].task.ticket_id)}`).catch((e) => { if (isStale(e)) throw e; return null; });
  }
  const code = o.code || [];
  document.title = (o.pause_globale?.active ? "⏸ PAUSE · " : "") + document.title.replace(/^⏸ PAUSE · /, "");
  const tabs = tabBar(OVERVIEW_TABS.map(([key, label]) => ({ key, label, href: hashOf("/cockpit", { tab: key === "direct" ? "" : key }) })), vue);
  let body;
  if (vue === "direct") {
    body = `<div class="cockpit-grid"><div class="cockpit-main">
        ${triageCard(o.triage)}
        ${cockpitHero(o, runDetail)}
        ${queueCard(o, 5)}
        <details class="fold cockpit-adv"><summary>Détail des projets, demandes et contrôles</summary>
          <div class="grid g2" style="margin-top:12px">${code.map(nowCard).join("")}${specialCard(o)}</div>${pauseBar(code)}
        </details>
      </div><aside class="cockpit-side">${cockpitDeliveries(liv)}${cockpitHealth(o)}</aside></div>`;
  } else if (vue === "livraisons") {
    body = `${factoryCard(o.factory_work)}<div class="grid g2">${todoCard(o)}${deliveriesCard(o)}</div>`;
  } else {
    body = `${benchCard(o.role_bench)}${code.filter((c) => c.stats).map(statsCompact).join("") || `<div class="card empty">Aucune statistique pour l'instant.</div>`}`;
  }
  $("#main").innerHTML = `<div class="page-head"><h1>Cockpit</h1><p class="page-sub">Ce qui demande ton attention, maintenant. Le détail est à un clic.</p></div>${tabs}${body}`;
}
setInterval(() => liveTick("overview", 15000), 5000);
// A running step holds no SSE event while its ETA counts down: refresh its time gauge once per second.
setInterval(() => liveTick("ticketView", 1000), 1000);

async function chiffresView() {
  const o = await api("/api/overview?vue=chiffres");
  const code = o.code || [];
  const mem = o.memory || {};
  const memoryCard = o.memory ? `<div class="card"><h2>Mémoire cumulative</h2>
    <p class="small muted">Faits enregistrés après livraison et rappels proposés au Planner. Aucun gain de réussite n’est déduit de ces compteurs.</p>
    <div class="row" style="gap:1.5rem;flex-wrap:wrap">
      <span><b>${esc(mem.experiences || 0)}</b> expérience(s) livrée(s)</span>
      <span><b>${esc(mem.reuse_events || 0)}</b> rappel(s) tracé(s)</span>
      <span><b>${esc(mem.tickets_with_reuse || 0)}</b> ticket(s) avec réutilisation</span>
      <span><b>${esc(mem.reused_skill_mentions || 0)}</b> compétence(s) suggérée(s)</span>
    </div>
    ${(mem.distinct_skills || []).length ? `<div class="small">Compétences rappelées : ${esc(mem.distinct_skills.join(", "))}</div>` : ``}
  </div>` : ``;
  const vw = o.verdicts || {};
  const vrow = (label, w) => !w || !w.total ? `<tr><td>${label}</td><td colspan="5" class="muted small">aucun verdict sur cette période</td></tr>`
    : `<tr><td>${label}</td><td><b>${w.accepted}</b> <span class="small muted">(${Math.round(100 * w.accepted / w.total)} %)</span></td><td>${w.reservations}</td><td>${w.redo}</td><td>${w.other || 0}</td><td class="muted">${w.total}</td></tr>`;
  const verdictCard = o.verdicts ? `<div class="card"><h2>Jugé bon ?</h2>
    <p class="small muted">Verdicts du juge sur les tickets relus. C'est le seul chiffre qui dit si le résultat est <b>bon</b> : « Réponse valide » (ci-dessous) dit seulement que l'essai a rendu quelque chose d'exploitable.</p>
    <table><thead><tr><th>Période</th><th>Jugé bon</th><th>Avec réserves</th><th>À refaire</th><th>Autre</th><th>Verdicts</th></tr></thead><tbody>${vrow("24 h", vw["24h"])}${vrow("7 jours", vw["7j"])}</tbody></table></div>` : ``;
  $("#main").innerHTML = `<div class="page-head"><h1>Système</h1><p class="page-sub">Chiffres &amp; santé des 7 derniers jours.</p></div>${systemTabs("chiffres")}
    <details class="fold help"><summary class="small">Comment lire ces chiffres ?</summary><p class="muted small"><b>Livrés sans blocage</b> : part des tickets livrés sans être bloqués ; c'est un état technique, pas un jugement sur le résultat. <b>Valide</b> (dans le détail par modèle) : l'essai a rendu une réponse exploitable, ce qui ne veut pas dire que le résultat est bon. Seul un verdict du juge ou du relecteur dit « bon » ; ces verdicts ne sont pas encore agrégés ici.</p></details>
    ${verdictCard}
    ${memoryCard}
    ${benchCard(o.role_bench)}
    <div class="grid g2">${code.filter((c) => c.stats).map(statsCompact).join("") || `<div class="card empty">Aucune statistique pour l'instant.</div>`}</div>`;
}

// ------------------------------------------------------------------ 2. requests and tickets

// 16/12 (the owner : « je devrais avoir un ticket BL par sous-élément découpé ») : une ligne par étape de chaque demande en cours
const STEP_WORD = { succeeded: "fait", running: "en cours", failed: "en panne", blocked: "attend une étape en panne", replaced: "à refaire" };
function requestBacklog(subjects) {
  const items = subjects.map((r) => {
    const { kept, bar, count } = specialProgress(r);
    const code = r.ticket_id.slice(-4).toUpperCase();
    const aside = r.atelier?.backlog;
    return `<div class="bl-request"><div class="spread"><a href="${specialLink(r)}"><b>BL-${esc(code)}</b> ${flowChip(r.flow)}${kindChip(r.kind)} ${esc(r.title || r.request.slice(0, 90))}</a><span class="small off">${aside ? "au backlog" : r.status === "failed" ? "en panne" : count}</span></div>${bar}
      ${kept.map((x, i) => `<div class="bl-step ${STEP_CLS[x.status] || ""}"><span class="small off">BL-${esc(code)}.${i + 1}</span><span>${esc(titreFr(x.title))}</span><span class="small">${STEP_WORD[x.status] || "à venir"}</span></div>`).join("") || `<div class="small off">pas encore découpée</div>`}</div>`;
  }).join("");
  return `<div class="card"><h2>Backlog des demandes</h2>${items || `<div class="small off">Rien en attente.</div>`}</div>`;
}

const TICKET_TABS = [["demandes", "Demandes"], ["produits", "Derniers produits"], ["code", "Tickets de code"], ["decoupages", "Découpages"], ["archives", "Archives"]];

const EYE_SVG = (crossed) => `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z"/><circle cx="12" cy="12" r="3"/>${crossed ? '<line x1="3" y1="3" x2="21" y2="21"/>' : ""}</svg>`;

async function tickets(arg, arg2, tab) {
  const active = TICKET_TABS.some(([k]) => k === tab) ? tab : "demandes";
  const [reqs, tks, projects] = await Promise.all([api("/api/requests?resume=1"), api("/api/tickets?resume=1"), api("/api/projects?resume=1")]);
  const subjects = active === "demandes" ? await api("/api/subjects").catch((e) => { if (isStale(e)) throw e; return []; }) : [];
  state.projects = projects;
  const orphan = tks.filter((t) => !t.request_id);
  const hid = new Set((await api("/api/masquees").catch((e) => { if (isStale(e)) throw e; return { ids: [] }; })).ids);
  const showHid = !!state.showHidden;
  const nHidden = tks.filter((t) => hid.has(t.id) && !["done", "cancelled"].includes(t.status)).length;
  const eyeBtn = (t) => (t ? ` <button type="button" class="eye ghost small" data-eye="${esc(t.id)}" data-show="${hid.has(t.id) ? 1 : 0}" title="${hid.has(t.id) ? "Réafficher cette production" : "Masquer cette production"}" aria-label="${hid.has(t.id) ? "Réafficher" : "Masquer"}">${EYE_SVG(!hid.has(t.id))}</button>` : "");
  const nCancelled = tks.filter((t) => t.status === "cancelled").length + reqs.filter((r) => r.status === "cancelled" && !r.tickets.length).length;
  const delBtn = (t) => (t && t.status === "cancelled" ? ` <button class="danger small" data-rm="${esc(t.id)}" data-title="${esc(t.title)}">Supprimer</button>` : "");
  const q = codeQ();
  const hadFocus = document.activeElement?.id === "q-texte";
  const over = (t) => t && ["done", "cancelled"].includes(t.status);
  const pname = (id) => (((projects || []).find((p) => p.id === id) || {}).name || id);
  const reqRow = ({ r, t }) => {
    const full = t && tks.find((x) => x.id === t.id);
    const title = t ? (t.title || r.text) : r.text;
    const project = r.project_id || t?.project_id || "";
    return `<tr class="${t ? "clickable" : ""}" ${t && hid.has(t.id) ? 'data-hidden="1"' : ""} ${t ? `data-href="#/tickets/${esc(t.id)}"` : ""} data-qp="${esc(r.project_id || "")}" data-qt="${esc(`${r.text} ${t ? t.title : ""}`.toLowerCase())}">
        <td class="prod-title" title="${esc(r.text || "")}"><b>${esc(String(title).slice(0, 150))}${String(title).length > 150 ? "…" : ""}</b>${delBtn(t)}${eyeBtn(t)}
          <div class="small off prod-meta">${t ? kindChip(t.kind) : ""}${project ? `<span class="tag proj-tag" style="--pc:${window.UsineShell.projColor(pname(project))}">${esc(pname(project))}</span>` : ""}<span>${esc(r.source || "")}</span></div></td>
        <td>${t ? pill(t.status) : pill(r.status)} ${outcomePill(full)}</td>
        <td>${full ? `${full.tasks_done}/${full.tasks_total}` : ""}</td>
        <td>${t ? prioSel(`plat||${t.id}`, t.priority) : ""}</td><td class="small">${when(r.created_at)}</td></tr>`;
  };
  const orphanRow = (t) => `<tr class="clickable" ${hid.has(t.id) ? 'data-hidden="1"' : ""} data-href="#/tickets/${esc(t.id)}" data-qp="${esc(t.project_id || "")}" data-qt="${esc(String(t.title || "").toLowerCase())}"><td class="prod-title"><b>${esc(String(t.title || "").slice(0, 150))}${String(t.title || "").length > 150 ? "…" : ""}</b>${delBtn(t)}${eyeBtn(t)}<div class="small off prod-meta">${kindChip(t.kind)}${t.project_id ? `<span class="tag proj-tag" style="--pc:${window.UsineShell.projColor(pname(t.project_id))}">${esc(pname(t.project_id))}</span>` : ""}<span>créé directement</span></div></td><td>${pill(t.status)}</td><td>${t.tasks_done}/${t.tasks_total}</td><td>${prioSel(`plat||${t.id}`, t.priority)}</td><td class="small">${when(t.created_at)}</td></tr>`;
  const all = reqs.flatMap((r) => (r.tickets.length ? r.tickets : [null]).map((t) => ({ r, t })));
  const liveRows = all.filter((x) => !over(x.t) && !(!x.t && x.r.status === "cancelled") && (showHid || !(x.t && hid.has(x.t.id))));
  const orphanLive = orphan.filter((t) => !over(t) && (showHid || !hid.has(t.id)));
  const oldRows = all.filter((x) => !liveRows.includes(x));
  const nArchived = oldRows.length + orphan.filter(over).length;
  const reqTable = (body) => `<table class="prod-table"><thead><tr><th>Production</th><th>État</th><th>Avancement</th><th>Priorité</th><th>Créé</th></tr></thead><tbody>${body}</tbody></table>`;
  const tabs = productionTabs(active, {
    demandes: liveRows.length + orphanLive.length,
    archives: nArchived,
  });
  const projectOptions = [...new Set([...(state.codeProjects || []), ...projects.map((p) => p.id)])];
  const filterBar = (withEpic) => `<div class="card"><div class="row" style="gap:8px;align-items:center;flex-wrap:wrap">
      <b>Filtrer</b>
      <select id="q-projet"><option value="">Tous les projets</option>${projectOptions.map((p) => `<option value="${esc(p)}"${q.projet === p ? " selected" : ""}>${esc(pname(p))}</option>`).join("")}</select>
      <input id="q-texte" type="search" style="min-width:260px" placeholder="${withEpic ? "Chercher : numéro, titre, épopée…" : "Chercher : demande, ticket, projet…"}" value="${esc(q.texte)}">
      ${withEpic ? `<select id="q-epopee"><option value="">Toutes les épopées</option>${(state.codeEpics || []).map((e) => `<option value="${esc(e)}"${q.epopee === e ? " selected" : ""}>${esc(e)}</option>`).join("")}</select>` : ""}
      <button class="ghost" id="q-raz">Effacer les filtres</button>
      ${!withEpic && (nHidden || showHid) ? `<button class="ghost" id="q-hid">${showHid ? "Cacher les masquées" : `Voir les masquées (${nHidden})`}</button>` : ""}
    </div>${withEpic ? `<div class="small muted" style="margin-top:6px">L'état se choisit avec les boutons de chaque projet. Dans « À faire », les flèches fixent l'ordre que la boucle de l'usine suit pour prendre le prochain ticket.</div>` : ""}</div>`;

  let body;
  if (active === "code") {
    body = `${filterBar(true)}<div id="code-cards"><div class="empty"><span class="spin"></span> Lecture des tickets de code…</div></div>`;
  } else if (active === "produits") {
    body = `<div id="recent-products"><div class="card empty"><span class="spin"></span> Lecture des derniers produits…</div></div><div id="timing-panel"></div>`;
  } else if (active === "decoupages") {
    body = `<div id="ticket-tree"><div class="empty"><span class="spin"></span> Lecture des découpages…</div></div>`;
  } else if (active === "archives") {
    body = `${nCancelled ? `<div class="spread" style="margin-bottom:8px"><span class="small muted">${nCancelled} demande(s) annulée(s)</span><button class="danger" id="purge">Purger tout ce qui est annulé</button></div>` : ""}
      <div class="card"><h2>Archives : livrées et annulées (${nArchived})</h2>${nArchived ? reqTable(oldRows.map(reqRow).join("") + orphan.filter(over).map(orphanRow).join("")) : `<div class="empty">Aucune archive.</div>`}</div>`;
  } else {
    body = `<details class="fold backlog-fold" data-key="request-backlog" ${OPEN_DETAILS.has("request-backlog") ? "open" : ""}><summary><b>Backlog des demandes</b> <span class="small off">(${subjects.length} sujet${subjects.length > 1 ? "s" : ""})</span></summary>${requestBacklog(subjects)}</details>${filterBar(false)}
      <div class="card"><h2>Demandes en cours</h2>${liveRows.length || orphanLive.length ? reqTable(liveRows.map(reqRow).join("") + orphanLive.map(orphanRow).join("")) : `<div class="empty">Aucune demande en cours.</div>`}</div>`;
  }
  const sub = active === "produits" ? "Images, vidéos, modèles 3D et livrables globaux sortis dernièrement — le dernier fichier de chaque nom dans chaque ticket." : "Demandes, tickets de code, découpages et archives — une seule liste à parcourir.";
  $("#main").innerHTML = `<div class="page-head"><h1>Productions</h1><p class="page-sub">${esc(sub)}</p></div>${tabs}${body}`;

  document.querySelectorAll("[data-rm]").forEach((b) => b.addEventListener("click", async (e) => {
    e.stopPropagation();
    if (!confirmDelete(b.dataset.title)) return;
    if (await pressed(b, "…", async () => { await api(`/api/tickets/${b.dataset.rm}`, { action: "delete" }); return true; })) { toast("Demande supprimée"); render(); }
  }));
  $("#q-hid")?.addEventListener("click", () => { state.showHidden = !state.showHidden; render(); });
  document.querySelectorAll("[data-eye]").forEach((b) => b.addEventListener("click", async (e) => {
    e.stopPropagation();
    await api("/api/masquees", { id: b.dataset.eye, hidden: b.dataset.show !== "1" });
    render();
  }));
  $("#purge")?.addEventListener("click", async (e) => {
    if (!confirm(`Supprimer définitivement les ${nCancelled} demande(s) annulée(s) ?\n\nImpossible de les retrouver ensuite.`)) return;
    let res;
    if (await pressed(e.currentTarget, "Purge…", async () => { res = await api("/api/purge", {}); return true; })) {
      toast(`${res.deleted} supprimée(s)${res.kept ? `, ${res.kept} gardée(s) : une étape y tourne encore` : ""}`); render();
    }
  });
  if (active === "demandes" || active === "code") {
    const setQ = (k, v) => { codeQ()[k] = v; if (active === "code") drawCodeCards(); else filterPlatformRows(); };
    $("#q-projet").addEventListener("change", (e) => setQ("projet", e.target.value));
    if (active === "code") $("#q-epopee").addEventListener("change", (e) => setQ("epopee", e.target.value));
    $("#q-texte").addEventListener("input", (e) => setQ("texte", e.target.value));
    $("#q-raz").addEventListener("click", () => { state.codeQ = { projet: "", texte: "", epopee: "" }; render(); });
    if (hadFocus) { const i = $("#q-texte"); if (i) { i.focus(); i.setSelectionRange(i.value.length, i.value.length); } }
  }
  if (active === "demandes") filterPlatformRows();
  if (active === "code") {
    if (state.codeData) drawCodeCards(); // ce qu'on a déjà : affichage immédiat, données fraîches ensuite
    await refreshCodeCards();
  } else if (active === "decoupages") {
    await drawTicketTree();
  } else if (active === "produits") {
    await drawRecentProducts(state.params.projet || "");
  }
  document.querySelectorAll("#main > .card tr[data-href], #main > div > .card tr[data-href]").forEach((tr) => tr.addEventListener("click", () => (location.hash = tr.dataset.href)));
}

// ------------------------------------------------------------------ derniers éléments produits (récap médias + livrables)

const RP_TYPE_LABEL = { image: "Image", video: "Vidéo", glb: "3D · GLB", audio: "Audio", livraison: "Livraison globale", projet: "Projet récupérable" };
const fmtOctets = (n) => {
  const v = Number(n) || 0;
  if (v >= 1e9) return `${(v / 1e9).toFixed(1).replace(".", ",")} Go`;
  if (v >= 1e6) return `${(v / 1e6).toFixed(1).replace(".", ",")} Mo`;
  if (v >= 1e3) return `${Math.round(v / 1e3)} Ko`;
  return `${v} o`;
};

function rpMediaCard(m) {
  const label = RP_TYPE_LABEL[m.type] || m.type;
  let preview;
  if (m.type === "image") preview = `<a class="rp-media-link" href="${esc(m.url)}" target="_blank" rel="noopener" title="Ouvrir ${esc(m.short_name)}"><img src="${esc(m.url)}" alt="${esc(m.ticket_title)} — ${esc(m.short_name)}" loading="lazy" decoding="async"></a>`;
  else if (m.type === "video") preview = `<video src="${esc(m.url)}" controls preload="metadata" playsinline title="${esc(m.short_name)}"></video>`;
  else if (m.type === "audio") preview = `<audio src="${esc(m.url)}" controls preload="metadata"></audio>`;
  else if (m.type === "glb") preview = `<div class="rp-glbbox"><a class="rp-media-link rp-placeholder" href="${esc(m.url)}" target="_blank" rel="noopener" title="Ouvrir ${esc(m.short_name)}"><span class="rp-glb-icon" aria-hidden="true">◈</span><b>GLB</b><span class="small off">${esc(m.short_name)}</span></a><button type="button" class="rp-glb-view" data-glb-url="${esc(m.url)}" data-glb-title="${esc(m.ticket_title)} — ${esc(m.short_name)}" title="Voir ce modèle 3D sans le télécharger">▶ Voir en 3D</button></div>`;
  return `<article class="rp-card">
    <div class="rp-media">${preview}<span class="rp-type rp-type-${esc(m.type)}">${esc(label)}</span></div>
    <div class="rp-body">
      <a class="rp-title" href="#/tickets/${esc(m.ticket_id)}" title="${esc(m.ticket_title)}">${esc(m.ticket_title)}</a>
      <div class="rp-meta"><span class="rp-project">${esc(m.project_name)}</span><span>·</span><span>${when(m.created_at)}</span></div>
      <div class="rp-file"><span class="rp-filename" title="${esc(m.name)}">${esc(m.name)}</span><span class="small off">${fmtOctets(m.size_bytes)}</span><a class="small" href="${esc(m.url)}" target="_blank" rel="noopener" title="Ouvrir le fichier">Ouvrir →</a></div>
    </div></article>`;
}

function rpDeliveryRow(x) {
  const label = x.type === "projet" ? "Projet récupérable" : "Livraison globale";
  return `<div class="rp-delivery">
    <span class="rp-zip rp-zip-${esc(x.type)}">${x.type === "projet" ? "PROJET" : "ZIP"}</span>
    <div class="rp-delivery-main"><a href="${esc(x.url)}" target="_blank" rel="noopener"><b>${label}</b> <span class="off">· ${esc(x.short_name)}</span></a><span class="small off">${esc(x.ticket_title)} · ${esc(x.project_name)} · ${when(x.created_at)} · ${fmtOctets(x.size_bytes)}</span></div>
    <a href="#/tickets/${esc(x.ticket_id)}" class="small rp-ticket-link">Ticket →</a>
    <a href="${esc(x.url)}" target="_blank" rel="noopener" class="button small primary">Ouvrir</a>
  </div>`;
}

// 26/12 : « Temps de génération » (GET /api/timing) : médiane / p90 / max par étape et par ticket, avec la version d'usine.
const fmtSec = (x) => (x == null ? "—" : x < 90 ? `${Math.round(x)} s` : x < 5400 ? `${Math.round(x / 60)} min` : `${(x / 3600).toFixed(1)} h`);
async function drawTiming() {
  const host = $("#timing-panel"); if (!host) return;
  host.innerHTML = `<div class="card empty"><span class="spin"></span> Calcul des temps de génération…</div>`;
  let d;
  try { d = await api("/api/timing?since=" + encodeURIComponent(new Date(Date.now() - 14 * 864e5).toISOString().slice(0, 10))); }
  catch (e) { if (isStale(e)) return; host.innerHTML = `<div class="card empty">Temps de génération indisponibles : ${esc(String(e.message || e))}</div>`; return; }
  const stageRows = (d.by_stage || []).map((r) => `<tr><td>${esc(r.label)}</td><td>${r.n}</td><td>${fmtSec(r.median)}</td><td>${fmtSec(r.mean)}</td><td>${fmtSec(r.p90)}</td><td>${fmtSec(r.max)}</td></tr>`).join("");
  const tk = (d.by_ticket || []).slice(0, 15).map((t) => `<tr><td><a href="#/tickets/${esc(t.ticket)}">${esc((t.title || t.ticket).slice(0, 60))}</a></td><td>${fmtSec(t.compute_s)}</td><td>${fmtSec(t.wall_s)}</td><td>${fmtSec(t.wait_s)}</td><td>${fmtSec(t.first_plan_s)}</td><td>${fmtSec(t.four_views_s)}</td><td>${fmtSec(t.to_3d_s)}</td><td class="small">${esc((t.versions || []).slice(-1)[0] || "")}</td></tr>`).join("");
  host.innerHTML = `<div class="card"><h2>Temps de génération <span class="small muted">(14 derniers jours · ${d.n_runs} calculs réussis · ${d.n_tickets} tickets · versions ${esc((d.versions || [])[0] || "?")} → ${esc((d.versions || []).slice(-1)[0] || "?")})</span></h2>
    <table><thead><tr><th>Étape</th><th>n</th><th>médiane</th><th>moyenne</th><th>p90</th><th>max</th></tr></thead><tbody>${stageRows || `<tr><td colspan="6" class="muted">Aucun calcul réussi sur la période.</td></tr>`}</tbody></table>
    <h3 style="margin-top:14px">Par ticket <span class="small muted">(calcul cumulé · durée murale · attente · jusqu'au plan · aux 4 vues · à la 3D · version)</span></h3>
    <table><thead><tr><th>Ticket</th><th>Calcul</th><th>Mur</th><th>Attente</th><th>1er plan</th><th>4 vues</th><th>3D</th><th>Version</th></tr></thead><tbody>${tk}</tbody></table></div>`;
}

async function drawRecentProducts(project = "") {
  const host = $("#recent-products"); if (!host) return;
  let d;
  try {
    d = await api(`/api/recent-products?limit=36${project ? `&project=${encodeURIComponent(project)}` : ""}`);
  } catch (e) {
    if (isStale(e)) return;
    host.innerHTML = `<div class="card empty">Impossible de lire les derniers produits : ${esc(String(e.message || e))} <button type="button" class="ghost" id="rp-retry">Réessayer</button></div>`;
    $("#rp-retry")?.addEventListener("click", () => drawRecentProducts(project));
    return;
  }
  const counts = d.counts || {};
  const projects = d.projects || [];
  const total = projects.reduce((s, p) => s + Number(p.count || 0), 0);
  const mediaN = counts.media_total ?? (d.media || []).length;
  const delN = counts.deliverables_total ?? (d.deliverables || []).length;
  const options = `<option value="">Tous les projets (${total})</option>${projects.map((p) => `<option value="${esc(p.id)}"${project === p.id ? " selected" : ""}>${esc(p.name)} (${p.count})</option>`).join("")}`;
  const mediaShown = (d.media || []).length;
  const mediaNote = mediaShown < mediaN ? `${mediaShown} affichés sur ${mediaN} — les plus récents` : `${mediaShown} média${mediaShown > 1 ? "s" : ""}`;
  const delShown = (d.deliverables || []).length;
  host.innerHTML = `<div class="card rp-head">
      <div class="spread rp-head-top"><div><div class="eyebrow">SORTIE D’USINE</div><h2>Derniers éléments produits</h2><p class="small muted" style="margin:4px 0 0;max-width:68ch">Le dernier fichier de chaque nom dans chaque ticket : images, vidéos, modèles 3D et livrables globaux. Les inputs, le code et les rapports sont masqués.</p></div>
        <div class="rp-stats"><span class="rp-stat"><b>${mediaN}</b><span>médias</span></span><span class="rp-stat"><b>${delN}</b><span>livrables</span></span></div></div>
      <div class="rp-tools"><label class="small off" for="rp-project">Projet</label><select id="rp-project" aria-label="Filtrer les derniers produits par projet">${options}</select><span class="small off">${project ? "Filtre actif sur un projet." : "Tous les projets sont visibles pour l’instant."}</span><button type="button" class="ghost small" id="rp-refresh" style="margin-left:auto">Actualiser</button></div>
    </div>
    <section class="rp-section" aria-label="Livrables globaux">
      <div class="spread rp-section-head"><h2>Livrables globaux</h2><span class="small off">${delShown < delN ? `${delShown} des ${delN} livrables — les plus récents` : `${delShown} livrable${delShown > 1 ? "s" : ""}`}</span></div>
      ${d.deliverables?.length ? `<div class="rp-deliveries">${d.deliverables.map(rpDeliveryRow).join("")}</div>` : `<div class="card empty">Aucun livrable global pour ce filtre.</div>`}
    </section>
    <section class="rp-section" aria-label="Derniers médias">
      <div class="spread rp-section-head"><h2>Derniers médias</h2><span class="small off">${mediaNote}</span></div>
      ${d.media?.length ? `<div class="rp-grid">${d.media.map(rpMediaCard).join("")}</div>` : `<div class="card empty">Aucun média pour ce filtre.</div>`}
    </section>`;
  $("#rp-project")?.addEventListener("change", (e) => {
    location.hash = hashOf("/tickets", { tab: "produits", projet: e.target.value });
  });
  $("#rp-refresh")?.addEventListener("click", (e) => { e.currentTarget.disabled = true; drawRecentProducts(project); });
}

// 15/12: tree of split requests (spec section 7): a parent with its children, "7/11 done", the cause of a blocked child
function treeNode(n, level) {
  const kids = n.children || [];
  const head = `<div class="tree-row" style="padding-left:${level * 22}px">
    <a href="#/tickets/${esc(n.id)}">${esc(n.title)}</a> ${pill(n.status)}
    ${n.progress ? `<span class="tree-progress">${esc(n.progress)}</span>` : ""}
    ${n.cause ? `<span class="small off" title="${esc(n.cause)}">${esc(n.cause.slice(0, 110))}</span>` : ""}
  </div>`;
  return head + kids.map((k) => treeNode(k, level + 1)).join("");
}
async function drawTicketTree() {
  const host = $("#ticket-tree");
  if (!host) return;
  const roots = (await api("/api/tickets/tree?resume=1")).filter((n) => (n.children || []).length);
  host.innerHTML = roots.length
    ? `<div class="card"><b>Demandes découpées</b><div class="small muted" style="margin:4px 0 8px">Un ticket parent est terminé quand tous ses sous-tickets le sont.</div>${roots.filter((n) => !["done", "cancelled"].includes(n.status)).map((n) => treeNode(n, 0)).join("")}
      <details class="fold" data-key="old-trees" ${OPEN_DETAILS.has("old-trees") ? "open" : ""}><summary class="small">Archives (${roots.filter((n) => ["done", "cancelled"].includes(n.status)).length})</summary>${roots.filter((n) => ["done", "cancelled"].includes(n.status)).map((n) => treeNode(n, 0)).join("")}</details></div>`
    : "";
}

// 14/12: priority from the list, 0 = very high (before everything), 9 = low; for the platform tickets and the code tickets
const prioSel = (key, v) => `<select class="prio-sel" style="width:auto;min-width:0;padding:2px 4px" data-prio="${key}" title="Priorité : 0 = très haute, 9 = basse">${[0, 1, 2, 3, 4, 5, 6, 7, 8, 9].map((p) => `<option value="${p}"${Number(v ?? 5) === p ? " selected" : ""}>${p}${p === 0 ? " (très haute)" : p === 9 ? " (basse)" : ""}</option>`).join("")}</select>`;
document.addEventListener("click", (e) => { if (e.target.closest(".prio-sel")) e.stopPropagation(); }, true);
document.addEventListener("change", async (e) => {
  const s = e.target.closest(".prio-sel");
  if (!s) return;
  const [kind, p, id] = s.dataset.prio.split("|");
  const v = Number(s.value);
  s.disabled = true;
  try {
    if (kind === "plat") await api(`/api/tickets/${encodeURIComponent(id)}`, { action: "priority", value: v });
    else await api(`/api/code/${encodeURIComponent(p)}/tickets/${encodeURIComponent(id)}`, { action: "priorite", value: v, by: "the owner" });
    toast(`${id} : priorité ${v}${v === 0 ? " (très haute)" : ""}`);
    if (kind === "code") await refreshCodeCards();
  } catch { /* api() already showed the error */ } finally { s.disabled = false; }
});
// 14/12: filters of the « Demandes et tickets » page (project, text, epic), kept while the page refreshes
function codeQ() { return (state.codeQ = state.codeQ || { projet: "", texte: "", epopee: "" }); }
function matchText(hay, texte) {
  const words = String(texte || "").toLowerCase().split(/\s+/).filter(Boolean);
  return words.every((w) => hay.includes(w));
}
function filterPlatformRows() {
  const q = codeQ();
  document.querySelectorAll("tr[data-qt]").forEach((tr) => {
    const ok = (!q.projet || tr.dataset.qp === q.projet) && matchText(tr.dataset.qt, q.texte);
    tr.style.display = ok || (!q.projet && !q.texte) ? "" : "none";
  });
}


// ------------------------------------------------------------------ plain French for engine reasons
const go = (mb) => `${(Number(mb) / 1000).toLocaleString("fr-FR", { maximumFractionDigits: 1 })} Go`;
const FR = [
  [/(\S+): needs (\d+) MB VRAM, machine has 0\b/g, (_, c, n) => `${c} demande ${go(n)} de mémoire vidéo, et aucune carte graphique n'est détectée (réglage gpu_vram_mb)`],
  [/(\S+): needs (\d+) MB VRAM, machine has (\d+)/g, (_, c, n, m) => `${c} demande ${go(n)} de mémoire vidéo, la machine en déclare ${go(m)}`],
  [/needs (\d+) MB of VRAM, machine has (\d+) MB/g, (_, n, m) => `demande ${go(n)} de mémoire vidéo, la machine en déclare ${go(m)}`],
  [/needs (\d+) MB of VRAM, (-?\d+) MB free/g, (_, n, f) => `attend ${go(n)} de mémoire vidéo libre (${go(Math.max(0, f))} libres)`],
  [/no available component for (\S+)/g, (_, c) => `aucun composant disponible pour ${c}`],
  [/every capable component already failed \((\d+)\)/g, (_, n) => `tous les composants capables ont échoué (${n})`],
  [/already failed on this task/g, () => "a déjà échoué sur cette tâche"],
  [/: disabled/g, () => " : désactivé"],
  [/all (\d+) CPU slots busy/g, () => "tous les emplacements de calcul sont occupés"],
  [/\bollama in use/g, () => "le modèle local est occupé par une autre tâche"],
  [/attempt (\d+) failed on (\S+); will retry/g, (_, n, c) => `essai ${n} raté sur ${c}, nouvel essai`],
  [/dependency '([^']+)' is failed/g, (_, t) => `l'étape « ${t} » a échoué`],
  [/dependencies satisfied|no dependency/g, () => "prête à démarrer"],
  [/^done by (\S+)/g, (_, c) => `faite par ${c}`],
  [/; last error: /g, () => " ; dernière erreur : "],
  [/file not found: None/g, () => "aucun fichier reçu"],
  [/file not found/g, () => "fichier introuvable"],
  [/(\d+)\/(\d+) successes on \S+/g, (_, a, b) => `${a} réussite(s) sur ${b} essai(s)`],
  [/no history on \S+, declared quality ([\d.]+)/g, (_, q) => `jamais utilisé ici, qualité annoncée ${Number(q).toLocaleString("fr-FR")}`],
  [/requested for this task; /g, () => "demandé pour cette tâche ; "],
  [/\(best of (\d+); next: (\S+)\)/g, (_, n, c) => `(meilleur des ${n}, suivant : ${c})`],
  [/\(only candidate\)/g, () => "(seul candidat)"],
  [/yielding the GPU: /g, () => "laisse la carte graphique au Studio : "],
  [/PAUSE file present: finishing current work, taking nothing new/g, () => "pause demandée (fichier PAUSE) : je finis ce qui tourne et je ne prends rien de nouveau"],
  [/PAUSE file removed: work resumes/g, () => "pause levée : le travail reprend"],
  [/the Studio is generating \(ComfyUI queue busy\)|le Studio génère \(file ComfyUI occupée\)/g, () => "le Studio génère (file ComfyUI occupée)"],
  [/ollama did not answer within (\d+) s/g, (_, n) => `le modèle n'a pas répondu en ${n} s`],
  [/timeout after (\d+)s: process tree killed/g, (_, n) => `délai de ${n} s dépassé : programme arrêté avec tous ses sous-processus`],
];
const fr = (text) => FR.reduce((t, [re, f]) => t.replace(re, f), String(text ?? ""));
const ago = (iso) => (iso ? dur((Date.now() - new Date(iso)) / 1000) : "");

// Agent attribué à une tâche et récompense : valeurs lues telles quelles dans la réponse du backend.
const TASK_PLANNED_STATES = ["pending", "ready", "waiting_decision"];
function taskAgentData(d, x) {
  return (d.task_agents || {})[x.id] || null;
}
function taskAgentIdentity(a) {
  if (!a) return "";
  if (a.agent_name && a.agent_role) return `${a.agent_name} — ${a.agent_role}`;
  return a.agent_name || a.agent_title || a.agent_id || "";
}
function taskAgentMissing(a) {
  return Boolean(a && !a.agent_id && a.expert_profile_missing);
}
function taskAgentAttribution(a) {
  if (!a) return "";
  return a.attribution === "explicite" ? "attribution explicite"
    : a.attribution === "par_capacite" ? "attribution par capacité"
      : a.attribution === "par_domaine" ? "attribution par domaine d'expertise" : "";
}
function taskAgentAvatar(a, size = 20) {
  const displayName = a.agent_name || a.agent_title || a.agent_id;
  if (typeof crewAvatar === "function") {
    try {
      return crewAvatar({
        agent_id: a.agent_id, name: displayName,
        role: a.agent_role || a.agent_title || "", profession_id: a.profession_id || "",
        specialties: [], level: { number: 1 }, mastered_skills: 0,
      }, size);
    } catch { /* pastille d'initiales en repli */ }
  }
  const initials = String(displayName || "?").split(/\s+/).filter(Boolean).slice(0, 2)
    .map((word) => Array.from(word)[0] || "").join("").toUpperCase() || "?";
  return `<span class="task-agent-initials" aria-hidden="true">${esc(initials)}</span>`;
}
function taskRewardTitle(reward) {
  return ((reward && reward.terms) || []).map((term) => `${term.label} : ${term.points} XP — ${term.fact}`).join("\n");
}
function taskAgentLink(d, x, size = 20) {
  const a = taskAgentData(d, x);
  if (!a || !a.agent_id) return "";
  const name = taskAgentIdentity(a) || a.agent_id;
  const attribution = taskAgentAttribution(a) || "sans agent";
  return `<a class="task-agent-link" href="#/agents/${encodeURIComponent(a.agent_id)}" title="${esc(`Agent ${name} (${a.agent_id}) — ${attribution}`)}" aria-label="${esc(`Voir la fiche de l'agent ${name}`)}">${taskAgentAvatar(a, size)}<span class="task-agent-name">${esc(name)}</span></a>`;
}
function taskAgentRun(d, x) {
  const a = taskAgentData(d, x);
  if (!a) return "";
  if (a.agent_id) return taskAgentLink(d, x, 16);
  if (taskAgentMissing(a)) return `<span class="task-agent-name off">${esc(a.agent_role || "")} <span class="muted">(${esc(a.agent_note || "fiche d'expert à créer")})</span></span>`;
  return `<span class="task-agent-name off">aucun agent</span>`;
}
function taskAgentHtml(d, x) {
  const a = taskAgentData(d, x);
  if (!a) return "";
  const link = taskAgentLink(d, x, 20);
  if (TASK_PLANNED_STATES.includes(a.status)) {
    return `<div class="task-assignee task-assignee-planned">${a.agent_id ? `<span class="task-agent-planned">agent prévu :</span>${link}` : taskAgentMissing(a) ? `<span class="task-agent-planned">expert prévu :</span>${taskAgentRun(d, x)}` : `<span class="task-agent-planned">aucun agent prévu</span>`}</div>`;
  }
  let tail = "";
  if (a.status === "succeeded") {
    if (a.reward) {
      const detail = taskRewardTitle(a.reward);
      tail = `<span class="xp-badge" title="${esc(detail)}" aria-label="${esc(`Récompense de la tâche : +${a.xp} XP. ${detail.replace(/\n/g, " ; ")}`)}">+${esc(a.xp)} XP</span>`;
    } else {
      const reason = String(a.reason || "").trim() || "aucun validateur observé";
      const cleanReason = reason.replace(/^non validée\s*:\s*/i, "");
      const shown = `non validée : pas de récompense · ${cleanReason}`;
      tail = `<span class="task-agent-reason" title="${esc(shown)}">${esc(shown)}</span>`;
    }
  } else if (a.status !== "running") {
    tail = `<span class="task-agent-reason" title="${esc(a.reason || "")}">sans récompense${a.reason ? ` · ${esc(a.reason)}` : ""}</span>`;
  }
  return `<div class="task-assignee">${a.agent_id ? `<span class="task-agent-label">agent :</span>${link}` : taskAgentMissing(a) ? `<span class="task-agent-label">expert :</span>${taskAgentRun(d, x)}` : `<span class="task-agent-name off">aucun agent</span>`}${tail}</div>`;
}
function missionRewardHtml(d) {
  const bonusEntries = Object.entries(d.bonus_by_agent || {});
  if (!bonusEntries.length) return "";
  const bonus = bonusEntries[0][1]?.points ?? 0;
  const participants = d.participants || [];
  return `<div class="card mission-reward" role="status" aria-label="Récompense de la mission">
    <b>Mission réussie : +${esc(bonus)} XP de bonus pour chaque agent participant</b>
    ${participants.length ? `<ul class="mission-participants">${participants.map((p) => {
      const name = p.agent_name && p.agent_role ? `${p.agent_name} — ${p.agent_role}` : (p.agent_title || p.agent_id);
      const detail = `Tâches : ${p.task_xp_total} XP · bonus de mission : ${p.mission_bonus} XP · total : ${p.total} XP`;
      return `<li><a class="task-agent-link" href="#/agents/${encodeURIComponent(p.agent_id)}" title="${esc(`Agent ${name} (${p.agent_id}) — ${detail}`)}" aria-label="${esc(`Voir la fiche de l'agent ${name}`)}">${esc(name)}</a> <span class="xp-total" title="${esc(detail)}">${esc(p.total)} XP</span></li>`;
    }).join("")}</ul>` : ""}
  </div>`;
}

// Where each task stands, in one human phrase (used by the banner, the nodes and the steps).
function taskState(x, d, runsByTask) {
  const runs = runsByTask[x.id] || [], last = runs.slice(-1)[0];
  const title = (id) => titreFr(d.tasks.find((t) => t.id === id)?.title || id);
  const arts = d.artifacts.filter((a) => a.task_id === x.id);
  switch (x.status) {
    case "running": {
      const p = (d.executions || []).find((e) => e.task_id === x.id)?.progress;
      const at = p?.total ? ` · ${p.done ?? 0} sur ${p.total}${p.step ? ` (${p.step})` : ""}` : "";
      const a = taskAgentData(d, x);
      const comp = last?.component_id || "?";
      const known = a && a.agent_id && a.agent_name ? taskAgentIdentity(a) : "";
      const who = known ? `${known} (${comp})` : comp;
      return { kind: "run", short: `en cours · ${who}${at}`, long: `en cours chez ${known ? who : last?.component_id || "?"} depuis ${ago(last?.started_at)}${at}` };
    }
    case "succeeded": {
      const failed = runs.filter((r) => r.status === "failed");
      return { kind: "ok", short: `${last?.component_id || ""}${arts.length ? ` · ${arts.length} production${arts.length > 1 ? "s" : ""}` : ""}`,
        long: `faite par ${last?.component_id || "?"}${failed.length ? ` après ${failed.length} essai(s) raté(s) (${failed.map((r) => `${r.component_id} : ${fr(r.error).slice(0, 120)}`).join(" ; ")})` : ""}` };
    }
    case "failed": return { kind: "err", short: "échec", long: `échec : ${fr(x.status_reason)}` };
    case "blocked": return { kind: "err", short: "bloquée", long: `bloquée : ${fr(x.status_reason)}` };
    case "cancelled": return String(x.status_reason || "").startsWith("replaced by a new plan")
      ? { kind: "off", short: "remplacée", long: "abandonnée avec l'ancien plan : une étape a échoué, l'usine refait un plan" }
      : { kind: "off", short: "annulée", long: "annulée" };
    case "waiting_decision": return { kind: "ask", short: "attend ta réponse", long: "attend ta réponse (voir la question en haut)" };
    case "ready": {
      const w = d.waiting?.[x.id];
      if (!w) return { kind: "next", short: "va démarrer", long: "va démarrer" };
      const why = fr(w);
      const busy = /in use|occup|busy|en cours|file/i.test(w);
      return busy
        ? { kind: "wait", short: "en file d'attente", long: `en attente — la ressource est occupée par une autre étape : ${why}` }
        : { kind: "warn", short: "en attente", long: `en attente : ${why}` };
    }
    default: {
      const missing = x.depends_on.filter((id) => d.tasks.find((t) => t.id === id)?.status !== "succeeded");
      return { kind: "wait", short: missing.length ? `après ${missing.length} étape${missing.length > 1 ? "s" : ""}` : "en attente",
        long: missing.length ? `attend : ${missing.map((id) => `« ${title(id)} »`).join(", ")}` : "en attente" };
    }
  }
}
const STATE_PILL = { run: "running", ok: "succeeded", err: "failed", off: "cancelled", ask: "waiting_decision", warn: "blocked", next: "ready", wait: "pending" };
const STATE_LABEL = { run: "en cours", ok: "faite", err: "échec", off: "annulée", ask: "ta réponse", warn: "bloquée", next: "va démarrer", wait: "en attente" };
const statePill = (st) => `<span class="pill s-${STATE_PILL[st.kind]}">${st.short === "remplacée" ? "remplacée" : STATE_LABEL[st.kind]}</span>`;

// ------------------------------------------------------------------ avancement et charge GPU d'une étape
function taskExecution(d, x) {
  return (d.executions || []).find((e) => e.task_id === x.id) || null;
}

// Le serveur fournit `eta_s` et `percent` : compteur natif du composant, sinon moyenne observée
// pour ce composant et cette compétence. C'est une estimation, d'où le « ≈ ».
function etaText(eta) {
  if (eta == null || !Number.isFinite(Number(eta))) return "";
  const s = Math.max(0, Number(eta));
  if (s <= 25) return "≈ bientôt";
  if (s < 60) return `≈ ${Math.max(30, Math.round(s / 5) * 5)} s restantes`;
  if (s < 3600) return `≈ ${Math.max(1, Math.round(s / 60))} min restantes`;
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return `≈ ${h} h ${String(m).padStart(2, "0")} restantes`;
}

// Barre d'avancement : seulement pour une étape en cours (les autres ont déjà leur pastille).
function taskProgress(d, x) {
  if (x.status !== "running") return null;
  const ex = taskExecution(d, x);
  if (!ex) return null;
  const eta = ex.eta_s != null && Number.isFinite(Number(ex.eta_s)) ? Number(ex.eta_s) : null;
  let pct = ex.percent != null && Number.isFinite(Number(ex.percent)) ? Number(ex.percent) : null;
  const runs = (d.runs || []).filter((r) => r.task_id === x.id).sort((a, b) => String(a.started_at).localeCompare(String(b.started_at)));
  const last = runs[runs.length - 1];
  const elapsed = last?.started_at ? Math.max(0, (Date.now() - new Date(last.started_at).getTime()) / 1000) : null;
  if (pct == null && eta != null && elapsed != null && elapsed + eta > 0) pct = Math.round((100 * elapsed) / (elapsed + eta));
  return { pct: pct == null ? null : Math.max(0, Math.min(100, pct)), eta };
}

function progressHtml(pr, cls = "node-prog") {
  if (!pr) return "";
  const known = pr.pct != null;
  const width = known ? pr.pct : 35;
  const eta = etaText(pr.eta);
  return `<div class="${cls}${known ? "" : " indet"}" role="progressbar" aria-valuemin="0" aria-valuemax="100"${known ? ` aria-valuenow="${Math.round(pr.pct)}"` : ""} title="${known ? `Avancement estimé à ${Math.round(pr.pct)} %${eta ? ` · ${esc(eta)}` : ""}` : "Avancement en cours d’estimation"}"><div class="prog-track"><i style="width:${width}%"></i></div>${eta ? `<span class="prog-eta">${esc(eta)}</span>` : ""}</div>`;
}

// Jauge verticale de gauche : part de la carte graphique réservée EN CE MOMENT par l'étape
// (resources.leases, holder = id de tâche), sinon part que son composant demande (manifeste).
function taskGpu(d, x) {
  const total = Number(d.resources?.gpu_vram_mb?.total || 0);
  if (!total) return null;
  const ex = taskExecution(d, x) || {};
  const need = Number(ex.gpu_vram_mb || 0);
  const lease = (d.resources?.leases || []).find((l) => l.holder === x.id && Number(l.gpu_vram_mb || 0) > 0);
  const live = lease ? Number(lease.gpu_vram_mb) : 0;
  const mb = live || need;
  if (!mb) return null;
  const pct = Math.max(2, Math.min(100, Math.round((100 * mb) / total)));
  const detail = live
    ? `CG : ${go(live)} réservés sur ${go(total)} (${pct} %) pour cette étape en cours`
    : `CG : ce composant demande ${go(need)} sur ${go(total)} (${pct} %) — aucune réservation en cours`;
  return { mb, total, pct, live: !!live, detail };
}

function gpuGaugeHtml(gpu) {
  if (!gpu) return "";
  return `<span class="node-gpu${gpu.live ? " live" : ""}" role="img" aria-label="${esc(gpu.detail)}" title="${esc(gpu.detail)}"><i style="height:${gpu.pct}%"></i></span>`;
}

function situation(d, runsByTask) {
  const t = d.ticket, states = d.tasks.map((x) => [x, taskState(x, d, runsByTask)]);
  const of = (k) => states.filter(([, s]) => s.kind === k);
  const live = d.tasks.filter((x) => !x.superseded);
  const done = live.filter((x) => x.status === "succeeded").length, total = live.length;
  const asks = d.decisions.filter((x) => x.status === "open");
  const stuck = [...of("warn"), ...of("err")];
  let head, tone;
  const oc = d.outcome || {};
  if (t.status === "done") {
    const why = oc.outcome_reason ? ` (${oc.outcome_reason})` : "";
    if (oc.outcome === "succeeded") [head, tone] = ["Production réussie : livrable vérifié, critères prouvés.", "ok"];
    else if (oc.outcome === "verified") [head, tone] = [`Terminé, mais la réussite n'est pas démontrée${why}.`, "warn"];
    else if (oc.outcome === "produced") [head, tone] = [`Terminé : livrable produit, non vérifié${why}.`, "warn"];
    else if (oc.outcome === "executed") [head, tone] = [`Exécution terminée, aucun livrable${why}.`, "warn"];
    else if (oc.outcome === "failed") [head, tone] = [`Production échouée${why}.`, "err"];
    else [head, tone] = ["Terminé.", "ok"];
  }
  else if (t.status === "failed") [head, tone] = ["Arrêté : une étape ne peut plus avancer.", "err"];
  else if (t.status === "cancelled") [head, tone] = ["Annulé.", "off"];
  else if (t.status === "paused") [head, tone] = ["En pause.", "warn"];
  else if (asks.length) [head, tone] = ["J'ai besoin de ta réponse pour continuer.", "warn"];
  else if (of("run").length) [head, tone] = ["Ça avance.", "run"];
  else if (stuck.length) [head, tone] = ["Bloqué : rien ne peut démarrer.", "err"];
  else if (!total) [head, tone] = ["Analyse de la demande…", "run"];
  else [head, tone] = ["En attente.", "wait"];
  const line = (label, items) => (items.length ? `<div class="sit-line"><span>${label}</span><div>${items.join("<br>")}</div></div>` : "");
  return `<div class="card situation tone-${tone}">
    <div class="spread"><div class="sit-head">${head}</div><div class="small muted">${done} / ${total} étapes faites</div></div>
    <div class="bar"><i style="width:${total ? (100 * done) / total : 0}%"></i></div>
    ${line("Maintenant", of("run").map(([x, s]) => `<div class="sit-run"><div class="spread"><span><b>${esc(titreFr(x.title))}</b> : ${esc(s.long)}</span><a class="small" href="${esc(hashOf(`/tickets/${encodeURIComponent(d.ticket.id)}`, { vue: "plan", task: x.id }))}">Voir l’étape →</a></div>${progressHtml(taskProgress(d, x), "sit-prog")}</div>`))}
    ${line("Ta réponse", asks.map((q) => `<b>${esc(q.question)}</b>`))}
    ${line("Problème", stuck.map(([x, s]) => `<b>${esc(titreFr(x.title))}</b> : ${esc(s.long)}`))}
    ${line("Ensuite", [...of("next"), ...of("wait")].slice(0, 3).map(([x, s]) => `<b>${esc(titreFr(x.title))}</b> <span class="muted">(${esc(s.long)})</span>`))}
  </div>`;
}

// Diagnostic lisible d'un échec : dernière étape en échec, cause traduite, tentatives, ce qui a
// lâché avant et comparaison des essais quand l'usine en a fait une.
function failureReasonShort(raw) {
  const rawStr = String(raw || "");
  let s = fr(rawStr).replace(/\s+/g, " ").trim();
  const m = s.match(/(?:last error|dernière erreur)\s*:\s*(.+)$/i);
  if (m) s = m[1].trim();
  s = s.replace(/^échec\s*:\s*/i, "").trim();
  if (/^out of time in ComfyUI/i.test(s)) return "délai dépassé dans ComfyUI";
  if (/^replaced by a new plan/i.test(s)) return "remplacée par un nouveau plan";
  if (/^delivery blocked/i.test(s)) {
    const files = ((s.match(/quality control:\s*(.*?)(?:\s+(?:Run|Inspection)\b|$)/i) || [])[1] || "").trim().replace(/\.$/, "");
    const inspected = /=inspected\b/i.test(files);
    const what = inspected
      ? "contrôle qualité effectué mais non accepté — corriger les défauts signalés, puis relancer la livraison"
      : "contrôle qualité manquant — le contrôle technique, fonctionnel ou visuel n’a pas été fait avant le packaging";
    return `livraison bloquée : ${what}${files ? ` (${files.replace(/=uninspected/gi, " = non inspecté")})` : ""}`.slice(0, 240);
  }
  return s.length > 240 ? `${s.slice(0, 240).trim()}…` : s;
}

function taskFailureItems(live, runsByTask) {
  return live
    .filter((x) => x.status === "failed" || x.status === "blocked" || /\(failed:|last error/i.test(x.status_reason || ""))
    .map((x) => {
      const runs = runsByTask[x.id] || [];
      const last = [...runs].reverse().find((r) => r.status === "failed" || r.status === "interrupted") || runs.slice(-1)[0];
      const raw = /last error\s*:/i.test(x.status_reason || "") ? x.status_reason : ((last && last.error) || x.status_reason || "");
      return { x, last, reason: failureReasonShort(raw), at: x.updated_at || last?.ended_at || x.created_at };
    })
    .sort((a, b) => String(b.at || "").localeCompare(String(a.at || "")));
}

function failureDiagnosis(d, live, runsByTask, whyData) {
  const t = d.ticket;
  const items = taskFailureItems(live, runsByTask);
  if (!items.length) return "";
  // 23/12 (Combat Épique): the page said « Pourquoi c’est arrêté » while a media.video task was still running and the
  // ticket was advancing. Old failed tasks stay in a live plan (a retried delivery, a replaced step): they only explain
  // a stop once nothing can advance. A running/ready/pending task means the factory has NOT stopped.
  const advancing = live.some((x) => ["running", "ready", "pending", "waiting_decision"].includes(x.status));
  const stopped = t.status === "failed" || (t.status === "active" && !advancing);
  if (!stopped) return "";
  const primary = items.find((it) => it.x.status === "failed" || it.x.status === "blocked") || items[0];
  const others = items.filter((it) => it.x.id !== primary.x.id).slice(0, 4);
  const attempt = whyData?.attempt_comparison;
  const reason = primary.reason || "raison non communiquée par le composant";
  const lastRun = primary.last;
  const moment = lastRun?.ended_at || lastRun?.started_at || primary.x.created_at;
  const duration = lastRun?.metrics?.duration_s;
  const wordStatus = { failed: "en échec", cancelled: "annulée", blocked: "bloquée", interrupted: "interrompue" };
  return `<div class="card failure-card" role="region" aria-label="Pourquoi la demande est arrêtée">
    <div class="spread failure-head"><div><div class="eyebrow">DIAGNOSTIC DE L’ÉCHEC</div><h2>Pourquoi c’est arrêté</h2></div><span class="pill s-failed">échec</span></div>
    <p class="failure-lead">La dernière étape en échec est <b>${esc(titreFr(primary.x.title))}</b> : <b>${esc(reason)}</b>.</p>
    <div class="failure-facts">
      <div><span class="off">Étape</span><b>${esc(titreFr(primary.x.title))}</b> <code>${esc(primary.x.capability)}</code></div>
      <div><span class="off">Tentatives</span><b>${esc(primary.x.attempts)} / ${esc(primary.x.max_attempts)}</b>${lastRun?.component_id ? ` · dernier essai : <b>${esc(lastRun.component_id)}</b>` : ""}</div>
      <div><span class="off">Quand</span><b>${esc(when(moment))}</b>${duration != null ? ` · durée ${esc(dur(duration))}` : ""}</div>
      ${(primary.x.excluded_components || []).length ? `<div><span class="off">Composant(s) écarté(s)</span><b>${esc(primary.x.excluded_components.join(", "))}</b></div>` : ""}
    </div>
    ${others.length ? `<div class="failure-prior"><span class="off">Ce qui a lâché avant</span><ul>${others.map((it) => `<li><b>${esc(titreFr(it.x.title))}</b> <span class="small off">(${esc(wordStatus[it.x.status] || it.x.status)})</span> : ${esc(it.reason || "—")}</li>`).join("")}</ul></div>` : ""}
    ${attempt ? `<div class="failure-context"><span class="off">Comparaison des essais</span>${esc(String(attempt.why || ""))}${attempt.verdict ? ` <span class="small off">(verdict : ${esc(String(attempt.verdict))}${attempt.retry?.outcome ? `, 2e essai ${attempt.retry.outcome === "failed" ? "échoué" : esc(String(attempt.retry.outcome))}` : ""})</span>` : ""}</div>` : ""}
    <div class="failure-actions"><a class="button primary small" href="${esc(hashOf(`/tickets/${encodeURIComponent(t.id)}`, { vue: "plan", task: primary.x.id }))}">Voir l’étape en échec →</a><a class="small" href="#/models">Changer de modèle →</a><span class="small off">ou utilise « ▶ Reprendre maintenant » en haut pour relancer.</span></div>
  </div>`;
}

// The story of the ticket, one line per step, with who did it, why it was chosen, what it produced.
function steps(d, runsByTask) {
  const order = [...d.tasks].sort((a, b) => a.wave - b.wave || a.created_at.localeCompare(b.created_at));
  const facts = d.events.filter((e) => ["decision.opened", "decision.answered", "run.failed", "message.posted"].includes(e.type)).slice(-12).reverse();
  return `<div class="card"><h3>Déroulé</h3><div class="steps">${order.map((x) => {
      const st = taskState(x, d, runsByTask), runs = runsByTask[x.id] || [], last = runs.slice(-1)[0];
      const arts = d.artifacts.filter((a) => a.task_id === x.id);
      return `<div class="step k-${st.kind}" data-task="${esc(x.id)}"><div class="spread"><b>${esc(titreFr(x.title))}</b>${statePill(st)}</div>
        <div class="small">${esc(st.long)}</div>
        ${taskAgentHtml(d, x)}
        ${progressHtml(taskProgress(d, x), "step-prog")}
        ${last && last.selection_reason ? `<div class="small muted">Choisi car : ${esc(fr(last.selection_reason))}</div>` : ""}
        ${arts.length ? `<div class="small muted">Produit : ${arts.map((a) => `<a href="/artifacts/${esc(a.id)}" target="_blank">${esc(a.name)}</a>`).join(", ")}</div>` : ""}</div>`;
    }).join("") || `<div class="empty">Le plan n'est pas encore fait.</div>`}</div>
    ${facts.length ? `<h3 style="margin-top:14px">Faits marquants</h3><div class="timeline">${facts.map((e) => `<div class="ev"><time>${time(e.ts)}</time><div>${say(e)}</div></div>`).join("")}</div>` : ""}
    ${d.ticket.status === "done" ? `<p class="small muted" style="margin:14px 0 0">Ce sujet est livré. Ce que tu demandes ici lance la version suivante, qui repart de cette livraison.</p>` : ""}
    <form id="ticket-msg" class="row" style="margin-top:14px"><input type="text" name="text" placeholder="${d.ticket.status === "done" ? "Ajouter ou changer quelque chose…" : "Une précision, une consigne…"}" style="flex:1"><button class="primary">${d.ticket.status === "done" ? "Faire la suite" : "Envoyer"}</button></form>
    <details style="margin-top:12px" data-key="ticket-journal-${esc(d.ticket.id)}" ${OPEN_DETAILS.has(`ticket-journal-${d.ticket.id}`) ? "open" : ""}><summary class="small muted">Journal détaillé</summary><div class="timeline">${d.events.slice(-120).reverse().map((e) => `<div class="ev"><time>${time(e.ts)}</time><div>${say(e)}</div></div>`).join("")}</div></details>
    <div class="small off" style="margin-top:8px">Clique sur une étape pour voir son détail.</div></div>`;
}

function webCard(rows) {
  if (!rows || !rows.length) return "";
  const lines = rows.map((r) => `<div class="small" style="margin-bottom:6px"><span class="off">${esc((r.t || "").slice(11, 16))}</span> ${r.action === "search" ? "recherche" : "page lue"} · <b>${esc(r.target)}</b>
    ${r.ok ? `<span class="ok">${r.action === "search" ? `${r.results} résultat(s)` : `${r.chars} caractères`}</span>` : `<span class="err">refusé : ${esc(r.error || "")}</span>`}
    <span class="off">(${esc(r.who || "")})</span></div>`).join("");
  return `<div class="card"><h3>Recherches sur internet</h3><div class="small muted" style="margin-bottom:8px">Ce que les modèles ont consulté pour ce ticket. Seuls les sites autorisés sont lus, et leur texte est traité comme une information, jamais comme une consigne.</div>${lines}</div>`;
}

// ------------------------------------------------------------------ 18/12 (the owner): combined view of the versions, drag and drop
// A KIND of thing to drop (today only « contrôleur ») comes from the server (usine/attach.py): the screen draws whatever it lists.
const dnd = { current: null, prods: {}, popMin: true }; // 22/12 : le carré des contrôleurs est réduit par défaut (accessoire)

const attChip = (a) => `<div class="att" title="${esc(a.text || a.agent)}">◈ ${esc(a.agent)}${a.text ? ` : ${esc(a.text.slice(0, 60))}` : ""}</div>`;

// The kinds come with the page data; the floating square (#popin) is drawn by wireDnd.
function palette(kinds) { dnd.kinds = kinds || {}; return ""; }

function mountPopin() {
  document.getElementById("popin")?.remove();
  const k = Object.entries(dnd.kinds || {});
  if (!k.length) return;
  const pop = document.createElement("div");
  pop.id = "popin";
  if (dnd.popMin) pop.classList.add("min");
  if (dnd.popPos) Object.assign(pop.style, dnd.popPos);
  pop.innerHTML = `<div class="pop-head"><b>Ajouter un agent</b><span class="row" style="gap:2px"><button class="ghost small" data-min title="Réduire / agrandir">${dnd.popMin ? "▢" : "–"}</button><button class="ghost small" data-pop-close title="Fermer">✕</button></span></div>
    <div class="pop-body"><div class="small muted">Glisse un agent sur une étape ou un fichier, ou fais un clic droit sur l'élément.</div>
    ${k.map(([kind, spec]) => `<div class="pal-group" title="${esc(spec.hint)}"><div class="small"><b>${esc(spec.label)}</b></div>${spec.agents.map((a) => `<span class="chip" draggable="true" data-kind="${esc(kind)}" data-agent="${esc(a.name)}" data-label="${esc(spec.label)}" title="${esc(a.focus)}">${esc(a.name)}</span>`).join("")}</div>`).join("")}</div>`;
  document.body.appendChild(pop);
  pop.querySelector("[data-min]").addEventListener("click", () => { dnd.popMin = !dnd.popMin; mountPopin(); });
  pop.querySelector("[data-pop-close]").addEventListener("click", () => pop.remove());
  pop.querySelectorAll(".chip[draggable]").forEach((c) => {
    c.addEventListener("dragstart", (e) => {
      dnd.current = { kind: c.dataset.kind, agent: c.dataset.agent, label: c.dataset.label };
      e.dataTransfer?.setData("text/plain", JSON.stringify(dnd.current));
      if (e.dataTransfer) e.dataTransfer.effectAllowed = "copy";
      document.body.classList.add("dragging");
    });
    c.addEventListener("dragend", () => { document.body.classList.remove("dragging"); setTimeout(() => { dnd.current = null; }, 300); });
  });
  // the square can be moved by its header
  pop.querySelector(".pop-head").addEventListener("pointerdown", (e) => {
    if (e.target.closest("button")) return;
    const r = pop.getBoundingClientRect(), dx = e.clientX - r.left, dy = e.clientY - r.top;
    const move = (m) => { dnd.popPos = { left: `${Math.max(0, Math.min(innerWidth - 80, m.clientX - dx))}px`, top: `${Math.max(0, Math.min(innerHeight - 40, m.clientY - dy))}px`, right: "auto" }; Object.assign(pop.style, dnd.popPos); };
    const up = () => { removeEventListener("pointermove", move); removeEventListener("pointerup", up); };
    addEventListener("pointermove", move); addEventListener("pointerup", up);
  });
}

document.addEventListener("click", (e) => {
  if (!e.target.closest(".js-agent-palette")) return;
  if (document.getElementById("popin")) document.getElementById("popin").remove();
  else mountPopin();
});

function ctxMenu(x, y, items) {
  document.getElementById("ctx")?.remove();
  const m = document.createElement("div");
  m.id = "ctx"; m.className = "ctx";
  m.innerHTML = items.map((it, i) => it === "-" ? `<hr>` : it.head ? `<div class="ctx-head">${esc(it.label)}${it.sub ? `<div class="small off">${esc(it.sub)}</div>` : ""}</div>` : `<button data-i="${i}" ${it.disabled ? "disabled" : ""} ${it.title ? `title="${esc(it.title)}"` : ""}>${esc(it.label)}${it.note ? `<span class="ctx-note">${esc(it.note)}</span>` : ""}</button>`).join("");
  document.body.appendChild(m);
  m.style.left = `${Math.min(x, innerWidth - m.offsetWidth - 6)}px`; m.style.top = `${Math.min(y, innerHeight - m.offsetHeight - 6)}px`;
  const close = () => { m.remove(); removeEventListener("click", close); removeEventListener("scroll", close, true); removeEventListener("keydown", esc_); };
  const esc_ = (e) => { if (e.key === "Escape") close(); };
  m.querySelectorAll("button:not([disabled])").forEach((b) => b.addEventListener("click", () => { const it = items[Number(b.dataset.i)]; close(); it.run(); }));
  setTimeout(() => { addEventListener("click", close); addEventListener("scroll", close, true); addEventListener("keydown", esc_); }, 0);
}

function dropDialog(label, agent, target) {
  return new Promise((resolve) => {
    const box = document.createElement("div");
    box.className = "overlay";
    box.innerHTML = `<form class="dialog card"><h3>${esc(label)} : ${esc(agent)}</h3><div class="small muted" style="margin-bottom:8px">Relié à « ${esc(target)} ». Il comprend qu'il doit s'en occuper dès que tu valides.</div>
      <textarea name="text" rows="3" placeholder="Consigne (ce qu'il doit contrôler, vérifier ou faire)" style="width:100%"></textarea>
      <div class="row" style="margin-top:10px"><button class="primary">Attacher</button><button type="button" class="ghost" data-x>Annuler</button></div></form>`;
    document.body.appendChild(box);
    const done = (v) => { box.remove(); resolve(v); };
    box.querySelector("[data-x]").addEventListener("click", () => done(null));
    box.addEventListener("click", (e) => { if (e.target === box) done(null); });
    box.querySelector("form").addEventListener("submit", (e) => { e.preventDefault(); done(new FormData(e.target).get("text") || ""); });
    box.querySelector("textarea").focus();
  });
}

// root: where the targets are; ticketOf(el): the ticket a target belongs to; after(): redraw
function wireDnd(root, ticketOf, after) {
  wireProds(root, ticketOf, after);
  const attachTo = async (n, what) => {
    const tid = ticketOf(n), isStep = !n.dataset.artifact;
    const target = (isStep ? n.querySelector(".title")?.textContent : n.dataset.name || n.getAttribute("title")) || "cet élément";
    const text = await dropDialog(what.label, what.agent, target);
    if (text === null) return;
    const made = await api(`/api/tickets/${tid}`, { action: "attach", kind: what.kind, agent: what.agent, text, ...(isStep ? { task: n.dataset.task } : { artifact: n.dataset.artifact }) });
    if (made.ticket && made.ticket !== tid) { toast(`${what.agent} attaché : la version suivante démarre`); location.hash = `#/versions/${made.ticket}`; }
    else { toast(`${what.agent} attaché : il s'en occupe`); after(); }
  };
  const agents = () => Object.entries(dnd.kinds || {}).flatMap(([kind, spec]) => spec.agents.map((a) => ({ label: `${spec.label} : ${a.name}`, kind, agent: a.name, klabel: spec.label })));
  root.querySelectorAll(".node[data-task], .thumb[data-artifact], .pth[data-artifact]").forEach((n) => {
    n.addEventListener("dragover", (e) => { if (!dnd.current) return; e.preventDefault(); n.classList.add("over"); });
    n.addEventListener("dragleave", () => n.classList.remove("over"));
    n.addEventListener("drop", (e) => {
      e.preventDefault(); e.stopPropagation(); n.classList.remove("over");
      const what = dnd.current; dnd.current = null;
      if (what) attachTo(n, what);
    });
    n.addEventListener("contextmenu", async (e) => {
      e.preventDefault(); e.stopPropagation();
      const isStep = !n.dataset.artifact, x = e.clientX, y = e.clientY;
      const controllers = () => ctxMenu(x, y, [{ head: true, label: "Ajouter un contrôleur", sub: "Il s'occupe de cet élément dès que tu valides" }, "-", ...agents().map((a) => ({ label: `◈ ${a.label}`, run: () => attachTo(n, { kind: a.kind, agent: a.agent, label: a.klabel }) }))]);
      if (!isStep) {
        ctxMenu(x, y, [
          { label: "✎ Commenter cette production", run: () => commentOn(ticketOf(n), { artifact: n.dataset.artifact, notes: (window.__notes || {})[n.dataset.artifact] }, after) },
          { label: "Ouvrir le fichier", run: () => window.open(n.href, "_blank") },
          "-",
          { label: "◈ Ajouter un contrôleur…", run: controllers },
        ]);
        return;
      }
      // 22/12 (the owner : « le menu contextuel ne sert pas à grand chose ») : what the step really does, then what can be done to it
      const sd = await softApi(`/api/tasks/${n.dataset.task}/detail`);
      const tid = ticketOf(n);
      const go = () => { if (!n.classList.contains("sel")) n.click(); };
      if (!sd) {
        ctxMenu(x, y, [{ label: "Voir le détail de l'étape", run: () => n.click() }, "-", { label: "◈ Ajouter un contrôleur…", run: controllers }]);
        return;
      }
      const t = sd.task, nw = sd.now, act = Object.fromEntries(sd.actions.map((a) => [a.id, a]));
      const since = nw.since ? sdSec((Date.now() - new Date(nw.since).getTime()) / 1000) : "";
      const head = nw.running ? `En cours · ${nw.component || "?"}${nw.model ? ` · ${nw.model}` : ""} · ${since}` : (SD_STATUS[t.status] || t.status) + (nw.waiting ? ` : ${fr(nw.waiting)}`.slice(0, 80) : "");
      const sub = nw.running ? (nw.calls_totals.n ? `${nw.calls_totals.n} appels · ${sdNum(nw.calls_totals.tokens_out)} jetons écrits · essai ${t.attempts}/${t.max_attempts}` : `essai ${t.attempts}/${t.max_attempts} · aucun appel au modèle encore`) : `${sd.runs.length} essai(s)${sd.runs.length && sd.runs[sd.runs.length - 1].error ? ` · dernier échec : ${fr(sd.runs[sd.runs.length - 1].error).slice(0, 70)}` : ""}`;
      const ctx = { taskId: t.id, ticketId: tid, title: t.title, ticketPaused: sd.ticket?.status === "paused", after, notes: sd.notes };
      const item = (id, label) => ({ label, disabled: !act[id]?.enabled, title: act[id]?.enabled ? act[id].hint : act[id]?.why, note: act[id]?.enabled ? "" : "indisponible", run: () => stepAct(id, ctx).catch((er) => { if (er?.name !== "StaleNavigation") console.error(er); }) });
      ctxMenu(x, y, [
        { head: true, label: head, sub },
        "-",
        { label: "Voir ce qui se passe", run: go },
        { label: "✎ Donner une consigne", run: () => stepAct("note", ctx) },
        "-",
        item("retry", "↺ Relancer l'étape"),
        item("skip", "⏭ Sauter l'étape"),
        item("cancel", "✕ Abandonner l'étape"),
        item("pause", act.pause?.label || "Suspendre la demande"),
        "-",
        { label: "✎ Commenter cette étape", run: () => commentOn(tid, { task: n.dataset.task, title: n.querySelector(".title")?.textContent || "Étape", notes: (window.__notes || {})[n.dataset.task] }, after) },
        { label: "◈ Ajouter un contrôleur…", run: controllers },
      ]);
    });
  });
  // a version, in the combined view
  root.querySelectorAll(".ver").forEach((v) => v.addEventListener("contextmenu", (e) => {
    if (e.target.closest(".node, .thumb, input, textarea")) return;
    e.preventDefault();
    const input = v.querySelector("input");
    ctxMenu(e.clientX, e.clientY, [
      { label: "Commenter cette version", run: () => { input.placeholder = "Ton commentaire sur cette version…"; input.focus(); } },
      { label: "Repartir de cette version", run: () => { input.placeholder = "La consigne pour la nouvelle version, puis « Repartir de celle-ci »"; input.focus(); } },
      "-",
      { label: "Ouvrir cette version", run: () => { location.hash = `#/tickets/${v.dataset.ticket}`; } },
    ]);
  }));
}

// 18/12 (the owner): what each phase produced, in the graph, with the judge's reasons and a way to comment on each
const JUDGE_WHY = ["justification", "reason", "reasoning", "verdict", "summary", "explanation", "why"];
function judgement(x, d) {
  const o = x.outputs || {};
  const idx = ["choice_index", "chosen_index", "selected_index", "choice", "selected", "best"].map((k) => o[k]).find((v) => Number.isInteger(v));
  const why = JUDGE_WHY.map((k) => o[k]).find((v) => typeof v === "string" && v.trim());
  const status = o.status ?? (o.approved === false ? "rejected" : o.approved === true ? "accepted" : o.is_valid === false ? "rejected" : "");
  if (idx === undefined && !why && !status) return null;
  return { idx, why: why || "", rejected: ["rejected", "refused", "rejeté", "refusé"].includes(String(status).toLowerCase()) };
}

const isProd = (a) => !a.name.startsWith("inputs/") && a.name !== "delivery.zip" && !a.metadata?.deleted;
function prodTile(a, cls, tip, step) {
  dnd.prods[a.id] = { id: a.id, name: a.name, kind: a.kind, step: step.id, stepTitle: step.title, state: cls, why: tip };
  const body = a.kind === "image" || (a.mime || "").startsWith("image/") ? `<img src="/artifacts/${esc(a.id)}" alt="">` : /\.(glb|gltf)$/i.test(a.name) ? "3D" : /\.(mp4|webm)$/i.test(a.name) ? "▶" : "▤";
  return `<span class="pth ${cls}" data-artifact="${esc(a.id)}" data-prod="${esc(a.id)}" data-name="${esc(a.name)}">${body}${cls === "kept" ? `<i class="mark">✓</i>` : cls === "refused" ? `<i class="mark">✗</i>` : ""}</span>`;
}

// the productions of a step; for a judge, the pictures it judged (kept in green, refused in red) with its reasons
function prods(x, d) {
  const own = d.artifacts.filter((a) => a.task_id === x.id && isProd(a));
  const j = x.status === "succeeded" ? judgement(x, d) : null;
  let html = "";
  if (j) {
    const judged = x.depends_on.flatMap((id) => d.artifacts.filter((a) => a.task_id === id && isProd(a)).sort((a, b) => a.name.localeCompare(b.name)));
    if (judged.length) {
      html += `<div class="prods">${judged.map((a, i) => {
        const kept = !j.rejected && (j.idx === undefined || j.idx === i);
        const tip = `${kept ? "Retenue" : "Refusée"} par « ${titreFr(x.title)} »${j.why ? ` : ${j.why}` : ""}`;
        return prodTile(a, j.idx === undefined && !j.rejected ? "" : kept ? "kept" : "refused", tip, x);
      }).join("")}</div>`;
    }
    if (j.why) html += `<div class="jline" data-why="${esc(j.why)}">${j.rejected ? "✗" : "✓"} ${esc(j.why)}</div>`;
  }
  if (own.length) html += `<div class="prods">${own.map((a) => prodTile(a, "", `${a.name} · produit par « ${titreFr(x.title)} »`, x)).join("")}</div>`;
  const notes = [...(d.notes?.[x.id] || [])];
  if (notes.length) html += `<div class="att" title="${esc(notes.map((n) => n.text).join(" / "))}">✎ ${notes.length} remarque${notes.length > 1 ? "s" : ""}</div>`;
  return html;
}

function commentDialog({ title, sub, preview, state, why, notes }) {
  return new Promise((resolve) => {
    const box = document.createElement("div");
    box.className = "overlay";
    box.innerHTML = `<form class="dialog card"><h3>${esc(title)}</h3>
      ${sub ? `<div class="small muted">${esc(sub)}</div>` : ""}
      ${preview ? `<div style="margin:10px 0">${preview}</div>` : ""}
      ${state ? `<div class="small" style="margin:6px 0"><span class="pill ${state === "kept" ? "s-succeeded" : "s-failed"}">${state === "kept" ? "retenue par le juge" : "refusée par le juge"}</span> ${esc(why || "")}</div>` : why ? `<div class="small muted" style="margin:6px 0">${esc(why)}</div>` : ""}
      ${(notes || []).map((n) => `<div class="small"><span class="off">${esc(when(n.at))}</span> ✎ ${esc(n.text)}</div>`).join("")}
      <textarea name="text" rows="3" placeholder="Ton commentaire : l'usine le reçoit comme une consigne" style="width:100%;margin-top:8px"></textarea>
      <div class="row" style="margin-top:10px"><button class="primary">Envoyer à l'usine</button><button type="button" class="ghost" data-x>Fermer</button></div></form>`;
    document.body.appendChild(box);
    const done = (v) => { box.remove(); resolve(v); };
    box.querySelector("[data-x]").addEventListener("click", () => done(null));
    box.addEventListener("click", (e) => { if (e.target === box) done(null); });
    box.querySelector("form").addEventListener("submit", (e) => { e.preventDefault(); done(String(new FormData(e.target).get("text") || "").trim() || null); });
    box.querySelector("textarea").focus();
  });
}

async function commentOn(tid, target, after) {
  const isArt = !!target.artifact;
  const p = isArt ? dnd.prods?.[target.artifact] : null;
  const preview = p && (p.kind === "image" || /\.(png|jpe?g|webp)$/i.test(p.name)) ? `<img src="/artifacts/${esc(p.id)}" alt="" style="max-width:100%;max-height:260px;border-radius:6px">` : p ? `<a href="/artifacts/${esc(p.id)}" target="_blank">Ouvrir ${esc(p.name)}</a>` : "";
  const text = await commentDialog({ title: isArt ? (p?.name || "Fichier") : target.title, sub: isArt ? `Produit par « ${p?.stepTitle || ""} »` : "Remarque sur cette étape", preview, state: p?.state, why: p?.why?.replace(/^[^:]*: /, "") || target.why, notes: target.notes });
  if (!text) return;
  const sent = await api(`/api/tickets/${tid}`, { action: "comment", text, ...(isArt ? { artifact: target.artifact } : { task: target.task }) });
  if (sent.followup) { toast("Remarque envoyée : la version suivante démarre"); location.hash = `#/versions/${sent.followup.id}`; } else { toast("Remarque envoyée à l'usine"); after(); }
}

function wireProds(root, ticketOf, after) {
  let tip = document.getElementById("tip");
  if (!tip) { tip = document.createElement("div"); tip.id = "tip"; tip.hidden = true; document.body.appendChild(tip); }
  const show = (e, text) => { tip.textContent = text; tip.hidden = false; tip.style.left = `${Math.min(e.clientX + 14, innerWidth - 340)}px`; tip.style.top = `${Math.min(e.clientY + 14, innerHeight - 140)}px`; };
  root.querySelectorAll(".pth[data-prod], .jline[data-why]").forEach((n) => {
    n.addEventListener("mousemove", (e) => show(e, n.dataset.why || dnd.prods[n.dataset.prod]?.why || n.dataset.name));
    n.addEventListener("mouseleave", () => { tip.hidden = true; });
  });
  root.querySelectorAll(".pth[data-prod]").forEach((n) => n.addEventListener("click", (e) => {
    e.stopPropagation(); tip.hidden = true;
    commentOn(ticketOf(n), { artifact: n.dataset.prod, notes: (window.__notes || {})[n.dataset.prod] }, after);
  }));
}

const MINI = { succeeded: "ok", running: "run", failed: "err", blocked: "warn", needs_decision: "ask", interrupted: "warn" };

async function lineageView(id) {
  const typing = document.activeElement;
  if (typing?.value && typing.closest?.(".ver")) return; // a live event must not wipe a comment being typed
  const d = await api(`/api/tickets/${id}/lineage`);
  const vs = d.versions, num = Object.fromEntries(vs.map((v) => [v.ticket_id, v.version]));
  const last = vs[vs.length - 1];
  const plan = (v) => {
    const waves = {};
    for (const x of v.tasks) (waves[x.wave] ||= []).push(x);
    const cols = Object.keys(waves).sort((a, b) => a - b).map((w) => `<div class="lwave"><div class="lwave-label">${L.wave(Number(w))}</div>${waves[w].map((x) => `<div class="node mini k-${MINI[x.status] || "wait"}" data-task="${esc(x.id)}" title="${esc(L.status[x.status] || x.status)}">${cap(x.capability)}<div class="title">${esc(titreFr(x.title))}</div><div class="comp">${esc(L.status[x.status] || x.status)}</div>${(v.attachments[x.id] || []).map(attChip).join("")}</div>`).join("")}</div>`);
    return cols.length ? `<div class="lwaves">${cols.join('<div class="lsep">→</div>')}</div>` : `<div class="empty">Pas encore de plan.</div>`;
  };
  const files = (v) => {
    const imgs = v.artifacts.filter((a) => (a.mime || "").startsWith("image/")).slice(0, 4);
    const other = v.artifacts.length - imgs.length;
    return `<div class="lfiles">${imgs.map((a) => `<a class="thumb" data-artifact="${esc(a.id)}" href="/artifacts/${esc(a.id)}" target="_blank" title="${esc(a.name)}"><img src="/artifacts/${esc(a.id)}" alt=""><div class="t">${esc(a.name)}</div></a>`).join("")}${other > 0 ? `<span class="small muted">${other} autre${other > 1 ? "s" : ""} fichier${other > 1 ? "s" : ""}</span>` : ""}${!v.artifacts.length ? `<span class="small off">aucun fichier produit</span>` : ""}</div>`;
  };
  const card = (v, i) => {
    const gone = v.abandoned, parent = v.of ? num[v.of] : null;
    const title = String(v.title).replace(/^v\d+ : /, "");
    return `${i ? `<div class="vlink"><span>↓</span>${parent && parent !== vs[i - 1].version ? `<span class="pill s-paused">repart de v${parent}</span>` : ""}</div>` : ""}
    <div class="card ver ${gone ? "faded" : ""} ${v.ticket_id === id ? "cur" : ""}" data-ticket="${esc(v.ticket_id)}" id="v${v.version}">
      <div class="spread"><div><b class="vnum">v${v.version}</b> <b>${esc(title)}</b> ${pill(v.status)}
        ${gone ? `<span class="pill s-cancelled" title="${esc(gone.note || "")}">abandonnée${gone.by && num[gone.by] ? ` · remplacée par v${num[gone.by]}` : ""}</span>` : ""}</div>
        <a class="small" href="#/tickets/${esc(v.ticket_id)}">Ouvrir cette version →</a></div>
      ${plan(v)}${files(v)}
      ${v.notes.length ? `<div class="vnotes">${v.notes.map((n) => `<div class="small"><span class="off">${esc(when(n.at))}</span> ${n.restart ? `<b>On repart d'ici :</b> ` : ""}${esc(n.text)}</div>`).join("")}</div>` : ""}
      <form class="row vform" style="margin-top:10px"><input type="text" name="text" placeholder="${gone ? "Cette version est abandonnée. Un mot pour la reprendre ?" : "Un commentaire sur cette version, ou la consigne pour repartir d'ici…"}" style="flex:1 1 320px">
        <button type="button" data-do="note">Commenter</button><button type="button" class="primary" data-do="restart" title="Une nouvelle version reprend le plan et les résultats de celle-ci ; ce que tu écris sert de consigne ; les versions suivantes sont abandonnées (grisées, pas supprimées)">Repartir de celle-ci</button></form>
    </div>`;
  };
  $("#main").innerHTML = `<div class="back-row"><a class="back-link" href="#/missions">← Missions</a><a class="back-link" href="#/tickets/${esc(last.ticket_id)}">Retour à la dernière version</a></div>
    <h1>${esc(String(vs[0].title).replace(/^v\d+ : /, ""))} <span class="small muted">· ${vs.length} version${vs.length > 1 ? "s" : ""}</span></h1>
    <div class="small muted" style="margin:-8px 0 12px">Les versions se succèdent de haut en bas. Commente une version, ou repars d'elle : les suivantes restent visibles mais flétries. <button type="button" class="ghost small js-agent-palette">＋ Ajouter un agent</button></div>
    ${palette(d.attachables)}
    ${vs.map(card).join("")}`;
  wireDnd($("#main"), (el) => el.closest(".ver").dataset.ticket, () => lineageView(id));
  document.querySelectorAll(".vform [data-do]").forEach((b) => b.addEventListener("click", async () => {
    const box = b.closest(".ver"), tid = box.dataset.ticket, text = box.querySelector("input").value.trim();
    if (!text) { toast("Écris d'abord ton commentaire"); box.querySelector("input").focus(); return; }
    if (b.dataset.do === "note") { await api(`/api/tickets/${tid}`, { action: "note", text }); toast("Commentaire noté"); lineageView(id); return; }
    const made = await api(`/api/tickets/${tid}`, { action: "restart", text });
    toast(`Nouvelle version lancée depuis v${num[tid]} ; les suivantes sont abandonnées`);
    location.hash = `#/versions/${made.id}`;
  }));
}

// Goal Ledger : arbre lisible objectif initial → sous-objectifs/branches → critères et preuves.
function goalCard(goals, t) {
  if (!goals || !goals.ledger) return "";
  const lg = goals.ledger, pg = goals.progress || {};
  const subs = lg.subgoals || [], branches = lg.branches || [], events = goals.events || [];
  const crit = pg.criteria || lg.success_criteria || [];
  const stateFr = { active: "en cours", delivered: "livré", blocked: "bloqué", partial: "partiel", delivery_ready: "prêt à livrer" };
  const st = lg.status || "active";
  const subState = { open: "ouvert", in_progress: "en cours", completed: "terminé", blocked: "bloqué", abandoned: "abandonné" };
  const budget = lg.budget_usage || {}, lim = lg.budgets || {};
  const branchBy = Object.fromEntries(branches.map((b) => [b.branch_id, b]));
  const impStatus = { proposed: "en attente du Juge", accepted: "acceptée", rejected: "rejetée", scheduled: "programmée", verified: "vérifiée", deferred: "différée", obsolete: "obsolète", superseded: "remplacée", impossible: "impossible" };
  const impCrit = { bloquante: "bloquante", haute: "haute", normale: "normale", faible: "faible" };
  const impRows = (goals.improvements || []).map((p) => `<div class="goal-subgoal"><b>${esc(p.title)}</b>
    <span class="pill s-pending">${esc(impStatus[p.status] || p.status)}</span> <span class="small off">${esc(impCrit[p.criticality] || p.criticality)}${p.target_version ? ` · V${p.target_version}` : ""}${p.proposal_id ? "" : ` · ${esc(p.id)}`}</span>
    <div class="small muted">${esc(p.justification || "")}${p.decision_reason ? ` — décision : ${esc(p.decision_reason)}` : ""}</div></div>`).join("");
  const verRows = (goals.versions || []).map((v) => `<span class="chip">V${esc(v.version)} · ${esc(v.status)}${(v.proposals || []).length ? ` · ${(v.proposals || []).length} prop.` : ""}</span>`).join(" ");
  const critRows = crit.map((c) => `<div class="goal-criterion ${c.status === "satisfied" ? "ok" : "wait"}">
    <div><span class="goal-dot">${c.status === "satisfied" ? "✓" : "○"}</span> ${esc(c.text)}
      <span class="small off">· ${esc(c.source || "")}</span></div>
    <div class="small muted">${esc(c.reason || "")}${(c.evidence_ids || []).length ? ` · preuves : ${esc((c.evidence_ids || []).slice(0, 4).join(", "))}` : ""}</div>
  </div>`).join("");
  const rows = subs.map((s) => {
    const b = branchBy[s.branch_id] || {};
    const tasks = (s.tasks || []).map((x) => `<span class="goal-task">${cap(x.capability)} · ${esc(titreFr(x.title))}</span>`).join("");
    return `<div class="goal-node st-${esc(s.status || "")}">
      <div class="goal-connector"></div>
      <div class="spread"><b>${esc(s.title)}</b><span class="pill">${esc(subState[s.status] || s.status)}</span></div>
      <div class="small" style="margin-top:4px">${esc(s.objective)}</div>
      <div class="small muted" style="margin-top:4px"><b>Pourquoi :</b> ${esc(s.justification)}</div>
      <div class="small off" style="margin-top:4px">Critère : ${esc(s.criterion_id || "—")} · ${esc(s.required ? "obligatoire" : "facultatif")}
        · valeur attendue : ${esc(s.expected_value || "—")} · preuve attendue : ${esc((s.expected_evidence || []).join(" ; "))}
        · condition d'arrêt : ${esc(s.stop_condition || "—")}</div>
      <div class="goal-tasks">${tasks}</div>
      ${b.status ? `<div class="small off" style="margin-top:4px">Branche ${esc(b.branch_id)} · ${esc(b.status)} · ${esc(b.justification || "")}</div>` : ""}
    </div>`;
  }).join("") || `<div class="empty small">Aucun sous-objectif pour l'instant. Les prochains écarts prouvés en créeront si nécessaire.</div>`;
  const evRows = events.slice(-12).reverse().map((e) => {
    const d = e.data || {};
    return `<div class="goal-event"><span class="off small">${when(e.ts)}</span> <b>${esc(e.type)}</b> <span class="muted">${esc(e.summary)}</span>
      ${d.justification ? `<div class="small off">${esc(d.justification)}</div>` : ""}</div>`;
  }).join("") || `<div class="empty small">Aucun événement d'objectif.</div>`;
  return `<div class="card goal-card" id="goal-card">
    <div class="spread"><div><div class="eyebrow">GOAL LEDGER · OBJECTIF → PREUVES → DÉCISION</div><h2 style="margin:2px 0">${esc(t.title)}</h2></div>
      <span class="goal-state st-${esc(st)}">${esc(stateFr[st] || st)}</span></div>
    <div class="goal-root"><div class="small off">OBJECTIF INITIAL — jamais remplacé par le Planner</div><div class="goal-text">${esc(lg.original_goal || t.goal || t.title)}</div>
      <div class="small muted">${esc((lg.success_criteria || []).length)} critère(s) · ${esc(subState[lg.status] || "")} ${lg.blocked_reason ? `· ${esc(lg.blocked_reason)}` : ""}</div></div>
    <div class="goal-stats">
      <span><b>${pg.counts?.criteria_satisfied ?? 0}/${pg.counts?.criteria_total ?? (lg.success_criteria || []).length}</b> critères établis</span>
      <span><b>${pg.tasks?.by_status?.succeeded ?? "—"}</b> tâches réussies</span>
      <span><b>${pg.artifacts?.produced ?? 0}</b> fichiers réels · <b>${pg.artifacts?.inspected ?? 0}</b> inspectés · <b>${pg.artifacts?.validated ?? 0}</b> validés</span>
      <span><b>${pg.counts?.gaps ?? 0}</b> écart(s) ouvert(s)</span>
    </div>
  <details class="goal-budget" data-key="goal-budget-${esc(t.id)}" ${OPEN_DETAILS.has(`goal-budget-${t.id}`) ? "open" : ""}><summary>Budgets consommés / restants · ${esc(budget.evaluations || 0)} évaluation(s)</summary>
      <div class="small muted" style="margin-top:6px">Sous-objectifs ${esc(budget.subgoals || 0)}/${esc(lim.max_subgoals)} · profondeur ${esc(budget.depth || 0)}/${esc(lim.max_depth)}
        · temps ${esc(Math.round(budget.elapsed_seconds || 0))}s/${esc(Math.round(lim.max_seconds || 0))}s
        · GPU ${esc(Math.round(budget.gpu_seconds || 0))}s/${esc(Math.round(lim.max_gpu_seconds || 0))}s
        · tokens ${esc(budget.tokens || 0)}/${esc(lim.max_tokens || 0)} · corrections ${esc(budget.corrections || 0)}/${esc(lim.max_corrections || 0)}
        · répétitions ${esc(lg.signature_repeats || 0)}/${esc(lim.repetition_limit || 0)}</div>
      <div class="small muted" style="margin-top:5px">Arrêt : ${esc((lg.stop_conditions || []).join(" ; "))}</div>
    </details>
    <div class="goal-cols">
      <div><h3>Critères et preuves</h3>${critRows || `<div class="empty small">Aucun critère.</div>`}</div>
      <div><h3>Ce que disent les faits</h3>
        <div class="small">${esc(Object.entries(pg.tasks?.by_status || {}).filter(([, n]) => n).map(([k, n]) => `${k} : ${n}`).join(" · ") || "aucune tâche")}</div>
        <div class="small muted" style="margin-top:4px">Dernière observation : ${esc(when(pg.observed_at || lg.updated_at))}</div>
        <div class="small muted">Livraison : ${esc(pg.delivery?.state || lg.delivery?.state || "not_ready")}</div>
      </div>
    </div>
    ${impRows ? `<h3 style="margin-top:14px">Propositions d'amélioration <span class="small off">(indépendantes tant qu'elles ne sont pas arbitrées)</span></h3><div class="goal-tree">${impRows}</div>` : ""}
    ${verRows ? `<h3 style="margin-top:14px">Versions du livrable</h3><div class="row">${verRows}</div>` : ""}
    <h3 style="margin-top:14px">Sous-objectifs et branches actives</h3>
    <div class="goal-tree">${rows}</div>
  <details class="goal-events" data-key="goal-events-${esc(t.id)}" ${OPEN_DETAILS.has(`goal-events-${t.id}`) ? "open" : ""}><summary>Journal opérationnel (${events.length})</summary>${evRows}</details>
  </div>`;
}

const PROOF_CACHE = new Map();
async function ticketView(id) {
  const typing = document.activeElement;
  if (typing?.value && typing.closest?.(".opinion, #ticket-msg, #restart-panel, #project-resume-form")) return; // a live event must not wipe what is being typed
  const d = await api(`/api/tickets/${id}`);
  const projectInfo = await api(`/api/tickets/${id}/project`).catch(() => ({ available: false }));
  const whyData = await api(`/api/tickets/${id}/why`).catch(() => null);
  // Le dossier de preuve met jusqu'à 6 s à se calculer : on n'attend plus, la fiche s'affiche tout de suite et la preuve s'insère à son arrivée.
  // Un seul appel à la fois par fiche, et pas plus d'un par minute (les mises à jour en direct redessinent la fiche souvent).
  const pc = PROOF_CACHE.get(id);
  const proofData = pc ? pc.v : null;
  const proofPromise = pc && (pc.busy || Date.now() - pc.t < 60000) ? null : (PROOF_CACHE.set(id, { v: proofData, t: pc ? pc.t : 0, busy: true }), fetch(`/api/tickets/${encodeURIComponent(id)}/proof`).then((r) => (r.ok ? r.json() : null)).catch(() => null)); // fetch direct : api() est annulé à chaque redessin
  const t = d.ticket;
  const runsByTask = {};
  for (const r of d.runs) (runsByTask[r.task_id] ||= []).push(r);
  // 15/12 (the owner: « pourquoi dédoublé ? ») : a plan that was redone is hidden, not drawn beside the new one
  const plans = d.tasks.filter((x) => x.capability === "plan.request");
  const old = (x) => x.superseded || (x.capability === "plan.request" && plans.some((y) => y.created_at > x.created_at));
  const hidden = d.tasks.filter(old), live = d.tasks.filter((x) => !old(x));
  const failedStep = hidden.find((x) => String(x.status_reason || "").includes("(failed:"));
  const view = { ...d, tasks: state.showOld ? d.tasks : live };
  const byWave = {};
  for (const x of view.tasks) (byWave[x.wave] ||= []).push(x);
  // « Voir l’étape » arrive ici avec l’étape en cours dans l’URL : on ouvre le Plan sur cette étape.
  const wantedTask = String(state.params.task || "");
  if (!wantedTask) lastTaskParamKey = "";
  else if (lastTaskParamKey !== `${id}|${wantedTask}`) {
    lastTaskParamKey = `${id}|${wantedTask}`;
    if (view.tasks.some((x) => x.id === wantedTask)) state.selectedTask = wantedTask;
  }
  const sel = view.tasks.find((x) => x.id === state.selectedTask);
  const sd = sel ? await softApi(`/api/tasks/${sel.id}/detail`) : null;
  const panelScroll = document.querySelector(".panel")?.scrollTop || 0;
  const done = live.filter((x) => x.status === "succeeded").length;
  dnd.prods = {}; window.__notes = d.notes || {};
  const openDecisions = d.decisions.filter((x) => x.status === "open").map((x) => ({ ...x, ticket_title: t.title }));
  const failureHtml = failureDiagnosis(d, live, runsByTask, whyData);

    const T_TABS = [["resume", "Résumé"], ["plan", "Plan"], ["historique", "Historique"]];
  const ttab = T_TABS.some(([k]) => k === state.params.vue) ? state.params.vue : "resume";
  const ticketTabs = tabBar(T_TABS.map(([key, label]) => ({ key, label, href: hashOf(`/tickets/${encodeURIComponent(id)}`, { vue: key === "resume" ? "" : key }) })), ttab);
  const headHtml = `<div class="spread ticket-head"><h1>${esc(t.title)}</h1><div class="row">${pill(t.status)}${outcomePill(d.outcome)}
      <select id="prio" title="Priorité">${[0, 1, 2, 3, 4, 5, 6, 7, 8, 9].map((p) => `<option ${p === t.priority ? "selected" : ""}>${p}</option>`).join("")}</select>
      <button class="ghost" id="restart-open" title="Annule les étapes en cours et leurs calculs, puis relance la demande depuis zéro avec le prompt (modifiable)">↺ Recommencer</button>
      <button class="ghost" data-act="duplicate" title="Créer une nouvelle demande indépendante avec le même objectif, sans recopier l'historique">Dupliquer</button>
      ${t.status === "cancelled" ? `<button class="danger" data-act="delete">Supprimer définitivement</button>`
        : t.status === "done" ? `<button class="danger" data-act="delete">Supprimer définitivement</button>`
        : `${d.deferred ? `<button class="primary" data-act="force_pass" title="L'usine attend d'avoir prouvé qu'elle sait faire du plus simple ; ce bouton la fait passer quand même">⏩ Passer quand même</button>` : ""}<button class="primary" data-act="resume_now" title="Reprend la demande et la met en tête de la file ; elle démarre dès que la carte graphique est libre">▶ Reprendre maintenant</button>
      ${t.status === "paused" ? "" : `<button data-act="pause">Suspendre</button>`}
      <button class="danger" data-act="cancel">Annuler / supprimer</button>`}</div></div>`;
    const projName = t.project_id ? (((d.projects || []).find((p) => p.id === t.project_id) || {}).name || t.project_id) : "";
  const projChip = projName ? `<div class="ticket-proj-line"><span class="ticket-proj" style="--pc:${window.UsineShell.projColor(projName)}" title="Projet auquel appartient cette demande">${window.UsineShell.icon("folder", 13)} ${esc(projName)}</span></div>` : "";
  const metaHtml = `${projChip}${d.deferred ? `<div class="card" style="border-left:3px solid var(--warn,#c90);margin-bottom:8px"><b>En attente, sans question.</b> ${esc(fr(d.deferred))}</div>` : ""}<div class="small muted ticket-meta">${done}/${live.length} tâches · révision ${t.revision} · <select id="set-project" title="Projet qui regroupe cette demande"><option value="">sans projet</option>${(d.projects || []).map((p) => `<option value="${esc(p.id)}" ${p.id === t.project_id ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select> · créé ${when(t.created_at)}</div>
    ${state.restartOpen === id ? `<div class="card" id="restart-panel"><h3>Recommencer depuis zéro</h3>
      <div class="small muted" style="margin-bottom:6px">Prompt d'origine : modifie-le si tu veux. Les étapes en cours et leurs calculs sont annulés ; ce parcours reste visible, marqué abandonné.</div>
      <textarea id="restart-text" rows="5" style="width:100%">${esc(state.restartText ?? d.prompt)}</textarea>
      <div class="row" style="margin-top:8px"><button class="danger" id="restart-go">Annuler tout et recommencer</button><button class="ghost" id="restart-close">Fermer</button></div></div>` : ""}
    ${(d.versions || []).length ? `<div class="small" style="margin:-4px 0 12px">Versions : ${d.versions.map((v) => (v.ticket_id === t.id ? `<b>v${v.version}</b>` : `<a href="#/tickets/${esc(v.ticket_id)}">v${v.version}</a>`) + ` <span class="off">${pill(v.status)}</span>`).join(" · ")}</div>` : ""}`;
  const oldPlanNote = hidden.length ? `<div class="small muted" style="margin:-4px 0 12px">${failedStep ? `« ${esc(titreFr(failedStep.title))} » a échoué : ` : ""}l'usine a refait un plan au lieu d'abandonner. <button class="ghost small" id="old-plan">${state.showOld ? "Masquer" : "Voir"} l'ancien plan (${hidden.length} étape${hidden.length > 1 ? "s" : ""})</button></div>` : "";
  const goalFold = d.goals?.ledger ? `<details class="fold goal-fold" data-key="goal-${esc(t.id)}" ${OPEN_DETAILS.has(`goal-${t.id}`) ? "open" : ""}><summary><b>Objectif et preuves</b></summary>${goalCard(d.goals, t)}</details>` : "";
  const whyHtml = whyData ? `<details class="fold" data-key="ticket-why-${esc(t.id)}" ${OPEN_DETAILS.has(`ticket-why-${t.id}`) ? "open" : ""}><summary><b>Pourquoi ce plan ?</b> <span class="small muted">${esc(whyData.pattern?.id || "")} · ${esc(whyData.pattern?.why || "")}</span></summary>
    <div class="card small">
      <p><b>Pattern :</b> ${esc(whyData.pattern?.id || "—")} — ${esc(whyData.pattern?.why || "")}</p>
      ${(whyData.agents || []).map((a) => `<div><b>Agent :</b> ${a.agent_name ? esc(`${a.agent_name} — ${a.agent_role || a.profession || ""}`) + " · " : ""}${esc(a.agent_id)} · ${esc(a.profession || "")} · v${esc(a.revision || "?")} (${esc(a.status || "")})</div>`).join("")}
      ${(whyData.steps || []).map((s) => `<div class="row" style="gap:.4rem;align-items:baseline"><span class="small muted">${esc(s.status)}</span><b>${esc(s.title)}</b><span class="small">${esc(s.capability)}</span><span class="small muted">${s.agent_id ? "· agent " + esc(s.agent_id) : ""}${(s.depends_on || []).length ? " · après " + esc(s.depends_on.join(", ")) : ""}${(s.methods || []).length ? " · méthodes " + esc(s.methods.join(", ")) : ""}</span></div><div class="small muted">${esc(s.why || "")}</div>`).join("")}
      ${whyData.staffing ? `<details class="fold" data-key="ticket-why-staffing-${esc(t.id)}" ${OPEN_DETAILS.has(`ticket-why-staffing-${t.id}`) ? "open" : ""}><summary><b>Staffing décidé</b></summary><pre class="small">${esc(JSON.stringify(whyData.staffing, null, 1))}</pre></details>` : ""}
      ${whyData.attempt_comparison ? `<details class="fold" data-key="ticket-why-attempts-${esc(t.id)}" ${OPEN_DETAILS.has(`ticket-why-attempts-${t.id}`) ? "open" : ""}><summary><b>Comparaison des essais</b> · ${esc(whyData.attempt_comparison.verdict || "")}</summary><pre class="small">${esc(JSON.stringify(whyData.attempt_comparison, null, 1))}</pre></details>` : ""}
    </div></details>` : "";
  const buildProof = (proofData) => { const pf = proofData?.verification || {};
  return proofData ? `<details class="fold" data-key="ticket-proof-${esc(t.id)}" ${OPEN_DETAILS.has(`ticket-proof-${t.id}`) ? "open" : ""}><summary><b>Preuve du livrable</b> · <b>${esc(pf.outcome_label || (pf.verified_done ? "conformité vérifiée" : "conformité non démontrée"))}</b></summary>
    <div class="card small">
      <div>Critères requis satisfaits : <b>${esc(pf.criteria_required_satisfied ?? 0)} / ${esc(pf.criteria_required_total ?? 0)}</b> · critères sans preuve : <b>${esc(pf.criteria_satisfied_without_evidence ?? 0)}</b> · preuves non rattachées : <b>${esc(pf.criteria_satisfied_with_unlinked_evidence ?? 0)}</b></div>
      <div>Dernier verdict : <b>${esc(pf.review_decision || "aucun")}</b> · blocs retenus : <b>${esc(pf.upheld_blocks ?? 0)}</b></div>
      <div>Artefacts : <b>${esc(pf.artifacts_total ?? 0)}</b> · références manquantes : <b>${esc((pf.missing_artifact_references || []).length)}</b> · orphelins : <b>${esc((pf.orphan_artifacts || []).length)}</b></div>
      ${proofData.delivery ? `<div><b>Dernier livrable :</b> delivery.zip v${esc(proofData.delivery.version)} · ${proofData.delivery.readable ? `${esc(proofData.delivery.files)} fichier(s) au manifeste` : "manifeste illisible"}</div>` : ""}
      ${(proofData.warnings || []).length ? `<div><b>Alertes :</b> ${esc(proofData.warnings.join(", "))}</div>` : ""}
      ${((proofData.improvements?.proposals || []).length || (proofData.improvements?.versions || []).length) ? `<details data-key="ticket-proof-improvements-${esc(t.id)}" ${OPEN_DETAILS.has(`ticket-proof-improvements-${t.id}`) ? "open" : ""}><summary>Améliorations (${(proofData.improvements.proposals || []).length} proposition(s), ${(proofData.improvements.versions || []).length} version(s))</summary><ul class="small">${(proofData.improvements.proposals || []).slice(0, 12).map((p) => `<li><b>${esc(p.status || "proposée")}</b> · ${esc(p.title || p.id || "")}</li>`).join("")}${(proofData.improvements.versions || []).slice(0, 12).map((v) => `<li>version ${esc(v.version ?? v.id ?? "?")} · ${esc(v.status || "")}</li>`).join("")}</ul></details>` : ""}
      ${(proofData.artifacts || []).length ? `<details data-key="ticket-proof-artifacts-${esc(t.id)}" ${OPEN_DETAILS.has(`ticket-proof-artifacts-${t.id}`) ? "open" : ""}><summary>Inventaire des artefacts (${proofData.artifacts.length})</summary><ul class="small">${proofData.artifacts.slice(0, 30).map((a) => `<li>${esc(a.name)} · v${esc(a.version)}${a.task_id ? " · tâche " + esc(a.task_id) : ""}${a.in_delivery ? " · dans le livrable" : ""}</li>`).join("")}</ul></details>` : ""}
      <a class="small" href="/api/tickets/${encodeURIComponent(id)}/proof" target="_blank">Ouvrir le dossier JSON</a>
    </div></details>` : ""; };
  const proofHtml = `<div id="proof-slot">${buildProof(proofData)}</div>`;
  const missionReward = missionRewardHtml(d);
  const incomingHtml = incomingFilesHtml(d.request);
  const incomingSummaryHtml = incomingHtml ? `<div class="card"><div class="small muted">Fichiers entrants</div>${incomingHtml}</div>` : "";
  const requestHtml = d.request ? `<details class="fold" data-key="ticket-request-${esc(id)}" ${OPEN_DETAILS.has(`ticket-request-${id}`) ? "open" : ""}><summary><b>Demande complète</b></summary><div class="card" style="margin-top:10px"><div class="spec">${esc(d.request.text)}</div>${incomingHtml}</div></details>` : "";
  const specHtml = t.spec || t.unknowns.length || t.acceptance.length ? `<details class="fold" data-key="ticket-spec-${esc(id)}" ${OPEN_DETAILS.has(`ticket-spec-${id}`) ? "open" : ""}><summary><b>Spécification et critères</b></summary><div class="card" style="margin-top:10px"><div class="spec">${esc(t.spec)}</div>
      ${t.acceptance.length ? `<h3 style="margin-top:12px">Critères de réussite</h3><ul>${t.acceptance.map((a) => `<li>${esc(a)}</li>`).join("")}</ul>` : ""}
      ${t.unknowns.length ? `<h3 style="margin-top:12px">Inconnues</h3><ul>${t.unknowns.map((a) => `<li>${esc(a)}</li>`).join("")}</ul>` : ""}</div></details>` : "";
  const productionsHtml = `<div class="card"><h3>Productions</h3>${thumbs(d.artifacts)}
      ${t.status === "done" && d.artifacts.some((a) => a.name === "result/video.mp4") ? `<form id="redo-shot" class="row" style="margin-top:10px"><label class="small muted">Refaire le plan n°</label><input type="number" name="shot" min="1" value="1" style="width:70px"><button>Refaire ce plan</button></form>` : ""}</div>`;
  const latestArts = [...(d.artifacts || [])].sort((a, b) => new Date(b.created_at || 0) - new Date(a.created_at || 0)).slice(0, 6);
  const summaryProdHtml = `<div class="card"><div class="spread"><h3>Dernières productions</h3>${(d.artifacts || []).length > 6 ? `<a class="small" href="#/tickets/${esc(id)}?vue=historique">Toutes les productions (${d.artifacts.length}) →</a>` : ""}</div>${latestArts.length ? `<div class="dl-list">${latestArts.map((a) => `<a class="dl-item" href="/artifacts/${esc(a.id)}" target="_blank" title="${esc(a.name)}"><b>${esc(a.name.split("/").pop())}</b><span class="small off">${esc(a.name.includes("/") ? a.name.split("/").slice(0, -1).join("/") + "/" : "")} · v${esc(a.version)} · ${when(a.created_at)}</span></a>`).join("")}</div>` : `<div class="empty">Rien de produit pour l'instant.</div>`}</div>`;
  const reviewHtml = reviewCard(d);
  const eventsHtml = `<div class="card"><div class="spread"><h3>Journal détaillé</h3><span class="small off">${d.events.length} événement(s)</span></div><div class="timeline">${d.events.slice(-120).reverse().map((e) => `<div class="ev"><time>${time(e.ts)}</time><div>${say(e)}</div></div>`).join("") || `<div class="empty">Aucun événement.</div>`}</div></div>`;
  let bodyHtml;
  if (ttab === "plan") {
    bodyHtml = `${failureHtml}${oldPlanNote}<div class="ticket-layout${sel ? " has-selection" : ""}">
      <div>
        <div class="card"><div class="spread"><h3>Plan de travail</h3><div class="row"><button type="button" class="ghost small js-agent-palette">＋ Ajouter un agent</button><a class="small" href="#/versions/${esc(id)}">Vue combinée des versions →</a></div></div>${palette(d.attachables)}<div class="graph" id="graph"><svg id="edges"></svg>
          ${Object.keys(byWave).sort((a, b) => a - b).map((w) => `<div class="wave"><div class="wave-label">${L.wave(Number(w))}</div><div class="wave-nodes">
            ${byWave[w].map((x) => {
              const st = taskState(x, d, runsByTask);
              const gpu = taskGpu(d, x);
              return `<div class="node k-${st.kind} ${x.id === state.selectedTask ? "sel" : ""}${gpu ? " has-gpu" : ""}" data-task="${esc(x.id)}" title="${esc(st.long)}">
                ${gpuGaugeHtml(gpu)}
                <div class="spread">${cap(x.capability)}${statePill(st)}</div>
                <div class="title">${esc(titreFr(x.title))}</div>
                ${taskAgentHtml(d, x)}
                ${(() => { const late = x.created_by === "meta-planner" || x.proposal_id || Number(x.wave || 0) > 0; return `<div class="comp">${late ? "ajout tardif" : "tâche initiale"}${late ? ` · ${esc(x.created_by === "meta-planner" ? "méta-planner" : x.created_by)}` : ""}${x.proposal_id ? ` · ${esc(x.proposal_id)}` : ""}${x.delivery_version ? ` · V${esc(x.delivery_version)}` : ""}${x.created_at ? ` · ${esc(when(x.created_at))}` : ""}</div>`; })()}
                <div class="comp">${esc(st.kind === "warn" || st.kind === "err" ? st.long : st.short)}${x.attempts > 1 ? ` · essai ${x.attempts}` : ""}</div>${progressHtml(taskProgress(d, x))}${(d.attachments?.[x.id] || []).map(attChip).join("")}${prods(x, d)}</div>`;
            }).join("")}</div></div>`).join("") || `<div class="empty">Aucune tâche.</div>`}
        </div></div>
      </div>
      <div class="panel">${sel ? taskPanel(sel, runsByTask[sel.id] || [], d, sd) : steps(view, runsByTask)}</div>
    </div>`;
  } else if (ttab === "historique") {
    bodyHtml = `${goalFold}${reviewHtml ? `<details class="fold" data-key="ticket-review-${esc(id)}" ${OPEN_DETAILS.has(`ticket-review-${id}`) ? "open" : ""}><summary><b>Relecture et verdicts</b></summary>${reviewHtml}</details>` : ""}${productionsHtml}${eventsHtml}${webCard(d.web)}`;
  } else {
    bodyHtml = `${situation({ ...d, tasks: live }, runsByTask)}
      ${failureHtml}
      ${openDecisions.length ? `<div class="feed" style="margin-bottom:16px">${openDecisions.map(decisionCard).join("")}</div>` : ""}
      ${projectCard(projectInfo, t)}
      ${requestHtml}${specHtml}${summaryProdHtml}${incomingSummaryHtml}${goalFold}`;
  }
  $("#main").innerHTML = `<div class="back-row"><a class="back-link" href="#/missions">← Missions</a></div>${headHtml}${metaHtml}${ticketTabs}${missionReward}${proofHtml}${whyHtml}${bodyHtml}`;

  if (proofPromise) proofPromise.then((p) => { if (!p) { PROOF_CACHE.set(id, { v: proofData, t: 0, busy: false }); return; } PROOF_CACHE.set(id, { v: p, t: Date.now(), busy: false }); const slot = document.getElementById("proof-slot"); if (slot && location.hash.includes(id)) slot.innerHTML = buildProof(p); });
  drawEdges(view.tasks);
  wireDnd(document, () => id, () => ticketView(id));
  if (panelScroll) { const pn = document.querySelector(".panel"); if (pn) pn.scrollTop = panelScroll; }
  document.querySelectorAll("[data-step-act]").forEach((b) => b.addEventListener("click", () => {
    stepAct(b.dataset.stepAct, { taskId: sel.id, ticketId: id, title: sel.title, ticketPaused: t.status === "paused", after: () => ticketView(id), notes: sd?.notes }).catch((e) => { if (e?.name !== "StaleNavigation") console.error(e); });
  }));
  document.querySelectorAll("[data-goto]").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); state.selectedTask = a.dataset.goto; ticketView(id); }));
  $("#old-plan")?.addEventListener("click", () => { state.showOld = !state.showOld; ticketView(id); });
  document.querySelectorAll(".node, .step").forEach((n) => n.addEventListener("click", (e) => {
    if (e.target.closest("a")) return;
    state.selectedTask = state.selectedTask === n.dataset.task ? null : n.dataset.task; ticketView(id);
  }));
  document.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", async () => {
    let action = b.dataset.act;
    if (action === "cancel") action = await askCancel(t.title);
    else if (action === "delete" && !confirmDelete(t.title)) return;
    if (!action) return;
    const ok = await pressed(b, "En cours…", async () => { await api(`/api/tickets/${id}`, { action }); return true; });
    if (ok && action === "delete") { toast("Demande supprimée"); location.hash = "#/tickets"; return; }
    if (ok && action === "force_pass") toast("La demande passe quand même dès que son tour vient");
    if (ok && action === "resume_now") toast("En tête de file : démarre dès que la carte est libre");
    if (ok && action === "duplicate") { toast("Copie créée sans historique"); location.hash = "#/tickets"; return; }
    render();
  }));
  $("#restart-open").addEventListener("click", () => { state.restartOpen = state.restartOpen === id ? null : id; state.restartText = undefined; ticketView(id); });
  const rtext = $("#restart-text");
  if (rtext) {
    rtext.addEventListener("input", () => { state.restartText = rtext.value; });
    $("#restart-close").addEventListener("click", () => { state.restartOpen = null; state.restartText = undefined; ticketView(id); });
    $("#restart-go").addEventListener("click", async (e) => {
      const text = rtext.value.trim();
      if (!text) { toast("Le prompt est vide"); return; }
      const ok = await pressed(e.currentTarget, "Annulation…", async () => {
        const made = await api(`/api/tickets/${id}`, { action: "start_over", text });
        state.restartOpen = null; state.restartText = undefined;
        toast("Recommencé depuis zéro ; l'ancien parcours est marqué abandonné");
        location.hash = `#/tickets/${made.id}`;
        return true;
      }, "Recommencé");
      if (!ok) toast("Rien n'a été relancé");
    });
  }
  $("#prio").addEventListener("change", async (e) => { await api(`/api/tickets/${id}`, { action: "priority", value: Number(e.target.value) }); });
  const close = $("#close-task");
  if (close) close.addEventListener("click", () => { state.selectedTask = null; ticketView(id); });
  const retry = $("#retry");
  if (retry) retry.addEventListener("click", async () => {
    const prompt = $("#retry-prompt");
    const payload = { action: "retry", component: $("#retry-comp").value, reset: true };
    if (prompt && prompt.value.trim()) payload.params = { prompt: prompt.value.trim() };
    await pressed(retry, "Relance…", async () => { const r = await api(`/api/tasks/${sel.id}`, payload); if (r && r.new_attempt) { toast("Nouvelle tentative ouverte, le résultat non conforme est conservé"); location.hash = `#/tickets/${r.new_attempt.id}`; return true; } toast("Tâche relancée avec la consigne mise à jour"); return true; }, "Relancée");
  });
  const redo = $("#redo-shot");
  if (redo) redo.addEventListener("submit", async (e) => {
    e.preventDefault();
    const made = await api(`/api/tickets/${id}`, { action: "redo_shot", shot: Number(new FormData(redo).get("shot")) });
    toast("Plan remis en fabrication");
    location.hash = `#/tickets/${made.id}`;
  });
  const relire = $("#review-start");
  if (relire) relire.addEventListener("click", async () => {
    const made = await api(`/api/tickets/${id}`, { action: "review", what: "start" });
    toast("Le juge est saisi"); location.hash = `#/tickets/${made.id}`;
  });
  document.querySelectorAll("[data-review]").forEach((b) => b.addEventListener("click", async () => {
    const box = b.closest("[data-opinion]"), what = b.dataset.review, text = box.querySelector("input")?.value || "";
    if ((what === "contest" || what === "redo") && !text.trim()) { toast("Écris d'abord ce qui ne va pas"); return; }
    const made = await api(`/api/tickets/${id}`, { action: "review", what, task: box.dataset.opinion, text });
    toast({ contest: "L'expert relit", redo: "On refait", ignore: "Avis mis de côté", heed: "Avis repris" }[what]);
    if (made.id && made.id !== id) location.hash = `#/tickets/${made.id}`; else { b.blur(); render(); }
  }));
  const toJudge = $("#judge-note");
  if (toJudge) toJudge.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = String(new FormData(toJudge).get("text") || "").trim();
    if (!text) { toast("Écris d'abord ton commentaire"); return; }
    const made = await api(`/api/tickets/${id}`, { action: "review", what: "judge", text });
    toast("Le juge reprend le travail à la bonne étape");
    if (made.id && made.id !== id) location.hash = `#/tickets/${made.id}`; else render();
  });
  const project = $("#set-project");
  if (project) project.addEventListener("change", async () => {
    await api(`/api/tickets/${id}`, { action: "set_project", project_id: project.value });
    toast(project.value ? "Rattaché au projet" : "Retiré du projet");
  });
  const msg = $("#ticket-msg");
  if (msg) msg.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = new FormData(msg).get("text");
    if (!text) return;
    const sent = await api("/api/messages", { text, ticket_id: id, author: "the owner" }); msg.reset();
    if (sent.followup) { toast("Version suivante lancée"); location.hash = `#/tickets/${sent.followup.id}`; }
  });
  const resume = $("#project-resume-form");
  if (resume) resume.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = String(new FormData(resume).get("text") || "").trim();
    if (!text) { toast("Écris la demande pour reprendre le projet"); return; }
    const action = projectInfo.resume_action || (t.status === "done" ? "followup" : "restart");
    const ok = await pressed(resume.querySelector("button"), "Création de la version…", async () => {
      const made = await api(`/api/tickets/${id}`, { action, text, author: "the owner" });
      toast("Nouvelle version de travail lancée depuis le projet existant");
      location.hash = `#/tickets/${made.id}`;
      return true;
    }, "Version lancée");
    if (!ok) toast("Reprise non lancée");
  });
  window.UsineI18n?.apply($("#main"));
}

// 16/12 (the owner): the judge and its experts; three kinds of remark, and the owner has the last word
const REMARK = { block: ["err", "Blocage"], improve: ["warn", "Amélioration"], suggest: ["", "Suggestion"] };
const DECISION = { accepted: "validé", redo: "à refaire", reservations: "livré avec des réserves" };
function reviewCard(d) {
  const r = d.review;
  if (!r) {
    return d.ticket.status === "done"
      ? `<div class="card"><h3>Relecture</h3><p class="small muted">Un juge nomme des experts qui vérifient cette livraison.</p><button id="review-start">Faire relire par des experts</button></div>`
      : "";
  }
  const remark = (i) => `<div class="small"><span class="pill ${REMARK[i.kind]?.[0] || ""}">${REMARK[i.kind]?.[1] || esc(i.kind)}</span> ${esc(i.text)}${i.argument ? `<div class="muted">${esc(i.argument)}</div>` : ""}</div>`;
  const verdicts = r.verdicts.filter((v) => v.decision).map((v) => `<div style="margin-bottom:10px"><b>Juge, passage ${v.round} : ${DECISION[v.decision] || esc(v.decision)}</b>
    ${[...(v.upheld || []).map((b) => `<div class="small">Blocage retenu (${esc(b.expert)}) : ${esc(b.text)} <span class="muted">${esc(b.judge || "")}</span></div>`),
    ...(v.rejected || []).map((b) => `<div class="small off">Blocage écarté (${esc(b.expert)}) : ${esc(b.text)} <span class="muted">${esc(b.judge || "")}</span></div>`)].join("")}</div>`).join("");
  const opinions = r.opinions.filter((o) => !o.replaced).map((o) => `<div class="opinion" data-opinion="${esc(o.task)}" style="border-top:1px solid var(--line, #333);padding:8px 0;${o.ignored ? "opacity:.5" : ""}">
    <div class="spread"><b>${esc(o.expert)}</b><span class="small">${o.status !== "succeeded" ? "n'a pas encore rendu son avis" : o.ignored ? "avis mis de côté" : o.items.some((i) => i.kind === "block") ? "ne valide pas" : "valide"}</span></div>
    ${o.remark ? `<div class="small muted">Ta remarque : ${esc(o.remark)}</div>` : ""}<div class="small muted">${esc(o.summary)}</div>${o.items.map(remark).join("")}
    ${o.status === "succeeded" ? `<div class="row" style="margin-top:6px;flex-wrap:wrap"><input type="text" placeholder="Pas d'accord ? Explique…" style="flex:1 1 100%">
      ${o.can_contest ? `<button data-review="contest" title="L'expert relit avec ton avis, puis le juge tranche">Lui renvoyer</button>` : ""}
      <button data-review="redo" title="Fait refaire avec ton texte, quel que soit son avis">Refaire quand même</button>
      <button class="ghost" data-review="${o.ignored ? "heed" : "ignore"}">${o.ignored ? "Reprendre son avis" : "Ne pas en tenir compte"}</button></div>` : ""}</div>`).join("");
  // 18/12 (the owner): a comment addressed to the judge himself; he sends the work back to the step that fits and judges again
  const toJudge = `<form id="judge-note" class="row" style="margin-top:10px;flex-wrap:wrap"><textarea name="text" rows="2" placeholder="Commentaire pour le juge (ex. les images n'ont pas été générées alors qu'elles doivent servir de base à la suite)" style="flex:1 1 100%"></textarea>
    <button class="primary" title="Le juge reprend le travail à la bonne étape, sans tout refaire, puis juge de nouveau">Envoyer au juge</button></form>`;
  return `<div class="card"><h3>Relecture</h3>${verdicts}${opinions}${toJudge}</div>`;
}

// 22/12 (the owner : « voir des choses plus précises sur ce qui est en cours, ce qui se fait vraiment, sur quoi je pourrai agir ») :
// the panel of a step reads /api/tasks/<id>/detail (model calls, live log, tries, neighbours, files, remarks) and offers the actions
// the engine really allows, each with the reason when it does not.
const SD_STATUS = { running: "en cours", succeeded: "faite", failed: "échec", blocked: "bloquée", cancelled: "annulée", ready: "prête", pending: "en attente", waiting_decision: "attend ta réponse" };
const sdSec = (s) => (s == null ? "—" : s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`);
const sdNum = (n) => (n == null ? "—" : Number(n) >= 1000 ? `${(Number(n) / 1000).toFixed(1)} k` : String(Math.round(Number(n))));
const sdKb = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} Mo` : n >= 1024 ? `${Math.round(n / 1024)} Ko` : `${n} o`);
const sdStep = (s) => `<a href="#" class="sd-link" data-goto="${esc(s.id)}"><span class="sd-dot s-${esc(s.status)}"></span>${esc(titreFr(s.title))} <span class="off">· ${esc(SD_STATUS[s.status] || s.status)}</span></a>`;

function stepActions(sd) {
  return `<div class="sd-actions">${sd.actions.map((a) => `<button class="${a.id === "cancel" ? "danger" : a.id === "note" ? "primary" : ""}" data-step-act="${a.id}" ${a.enabled ? "" : "disabled"} title="${esc(a.enabled ? a.hint : a.why)}">${esc(a.label)}</button>`).join("")}</div>
    ${sd.actions.filter((a) => !a.enabled && a.why).map((a) => `<div class="small off">${esc(a.label)} : ${esc(a.why)}</div>`).join("")}`;
}

function stepNow(sd) {
  const n = sd.now, t = sd.task, tot = n.calls_totals;
  const since = n.since ? (Date.now() - new Date(n.since).getTime()) / 1000 : null;
  const lastCall = n.calls[n.calls.length - 1];
  const rows = [];
  if (n.running) {
    rows.push(["Qui travaille", `${esc(n.component || "?")}${n.model ? ` · modèle <b>${esc(n.model)}</b>` : ""}`]);
    rows.push(["Depuis", `${sdSec(since)} (essai ${t.attempts} sur ${t.max_attempts})`]);
    if (n.progress?.total) rows.push(["Avancement", `${n.progress.done ?? 0} sur ${n.progress.total}${n.progress.step ? ` (${esc(n.progress.step)})` : ""}`]);
    rows.push(["Appels au modèle", tot.n ? `${tot.n} · ${sdNum(tot.tokens_in)} jetons lus, ${sdNum(tot.tokens_out)} écrits · ${sdSec(tot.seconds)} de calcul${tot.load_s > 5 ? ` dont ${sdSec(tot.load_s)} à charger le modèle` : ""}${tot.failed ? ` · <span class="err-t">${tot.failed} raté(s) ou coupé(s)</span>` : ""}` : "aucun encore depuis le début de cet essai"]);
    if (lastCall) rows.push(["Dernier appel", `${esc(lastCall.role)} · ${sdSec(lastCall.seconds)} · ${sdNum(lastCall.tokens_out)} jetons écrits${lastCall.ok ? "" : ` · <span class="err-t">${esc(fr(lastCall.error || "échec"))}</span>`}${lastCall.cut ? ` · <span class="err-t">réponse coupée</span>` : ""}`]);
  } else if (n.waiting) {
    rows.push(["Elle attend", esc(fr(n.waiting))]);
  } else {
    rows.push(["État", `${esc(SD_STATUS[t.status] || t.status)}${t.reason ? ` · ${esc(fr(t.reason))}` : ""}`]);
    if (n.component) rows.push(["Dernier composant", `${esc(n.component)}${n.model ? ` · ${esc(n.model)}` : ""}`]);
  }
  const log = (n.live_log || "").trim().split("\n").slice(-14).join("\n");
  return `<div class="sd-now"><dl class="kv">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>
    ${log ? `<div class="small off" style="margin-top:6px">Ce que l'étape dit en ce moment</div><pre class="sd-log">${esc(fr(log))}</pre>` : n.running ? `<div class="small off">Pas de ligne de journal en direct pour cet essai (les composants lancés avant la mise à jour n'en écrivent pas).</div>` : ""}</div>`;
}

function stepRuns(sd) {
  if (!sd.runs.length) return `<div class="empty small">Pas encore lancée.</div>`;
  const one = (r, i) => `<div class="sd-run">
    <div class="spread"><b>${esc(r.component)}</b>${pill(r.status)}</div>
    <div class="small off">${esc(when(r.started_at))} · ${sdSec(r.seconds)}${r.llm_calls ? ` · ${r.llm_calls} appels · ${sdNum(r.tokens_out)} jetons écrits` : ""}</div>
    ${r.error ? `<div class="small err-t" style="margin-top:4px">${esc(fr(r.error)).slice(0, 700)}</div>` : ""}
    ${r.log_tail ? `<details data-key="sd-log-${esc(r.id)}" ${OPEN_DETAILS.has(`sd-log-${r.id}`) ? "open" : i === 0 && r.status === "failed" ? "open" : ""}><summary class="small muted">Journal de cet essai</summary><pre class="sd-log">${esc(fr(r.log_tail))}</pre></details>` : ""}</div>`;
  const all = sd.runs.slice().reverse();
  return all.slice(0, 4).map(one).join("") + (all.length > 4 ? `<details data-key="sd-old-${esc(sd.task.id)}" ${OPEN_DETAILS.has(`sd-old-${sd.task.id}`) ? "open" : ""}><summary class="small muted">${all.length - 4} essai(s) plus ancien(s)</summary>${all.slice(4).map(one).join("")}</details>` : "");
}

function stepPanelHtml(x, sd) {
  const t = sd.task;
  const st = SD_STATUS[t.status] || t.status;
  const notes = sd.notes.map((n) => `<div class="small"><span class="pill">remarque</span> ${esc(n.text)}</div>`).join("");
  const atts = sd.attachments.map((a) => `<div class="small"><span class="pill">${esc(a.kind || "contrôleur")}</span> ${esc(a.agent || "")} ${a.text ? `<span class="muted">· ${esc(a.text)}</span>` : ""}</div>`).join("");
  const evs = sd.events.slice().reverse().slice(0, 12).map((e) => `<div class="ev"><time>${esc(new Date(e.at).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit", second: "2-digit" }))}</time><div>${say({ type: e.type, summary: e.summary, data: e.data })}</div></div>`).join("");
  return `<div class="card sd" data-sd="${esc(x.id)}"><div class="spread"><h2>${esc(titreFr(x.title))}</h2><button class="ghost" id="close-task">Retour au déroulé</button></div>
    <div class="row" style="margin:-4px 0 8px">${cap(x.capability)}<span class="pill s-${esc(t.status)}">${esc(st)}</span></div>
    <h3>En ce moment</h3>${stepNow(sd)}
    <h3 style="margin-top:14px">Agir sur cette étape</h3>${stepActions(sd)}
    <h3 style="margin-top:14px">Ses essais (${sd.runs.length})</h3>${stepRuns(sd)}
    <h3 style="margin-top:14px">Enchaînement</h3>
    <div class="small"><span class="off">Attend</span> ${sd.depends_on.length ? sd.depends_on.map(sdStep).join(" · ") : "rien : peut démarrer tout de suite"}</div>
    <div class="small" style="margin-top:4px"><span class="off">Débloque</span> ${sd.dependents.length ? sd.dependents.map(sdStep).join(" · ") : "rien (dernière étape de sa branche)"}</div>
    ${sd.artifacts.length || sd.files.length ? `<h3 style="margin-top:14px">Ce qu'elle a produit</h3>
      ${sd.artifacts.slice(0, 12).map((a) => `<div class="small"><a href="/artifacts/${esc(a.id)}" target="_blank">${esc(a.name)}</a> <span class="off">· ${esc(a.kind)} · ${sdKb(a.size)}${a.version > 1 ? ` · v${a.version}` : ""}</span></div>`).join("")}
      ${sd.artifacts.length > 12 ? `<div class="small off">… et ${sd.artifacts.length - 12} autres (voir « Productions » plus bas)</div>` : ""}
      ${sd.files.length ? `<div class="small off" style="margin-top:4px">Fichiers touchés : ${sd.files.slice(0, 14).map(esc).join(", ")}${sd.files.length > 14 ? "…" : ""}</div>` : ""}` : ""}
    ${notes || atts ? `<h3 style="margin-top:14px">Consignes et contrôleurs</h3>${notes}${atts}` : ""}
    ${evs ? `<details data-key="sd-ev-${esc(x.id)}" ${OPEN_DETAILS.has(`sd-ev-${x.id}`) ? "open" : ""} style="margin-top:12px"><summary class="small muted">Historique de l'étape</summary><div class="timeline">${evs}</div></details>` : ""}
    <details data-key="sd-tech-${esc(x.id)}" ${OPEN_DETAILS.has(`sd-tech-${x.id}`) ? "open" : ""} style="margin-top:8px"><summary class="small muted">Détails techniques</summary>
      <dl class="kv"><dt>Créée par</dt><dd>${esc(t.created_by)}</dd>${t.excluded.length ? `<dt>Écartés</dt><dd>${t.excluded.map(esc).join(", ")}</dd>` : ""}${sd.outputs_keys.length ? `<dt>Sorties</dt><dd>${sd.outputs_keys.map(esc).join(", ")}</dd>` : ""}</dl>
      ${Object.keys(x.inputs || {}).length ? `<pre>${esc(JSON.stringify(x.inputs, null, 1).slice(0, 2500))}</pre>` : ""}</details></div>`;
}

// the one place where the actions of a step are carried out (panel buttons and right-click menu)
async function stepAct(act, { taskId, ticketId, title, runningTicket, ticketPaused, after, notes }) {
  const name = titreFr(title);
  if (act === "note") {
    const text = await commentDialog({ title: name, sub: "Consigne pour cette étape : tous les modèles de la demande la liront à leur prochain appel", notes });
    if (!text) return;
    const sent = await api(`/api/tickets/${ticketId}`, { action: "comment", text, task: taskId });
    if (sent.followup) { toast("Consigne envoyée : la version suivante démarre"); location.hash = `#/versions/${sent.followup.id}`; return; }
    toast("Consigne envoyée à l'usine"); return after();
  }
  if (act === "retry") { await api(`/api/tasks/${taskId}`, { action: "retry", reset: true }); toast("Étape relancée"); return after(); }
  if (act === "skip") {
    if (!confirm(`Sauter « ${name} » ?\n\nElle sera marquée faite sans être lancée ; les étapes suivantes continuent.`)) return;
    await api(`/api/tasks/${taskId}`, { action: "skip" }); toast("Étape sautée"); return after();
  }
  if (act === "cancel") {
    if (!confirm(`Abandonner « ${name} » ?\n\nLes étapes qui en dépendent seront bloquées. Tu pourras la relancer ensuite.`)) return;
    await api(`/api/tasks/${taskId}`, { action: "cancel" }); toast("Étape abandonnée"); return after();
  }
  if (act === "pause") { await api(`/api/tickets/${ticketId}`, { action: ticketPaused ? "resume" : "pause" }); toast(ticketPaused ? "La demande reprend" : "La demande est suspendue"); return after(); }
}

function taskPanel(x, runs, d, sd) {
  if (sd) return stepPanelHtml(x, sd);
  const arts = d.artifacts.filter((a) => a.task_id === x.id);
  const deps = x.depends_on.map((id) => d.tasks.find((t) => t.id === id)?.title || id);
  const st = taskState(x, d, Object.fromEntries([[x.id, runs]]));
  const running = x.status === "running";
  const last = runs.slice(-1)[0];
  const startedAt = last?.started_at || x.started_at || x.updated_at;
  const gpu = taskGpu(d, x);
  const trace = d.events.filter((e) => e.task_id === x.id).slice(-8).reverse();
  const initialElapsed = startedAt ? Math.max(0, (Date.now() - new Date(startedAt).getTime()) / 1000) : 0;
  return `<div class="card task-panel${running ? " is-running" : ""}">
    <div class="spread task-head"><div><div class="eyebrow">${running ? '<span class="pulse-dot on"></span>Étape en cours' : "Étape"}</div><h2 class="task-title">${esc(titreFr(x.title))}</h2></div><button class="ghost" id="close-task">Retour au déroulé</button></div>
    <div class="task-state-line">${statePill(st)}<span class="small">${esc(st.long)}</span></div>
    ${taskAgentHtml(d, x)}
    ${running ? `<div class="task-live">
      ${progressHtml(taskProgress(d, x), "task-prog hero-prog")}
      <div class="task-live-meta">
        ${last?.component_id ? `<span class="task-agent"><span class="pulse-dot on"></span>${esc(last.component_id)}</span>` : ""}
        <span class="small muted" data-elapsed-start="${esc(startedAt || "")}" data-elapsed-prefix="en cours depuis">${startedAt ? `en cours depuis ${esc(dur(initialElapsed))}` : ""}</span>
        ${gpu ? `<span class="small muted">CG <b>${esc(go(gpu.mb))}</b> ${gpu.live ? "réservés" : "demandés"}</span>` : ""}
      </div></div>` : ""}
    ${trace.length ? `<div class="task-trace"><h3>Derniers signes</h3><div class="timeline">${trace.map((e) => `<div class="ev"><time>${time(e.ts)}</time><div>${say(e)}</div></div>`).join("")}</div></div>` : ""}
    <dl class="kv"><dt>Capacité</dt><dd>${cap(x.capability)}</dd>
      <dt>Agent</dt><dd>${(() => { const a = taskAgentData(d, x); if (!a || (!a.agent_id && !a.expert_profile_missing)) return `<span class="off">aucun</span>`; if (!a.agent_id) return taskAgentRun(d, x); return `${taskAgentLink(d, x, 20)} <span class="small off">${esc(taskAgentAttribution(a))}</span>`; })()}</dd>
      <dt>Dépend de</dt><dd>${deps.length ? deps.map(esc).join("<br>") : "rien : démarre tout de suite"}</dd>
      <dt>Créée par</dt><dd>${esc(x.created_by)}</dd>
      <dt>Essais</dt><dd>${x.attempts} / ${x.max_attempts}</dd>
      ${x.excluded_components.length ? `<dt>Écartés (déjà échoué)</dt><dd>${x.excluded_components.map(esc).join(", ")}</dd>` : ""}</dl>
    ${Object.keys(x.inputs).length ? `<details class="fold task-inputs"><summary><b>Entrées</b></summary><pre>${esc(JSON.stringify(x.inputs, null, 1))}</pre></details>` : ""}
    <h3>Exécutions</h3>${runs.length ? runs.map((r) => `<div style="margin-bottom:10px"><div class="spread"><span class="row" style="gap:6px">${taskAgentRun(d, x)}<span class="small off">${esc(r.component_id)}</span></span>${pill(r.status)}</div>
      <div class="small muted">Choisi car : ${esc(fr(r.selection_reason) || "—")}</div>
      <div class="small off">${when(r.started_at)} · ${dur(r.metrics?.duration_s)}</div>
      ${r.error ? `<pre>${esc(fr(r.error))}</pre>` : ""}${r.log_tail ? `<details class="fold"><summary class="small">Journal du composant</summary><pre>${esc(r.log_tail)}</pre></details>` : ""}</div>`).join("") : `<div class="empty">Pas encore lancée.</div>`}
    ${Object.keys(x.outputs).length ? `<h3>Résultat</h3><pre>${esc(JSON.stringify(x.outputs, null, 1).slice(0, 4000))}</pre>` : ""}
    ${arts.length ? `<h3>Productions</h3>${thumbs(arts)}` : ""}
    ${["failed", "blocked", "cancelled", "ready"].includes(x.status) ? `<h3 style="margin-top:12px">Relancer</h3><div class="row">
      <input type="text" id="retry-comp" placeholder="composant (facultatif)" style="flex:1"></div>
      ${typeof x.params?.prompt === "string" ? `<label class="small muted" for="retry-prompt">Consigne pour le nouvel essai</label><textarea id="retry-prompt" rows="4" style="width:100%">${esc(x.params.prompt)}</textarea>` : ""}
      ${x.capability === "deliver.package" && d.retry && d.retry.useful === false ? `<div class="small muted">Relancer ce paquet ne changerait rien : ${esc(d.retry.why)}.</div><div class="row"><button id="retry">Nouvelle tentative (même demande)</button></div><div class="small muted">Ce résultat reste enregistré comme non conforme ; la nouvelle tentative est un ticket séparé, lié à celui-ci.</div>` : `<div class="row"><button id="retry">Relancer</button></div>`}` : ""}
  </div>`;
}

// Human sentence for an event (French UI; the engine writes English summaries for logs).
function agentEventHtml(data, component) {
  const d = data || {};
  if (d.agent_id && d.agent_name) {
    const label = d.agent_role ? `${d.agent_name} — ${d.agent_role}` : d.agent_name;
    const link = `<a class="task-agent-link" href="#/agents/${encodeURIComponent(d.agent_id)}">${esc(label)}</a>`;
    return component ? `${link} <span class="off">(${esc(component)})</span>` : link;
  }
  return esc(component || "");
}
function say(e) {
  const d = e.data || {}, st = (x) => L.status[x] || x;
  switch (e.type) {
    case "message.posted": return `<b>${esc(d.author)}</b> : ${esc(d.text)}`;
    case "task.status": return `<b>${esc(titreFr(d.title || ""))}</b> : ${st(d.to)}${d.to === "failed" || d.to === "blocked" ? ` : ${esc(fr(d.reason || e.summary))}` : ""}`;
    case "run.started": return `<b>${esc(titreFr(d.title || ""))}</b> confiée à ${agentEventHtml(d, d.component)}${d.attempt > 1 ? ` (essai ${d.attempt})` : ""}${d.reason ? ` <span class="muted">car ${esc(fr(d.reason))}</span>` : ""}`;
    case "run.succeeded": return `<b>${esc(titreFr(d.title || ""))}</b> réussie par ${agentEventHtml(d, d.component)}`;
    case "run.failed": return `<b>${esc(titreFr(d.title || ""))}</b> a échoué chez ${agentEventHtml(d, d.component)} : ${esc(fr(d.error))}`;
    case "ticket.status": return `Ticket : ${st(d.from)} → ${st(d.to)}`;
    case "decision.opened": return `Question : ${esc(e.summary)}`;
    case "decision.answered": return `Décision : ${esc(e.summary)}`;
    case "plan.changed": return `Plan mis à jour (${esc(fr(e.summary))})`;
    case "task.created": return `Nouvelle tâche : ${esc(titreFr(e.summary))}`;
    case "task.waiting": return `<b>${esc(titreFr(e.summary.split(":")[0]))}</b> en file d'attente : ${esc(fr(d.reason || ""))}`;
    case "ticket.revised": return "Spécification écrite ou révisée";
    case "goal.created": return `<b>Objectif initial enregistré</b> — ${esc(e.summary)}`;
    case "goal.evaluated": return `<b>Évaluation du progrès</b> — ${esc(e.summary)}${d.decision ? ` (${esc(d.decision)})` : ""}`;
    case "goal.spawned": return `<b>Sous-objectif créé</b> — ${esc(e.summary)} : ${esc(d.justification || "")}`;
    case "goal.completed": return `<b>Objectif atteint</b> — ${esc(e.summary)}`;
    case "goal.blocked": return `<b>Boucle arrêtée</b> — ${esc(e.summary)}`;
    case "goal.delivery_ready": return `<b>Livraison prête</b> — ${esc(e.summary)}`;
    case "branch.created": return `<b>Nouvelle branche</b> — ${esc(e.summary)}`;
    case "branch.completed": return `<b>Branche terminée</b> — ${esc(e.summary)}`;
    case "branch.abandoned": return `<b>Branche abandonnée</b> — ${esc(e.summary)}`;
    default: return esc(e.summary);
  }
}

function drawEdges(tasks) {
  const svg = $("#edges"), graph = $("#graph");
  if (!svg || !graph) return;
  const box = graph.getBoundingClientRect();
  svg.setAttribute("width", box.width); svg.setAttribute("height", box.height);
  const pos = {};
  graph.querySelectorAll(".node").forEach((n) => { const r = n.getBoundingClientRect(); pos[n.dataset.task] = { x: r.left - box.left + r.width / 2, top: r.top - box.top, bottom: r.bottom - box.top }; });
  let paths = "";
  for (const t of tasks) for (const dep of t.depends_on) {
    const a = pos[dep], b = pos[t.id];
    if (!a || !b) continue;
    const my = (a.bottom + b.top) / 2;
    paths += `<path d="M${a.x},${a.bottom} C${a.x},${my} ${b.x},${my} ${b.x},${b.top - 4}" fill="none" stroke="#c9884f" stroke-opacity=".55" stroke-width="1.5" marker-end="url(#arrow)"/>`;
  }
  svg.innerHTML = `<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="#c9884f" fill-opacity=".7"/></marker></defs>${paths}`;
}
window.addEventListener("resize", () => { if (parseRoute()[0] === "ticketView") scheduleLiveRefresh(true); });

// ------------------------------------------------------------------ 3a. journal (16/12)
// What the factory decided, delivered, was blocked on and changed. Not the activity: « suivre l'autonomie réelle de l'Usine ».
const JOURNAL_CATS = [["", "Tout"], ["delivered", "Livré"], ["decided", "Décidé"], ["blocked", "Bloqué"], ["changed", "Changé"]];
const JOURNAL_ICON = { delivered: "✓", decided: "◆", blocked: "✕", changed: "↻" };
const jq = () => (state.journalQ = state.journalQ || { category: "", actor: "" });
const hmLocal = (iso) => new Date(iso).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
const dayLocal = (iso) => new Date(iso).toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" });

function journalRow(e) {
  const rep = e.count > 1 ? `<span class="jr-count" title="Premier : ${esc(new Date(e.first_at).toLocaleString("fr-FR"))}">×${e.count}</span>` : "";
  const env = e.kind_label ? `<span class="pill s-pending" title="Panne de l'environnement, pas du travail">${esc(e.kind_label)}</span>` : "";
  return `<div class="jr-row jr-${esc(e.category)}">
    <span class="jr-time">${esc(hmLocal(e.at))}</span><span class="jr-dot" title="${esc((JOURNAL_CATS.find((c) => c[0] === e.category) || [])[1] || "")}">${JOURNAL_ICON[e.category] || "•"}</span>
    <span class="jr-t"><span class="jr-actor">${esc(e.actor)}</span> <a class="jr-link" href="${esc(e.href)}"><b>${esc(e.title)}</b></a> ${rep}${env}${e.detail ? `<details class="jr-trace"><summary>Voir la trace</summary><div class="jr-detail small">${esc(e.detail)}</div></details>` : ""}</span></div>`;
}

function journalList(entries) {
  if (!entries.length) return `<div class="empty">Rien à afficher pour ce filtre.</div>`;
  let day = "", html = "";
  for (const e of entries) {
    const d = dayLocal(e.at);
    if (d !== day) { day = d; html += `<div class="jr-day">${esc(d)}</div>`; }
    html += journalRow(e);
  }
  return html;
}

async function journal() {
  const q = jq();
  const limit = state.journalLimit || 50;
  const qs = new URLSearchParams({ ...(q.category ? { category: q.category } : {}), ...(q.actor ? { actor: q.actor } : {}), limit: String(limit) }).toString();
  const [d, all] = await Promise.all([api(`/api/journal${qs ? `?${qs}` : ""}`), q.category || q.actor ? api("/api/journal?limit=1") : null]);
  const s = (all || d).summary;
  const tabs = JOURNAL_CATS.map(([k, label]) => `<button class="jr-tab${q.category === k ? " on" : ""}" data-cat="${k}">${label}${k ? ` <span class="small off">${s.counts[k]}</span>` : ""}</button>`).join("");
  const actors = `<select id="jr-actor"><option value="">Tous les acteurs</option>${s.actors.map((a) => `<option value="${esc(a)}"${q.actor === a ? " selected" : ""}>${esc(a)}</option>`).join("")}</select>`;
  $("#main").innerHTML = `<h1>Journal</h1>
    <p class="muted">Ce que l'usine a décidé, livré, ce qui l'a bloquée et ce qui a changé, sans le détail technique (il reste sur la page de chaque ticket). Un sujet bloqué plusieurs fois n'apparaît qu'une fois, avec son nombre.</p>
    <div class="card"><div class="spread jr-bar"><div class="row">${tabs}</div>${actors}</div>
      <div class="jr-list">${journalList(d.entries)}</div>
      <div class="row" style="margin-top:8px">${d.entries.length >= limit ? `<button class="ghost small" id="jr-more">Afficher ${50} entrées de plus</button>` : ""}<span class="small off">${d.entries.length} entrée(s) affichée(s)${d.entries.length >= limit ? " — les plus récentes d'abord" : ""}</span></div></div>`;
  document.querySelectorAll(".jr-tab").forEach((b) => b.addEventListener("click", () => { jq().category = b.dataset.cat; state.journalLimit = 50; journal(); }));
  $("#jr-actor").addEventListener("change", (e) => { jq().actor = e.target.value; state.journalLimit = 50; journal(); });
  $("#jr-more")?.addEventListener("click", (e) => { e.currentTarget.disabled = true; state.journalLimit = limit + 50; journal(); });
}
setInterval(() => liveTick("journal", 20000), 5000);

// ------------------------------------------------------------------ 3. agent profiles

const AGENT_STATUS_FR = {
  hypothesis: "hypothèse", experimented: "expérimentée", validated: "validée",
  reusable: "réutilisable", contested: "contestée", rejected: "rejetée",
};
const agentStatusPill = (s) => `<span class="pill s-${esc(s)}">${esc(AGENT_STATUS_FR[s] || s || "?")}</span>`;
const agentDate = (s) => esc(String(s || "").slice(0, 16).replace("T", " "));

function agentMethodsHtml(profile) {
  const methods = profile.methods || [];
  if (!methods.length) return `<div class="empty">Aucune méthode pour cette fiche.</div>`;
  return methods.map((m) => {
    const evidence = (m.evidence || []).map((e) => `${e.ticket_id} (${e.credited === false ? "non créditée" : e.success ? "réussie" : "échec"})`).join(" · ");
    return `<div class="card">
      <div class="row"><b>${esc(m.title || m.method_id)}</b> ${agentStatusPill(m.status)}</div>
      <div class="small muted">${esc(m.method_id)}${m.skill_doc ? ` · ${esc(m.skill_doc)}` : ""}</div>
      <p>${esc(m.summary || "")}</p>
      <div class="small"><b>Conditions :</b> ${esc((m.conditions || []).join(" ; "))}</div>
      <div class="small muted">${(m.evidence || []).length} preuve(s)${evidence ? ` — ${esc(evidence)}` : ""}</div>
    </div>`;
  }).join("");
}

async function agents(arg) {
  if (arg && window.UsineEquipe?.agentDetail) return window.UsineEquipe.agentDetail(arg);
  const main = $("#main");
  if (arg) {
    const d = await api(`/api/agent-profiles/${encodeURIComponent(arg)}`);
    if (!d) {
      main.innerHTML = `<h1>Agents</h1><div class="card empty">Fiche d’agent introuvable.</div>`;
      return;
    }
    const p = d.profile;
    const missions = (p.missions || []).map((m) =>
      `<div class="row"><span class="small">${esc(m.ticket_id)}</span> ${m.success ? "✓" : "✗"} <span class="small muted">${esc((m.method_ids_used || []).join(", "))}</span></div>`
    ).join("") || `<div class="empty">Aucune mission observée.</div>`;
    const history = (d.history || []).map((r) =>
      `<tr><td>v${esc(r.revision)}</td><td>${agentStatusPill(r.status)}</td><td>${esc(r.change?.kind || "")}</td><td>${esc(r.change?.summary || "")}</td><td class="small muted">${agentDate(r.updated_at)}</td></tr>`
    ).join("");
    const pr = d.progression || {};
    const addedMethods = (pr.added_methods || []).map((m) => `<li>${esc(m.title || m.claim_id)} <span class="small muted">(${esc(m.status || "")})</span></li>`).join("");
    const progressionCard = pr.from_revision ? `<div class="card"><h2>Progression depuis la fiche initiale</h2>
      <div class="row" style="gap:1.5rem;flex-wrap:wrap">
        <span>v${esc(pr.from_revision)} → <b>v${esc(pr.to_revision)}</b></span>
        <span>${agentStatusPill(pr.initial_status)} → ${agentStatusPill(pr.current_status)}</span>
        <span>Méthodes : <b>${esc(pr.initial_method_count)} → ${esc(pr.current_method_count)}</b></span>
        <span>Missions : <b>${esc(pr.initial_missions)} → ${esc(pr.current_missions)}</b> (${esc(pr.successful_missions || 0)} réussie(s))</span>
        <span>Manques : <b>${esc(pr.gaps_initial)} → ${esc(pr.gaps_current)}</b></span>
      </div>
      ${addedMethods ? `<h3>Méthodes ajoutées depuis le départ</h3><ul>${addedMethods}</ul>` : `<p class="small muted">Aucune méthode ajoutée depuis la fiche initiale.</p>`}
      ${(pr.gaps_closed || []).length ? `<div class="small"><b>Manques résolus :</b> ${esc(pr.gaps_closed.join(", "))}</div>` : ``}
    </div>` : ``;
    const agentIdent = d.identity || {};
    const agentTitle = agentIdent.name ? `${agentIdent.name} — ${agentIdent.role || p.profession?.title || ""}` : (p.profession?.title || p.agent_id);
    main.innerHTML = `<p><a href="#/fiches">← Retour aux fiches des agents</a></p>
      <h1>${esc(agentTitle)}</h1>${systemTabs("agents")}
      <div class="card">
        <div class="row"><b>${esc(p.agent_id)}</b> ${agentStatusPill(p.status)} <span class="small muted">v${esc(p.revision)}</span></div>
        <p>${esc(p.profession?.mandate || "")}</p>
        <div class="small"><b>Capacités requises :</b> ${esc((p.required_capabilities || []).join(", ") || "—")}</div>
        <div class="small"><b>Compétences manquantes :</b> ${esc((d.skill_gaps?.missing || []).join(", ") || "aucune")}</div>
        ${(p.gaps || []).length ? `<div class="small"><b>Manques :</b> ${esc(p.gaps.join(", "))}</div>` : ""}
        <button type="button" class="ghost small" id="agent-specialize">Spécialiser</button>
      </div>
      ${progressionCard}
      <h2>Méthodes</h2>${agentMethodsHtml(p)}
      <div class="card"><h2>Missions observées</h2>${missions}</div>
      <div class="card"><h2>Historique des révisions</h2>
        <table><thead><tr><th>Révision</th><th>Statut</th><th>Type</th><th>Changement</th><th>Date</th></tr></thead><tbody>${history}</tbody></table>
      </div>`;
    const specBtn = document.getElementById("agent-specialize");
    if (specBtn) specBtn.addEventListener("click", async () => {
      const specialties = prompt("Spécialités séparées par des virgules", (p.specialties || []).join(", "));
      if (specialties === null) return;
      const caps = prompt("Capacités requises séparées par des virgules", (p.required_capabilities || []).join(", "));
      if (caps === null) return;
      try {
        await api(`/api/agent-profiles/${encodeURIComponent(arg)}/specialize`, {
          specialties: specialties.split(",").map((x) => x.trim()).filter(Boolean),
          required_capabilities: caps.split(",").map((x) => x.trim()).filter(Boolean), by: "dashboard",
        });
        await agents(arg);
      } catch (e) { toast(String(e.message || e)); }
    });
    return;
  }
  const data = await api("/api/agent-profiles");
  const profiles = data?.profiles || [];
  main.innerHTML = `<h1>Agents</h1>${systemTabs("agents")}
    <p class="muted">Fiches d’agent fondées sur les preuves. Une méthode n’est validée que par des missions réussies, attribuées et indépendantes.</p>
    <button class="ghost small" id="agent-new">＋ Créer un agent</button>
    ${profiles.length ? profiles.map((p) => `<a class="card" style="display:block" href="#/agents/${encodeURIComponent(p.agent_id)}">
      <div class="row"><b>${esc(p.agent_name ? `${p.agent_name} — ${p.agent_role || p.profession?.title || ""}` : (p.profession?.title || p.agent_id))}</b> ${agentStatusPill(p.status)} <span class="small muted">v${esc(p.revision)}</span></div>
      <div class="small muted">${esc(p.agent_id)} · ${esc(p.profession?.mandate || "")}</div>
      <div class="small">${(p.methods || []).length} méthode(s) · ${(p.missions || []).length} mission(s) observée(s)</div>
    </a>`).join("") : `<div class="card empty">Aucune fiche d’agent. Crée-la avec la CLI : usine agent-profile create …</div>`}`;
  const newBtn = document.getElementById("agent-new");
  if (newBtn) newBtn.addEventListener("click", async () => {
    const agentId = prompt("Identifiant de l'agent (a-z0-9_-)"); if (!agentId) return;
    const title = prompt("Titre du métier"); if (!title) return;
    const mandate = prompt("Mandat de l'agent"); if (!mandate) return;
    const profession = prompt("Identifiant de profession", agentId) || agentId;
    const specialties = prompt("Spécialités séparées par des virgules", "") || "";
    const caps = prompt("Capacités requises séparées par des virgules", "") || "";
    try {
      await api("/api/agent-profiles", { agent_id: agentId, title, mandate, profession_id: profession,
        specialties: specialties.split(",").map((x) => x.trim()).filter(Boolean),
        required_capabilities: caps.split(",").map((x) => x.trim()).filter(Boolean) });
      await agents();
    } catch (e) { toast(String(e.message || e)); }
  });
}
setInterval(() => liveTick("agents", 20000), 5000);

// ------------------------------------------------------------------ 3. components

// ------------------------------------------------------------------ 3. Galaxie des compétences : registre central + connecteurs MCP
// La carte est entièrement construite par le serveur à partir du registre (galaxy.build) :
// aucune liste de fournisseurs ou de compétences n'est codée ici. Tout nouveau composant ou
// serveur MCP découvert apparaît donc sans toucher à ce fichier.
const GALAXY_STATE = { data: null, index: null, cy: null, env: "all", view: "carte", selected: null, busy: false, pending: null };
const GALAXY_TABS = [["carte", "Carte"], ["competences", "Compétences"], ["connecteurs", "Connecteurs MCP"]];
let galaxyTimer = null;
const GALAXY_ROLE = { provider: "Fournisseur", connector: "Connecteur MCP", skill: "Compétence", tool: "Outil MCP" };
const GALAXY_STATE_FR = {
  active: "actif", empty: "aucun fournisseur", available: "disponible", unavailable: "indisponible",
  disabled: "désactivé", not_checked: "non vérifié", configured: "configuré, non testé", detected: "détecté, non configuré",
  missing: "introuvable", ready: "prête",
};
function galaxyTone(state) {
  return ["available", "ready", "active"].includes(state) ? "ok" : ["unavailable", "disabled", "missing"].includes(state) ? "no" : "wait";
}
function galaxyPill(state) {
  return `<span class="gal-pill gal-${galaxyTone(state)}">${esc(GALAXY_STATE_FR[state] || state || "—")}</span>`;
}
function galaxyIndex(g) {
  const by = (arr, key) => Object.fromEntries((arr || []).map((x) => [typeof key === "function" ? key(x) : x[key], x]));
  return {
    providers: by(g.providers, "id"), connectors: by(g.connectors, "id"), servers: by(g.servers, "id"),
    skills: by(g.skills, "name"), tools: by(g.tools, (t) => `${t.server}:${t.name}`), nodes: by(g.graph.nodes, "id"),
  };
}
function galaxyEnvName(g, id) {
  const p = (g.providers || []).find((x) => x.id === id);
  return p ? p.name : id;
}

async function components(arg, arg2, tab) {
  clearTimeout(galaxyTimer);
  GALAXY_STATE.view = GALAXY_TABS.some(([k]) => k === tab) ? tab : "carte";
  const main = $("#main");
  if (!GALAXY_STATE.data) main.innerHTML = `<div class="empty"><span class="spin"></span> Lecture de la galaxie des compétences…</div>`;
  try {
    const g = await api("/api/galaxy");
    galaxyRender(g);
    await renderSkillProposals();
    await renderSkillVersions();
  } catch (e) {
    if (isStale(e)) throw e;
    main.innerHTML = `<div class="card tri tri-problem"><h2>La galaxie n’a pas pu être lue</h2><p>${esc(e.message || e)}</p><button class="ghost" id="galaxy-retry">Réessayer</button></div>`;
    const b = $("#galaxy-retry"); if (b) b.onclick = () => components();
  }
}

async function renderSkillProposals() {
  const box = $("#skill-proposals");
  if (!box) return;
  const data = await api("/api/skill-proposals").catch(() => ({ proposals: [] }));
  const proposals = data?.proposals || [];
  if (!proposals.length) return;
  box.innerHTML = `<div class="card"><h2>Propositions SKILL.md à relire</h2>
    <p class="small muted">Ces propositions ne sont pas encore utilisées par le Planner. Approuve-les pour les ajouter à la bibliothèque, ou rejette-les.</p>
    ${proposals.map((p) => `<div style="border-top:1px solid var(--line);padding:0.8rem 0">
      <b>${esc(p.name)}</b> <span class="small muted">· source ${esc(p.source_run || "—")}</span>
      <div>${esc(p.description || "")}</div>
      <div class="small">Outils : ${esc((p.tools || []).join(", ") || "—")} · artefacts : ${esc((p.artifacts || []).slice(0, 6).join(", ") || "—")}</div>
      <details><summary>Lire la proposition</summary><pre style="white-space:pre-wrap">${esc(p.instructions || "")}</pre></details>
      <button class="ghost" data-skill-proposal="approve" data-name="${esc(p.name)}">Approuver</button>
      <button class="ghost" data-skill-proposal="reject" data-name="${esc(p.name)}">Rejeter</button>
    </div>`).join("")}</div>`;
  box.querySelectorAll("[data-skill-proposal]").forEach((b) => b.addEventListener("click", async () => {
    const action = b.dataset.skillProposal, name = b.dataset.name;
    b.disabled = true;
    try {
      await api(`/api/skill-proposals/${encodeURIComponent(name)}/${action}`, { by: "dashboard", reason: action === "reject" ? "rejetée depuis le dashboard" : "" });
      await renderSkillProposals();
      await components();
    } catch (e) { b.disabled = false; alert(String(e.message || e)); }
  }));
}

async function renderSkillVersions() {
  const box = $("#skill-versions");
  if (!box) return;
  const data = await api("/api/skill-docs").catch(() => ({ skills: [] }));
  const docs = data?.skills || [];
  if (!docs.length) return;
  const current = box.querySelector("#skill-version-name")?.value || docs[0].name;
  const chosen = docs.some((d) => d.name === current) ? current : docs[0].name;
  const info = await api(`/api/skills/${encodeURIComponent(chosen)}/versions`).catch(() => null);
  const vs = info?.versions || [];
  let diff = null;
  if (vs.length > 1) {
    diff = await api(`/api/skills/${encodeURIComponent(chosen)}/compare`, { from: vs[vs.length - 2].version, to: vs[vs.length - 1].version }).catch(() => null);
  }
  box.innerHTML = `<div class="card"><h2>Historique et comparaison des skills</h2>
    <select id="skill-version-name">${docs.map((d) => `<option value="${esc(d.name)}" ${d.name === chosen ? "selected" : ""}>${esc(d.name)}</option>`).join("")}</select>
    ${vs.length ? `<table class="small"><thead><tr><th>Version</th><th>Description</th><th>Approuvée</th><th></th></tr></thead><tbody>
      ${vs.map((v) => `<tr><td>v${esc(v.version)}</td><td>${esc(v.description)}</td><td>${esc(v.approved_by || "—")}</td><td>${Number(v.version) < Number(vs[vs.length - 1].version) ? `<button class="ghost small" data-skill-restore="${esc(v.version)}">Restaurer</button>` : ""}</td></tr>`).join("")}
    </tbody></table>` : `<div class="small muted">Aucune version archivée.</div>`}
    ${diff && Object.keys(diff.changes || {}).length ? `<details><summary>Comparer v${esc(vs[vs.length - 2].version)} → v${esc(vs[vs.length - 1].version)}</summary><pre class="small" style="white-space:pre-wrap">${esc(JSON.stringify(diff.changes, null, 2))}</pre></details>` : ""}
  </div>`;
  const sel = $("#skill-version-name"); if (sel) sel.onchange = () => renderSkillVersions();
  box.querySelectorAll("[data-skill-restore]").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try {
      await api(`/api/skills/${encodeURIComponent(chosen)}/rollback`, { version: Number(b.dataset.skillRestore), by: "dashboard" });
      await renderSkillVersions();
      await components();
    } catch (e) { b.disabled = false; alert(String(e.message || e)); }
  }));
}

// La première lecture déclenche en fond l'introspection MCP si le TTL est dépassé (5 à 20 s).
// On réinterroge /api/galaxy toutes les 1,5 s SANS reconstruire la carte tant que c'est en cours :
// seule la petite ligne d'état change, puis un rendu unique a lieu quand les serveurs ont répondu.
function galaxyWatchRefresh() {
  clearTimeout(galaxyTimer);
  const g = GALAXY_STATE.data;
  if (!g || !g.refreshing_mcp) return;
  const gen = navGen;
  galaxyTimer = setTimeout(async () => {
    if (gen !== navGen || parseRoute()[0] !== "components") return;
    try {
      const g2 = await api("/api/galaxy");
      if (gen !== navGen) return;
      if (g2.refreshing_mcp) {
        const st = $("#galaxy-refresh-state"); if (st) st.textContent = "Lecture des serveurs MCP en cours…";
        galaxyWatchRefresh();
      } else if ($("#galaxy-mcp-dialog[open]")) {
        GALAXY_STATE.pending = g2; // ne pas détruire le formulaire en cours de saisie
      } else {
        galaxyRender(g2);
      }
    } catch (e) {
      if (isStale(e)) return;
      galaxyWatchRefresh();
    }
  }, 1500);
}

function galaxyHead(g) {
  const c = g.counts;
  const tabs = tabBar(GALAXY_TABS.map(([key, label]) => ({
    key, label, href: hashOf("/components", { tab: key === "carte" ? "" : key }),
    n: key === "competences" ? c.skills : key === "connecteurs" ? c.servers : null,
  })), GALAXY_STATE.view);
  return `<div class="galaxy-head">
    <div><div class="eyebrow">CARTOGRAPHIE VIVANTE</div><h1>Galaxie des compétences</h1>
      <p class="muted galaxy-sub">Chaque constellation est un environnement de fournisseurs. Les étoiles sont les compétences du registre central ; chaque trait est une disponibilité ou une exposition réelle, jamais une décoration.</p></div>
    <div class="galaxy-actions">
      <div class="galaxy-count"><b>${c.skills_ready} / ${c.skills}</b><span>compétences disponibles</span></div>
      <button class="ghost" id="galaxy-refresh" title="Réinterroger les serveurs MCP et reconstruire la carte">↻ Actualiser</button>
      <button class="ghost" id="galaxy-add-mcp" title="Déclarer un serveur MCP : ses outils deviennent des compétences du registre">＋ Connecteur MCP</button>
    </div>
  </div>
  ${systemTabs("components")}${tabs}
  <div class="galaxy-facts small muted">
    <span><b>${c.connectors_usable}</b>/${c.connectors} connecteurs actifs</span>
    <span><b>${c.servers}</b> serveur${c.servers > 1 ? "s" : ""} MCP</span>
    <span><b>${c.tools_available}</b>/${c.tools} outils MCP disponibles</span>
    <span><b>${c.skills_missing}</b> compétence${c.skills_missing > 1 ? "s" : ""} sans fournisseur</span>
    <span class="off">Dernière lecture ${esc(String(g.generated_at || "").slice(11, 19))}</span>
    ${g.refreshing_mcp ? `<span id="galaxy-refresh-state" class="gal-refreshing"><span class="spin"></span> Lecture des serveurs MCP en cours…</span>` : ""}
  </div>`;
}

function galaxyToolbar(g) {
  const filters = [["all", "Toutes"], ...g.providers.map((p) => [p.id, p.name])];
  return `<div class="network-toolbar galaxy-toolbar">
    <div class="galaxy-legend">
      <span><i class="gleg leg-provider"></i>fournisseur</span>
      <span><i class="gleg leg-skill"></i>compétence</span>
      <span><i class="gleg leg-tool"></i>outil MCP</span>
      <span><i class="gleg leg-line"></i>relation réelle</span>
    </div>
    <div class="network-filters">${filters.map(([id, label]) => `<button class="ghost network-filter gal-filter ${GALAXY_STATE.env === id ? "on" : ""}" data-galaxy-env="${esc(id)}">${esc(label)}</button>`).join("")}</div>
  </div>`;
}

function galaxyListHtml(g, which = "all") {
  const skillRows = g.skills.map((s) => `<tr><td><b>${cap(s.name)}</b><div class="small off">${esc(s.origin || "")}${s.category ? " · " + esc(s.category) : ""}${(s.engines || []).length ? " · " + s.engines.map(esc).join("/") : ""}</div></td><td>${galaxyPill(s.state)}</td><td class="small">${s.envs.map((e) => esc(galaxyEnvName(g, e))).join(" · ") || '<span class="off">—</span>'}</td><td class="small">${s.providers.map((p) => `${esc(p.component)}${p.runs ? ` <span class="off">${p.successes}/${p.runs}</span>` : ""}${p.usable ? "" : ` <span class="off">(${esc(p.why_not || "indisponible")})</span>`}`).join("<br>") || '<span class="off">personne</span>'}</td><td class="small">${s.tools.map((t) => `${esc(t.tool)}<span class="off"> · ${esc(t.server)}</span>`).join("<br>") || '<span class="off">—</span>'}</td></tr>`).join("");
  const connRows = g.connectors.map((c) => `<tr><td><b>${esc(c.name)}</b><div class="small off">${esc(c.id)} · ${esc(c.kind)} · ${esc(c.adapter)}</div>${c.description ? `<div class="small muted">${esc(c.description)}</div>` : ""}</td><td>${esc(galaxyEnvName(g, c.env))}</td><td>${galaxyPill(c.state)}<div class="small off">${esc(c.availability || "")}</div></td><td class="small">${c.skills.map(cap).join("<br>")}</td><td class="small">${c.runs ? `${c.successes}/${c.runs}` : '<span class="off">jamais utilisé</span>'}<div class="small off">${esc((c.qualification && c.qualification.state) || "non testé")}</div></td><td><button class="ghost small" data-galaxy-check="${esc(c.id)}">Tester</button>${c.removable ? `<button class="ghost small danger" data-galaxy-remove="${esc(c.id)}">Retirer</button>` : ""}</td></tr>`).join("");
  const toolRows = g.tools.map((t) => `<tr><td><b>${esc(t.name)}</b></td><td>${esc(t.server_name)}</td><td>${galaxyPill(t.state)}</td><td class="small">${esc(t.description || "")}</td><td class="small">${t.skills.map(cap).join("<br>") || '<span class="off">—</span>'}</td><td class="small off">${esc(t.inputs.join(", ")) || "—"}</td></tr>`).join("");
  const knowHow = (g.know_how || []).map((h) => `<div><b>${esc(h.title)}</b> ${h.ready ? '<span class="small muted">prêt</span>' : `<span class="small off">il manque ${h.lacking.map(esc).join(", ")}</span>`}</div>`).join("");
  const gaps = Object.entries(g.gaps || {});
  const gapRows = gaps.map(([name, gap]) => `<div class="small"><b>${esc(name)}</b> <span class="off">— ${(gap.reasons || []).slice(0, 1).map(esc).join("") || "aucun fournisseur"}</span></div>`).join("");
  const skillsCard = `<div class="card"><h2>Compétences <span class="small off">${g.skills.length}</span></h2>
      <p class="small muted">Chaque ligne vient de <code>skills.catalogue()</code> : état réel, fournisseurs déclarés, outils MCP qui l’exposent et résultat des essais.</p>
      <table><thead><tr><th>Compétence</th><th>État</th><th>Constellation</th><th>Fournisseurs</th><th>Outils MCP</th></tr></thead><tbody>${skillRows}</tbody></table></div>`;
  const connsCard = `<div class="card"><h2>Connecteurs et fournisseurs <span class="small off">${g.connectors.length}</span></h2>
      <table><thead><tr><th>Connecteur</th><th>Environnement</th><th>État</th><th>Compétences</th><th>Essais</th><th>Actions</th></tr></thead><tbody>${connRows}</tbody></table></div>`;
  const toolsCard = `<div class="card"><h2>Outils MCP découverts <span class="small off">${g.tools.length}</span></h2>
      ${g.tools.length ? `<table><thead><tr><th>Outil</th><th>Serveur</th><th>État</th><th>Description</th><th>Compétences</th><th>Paramètres</th></tr></thead><tbody>${toolRows}</tbody></table>` : '<p class="small muted">Aucun serveur MCP connecté. Clique « ＋ Connecteur MCP » pour en déclarer un : ses outils seront lus par le protocole MCP et ajoutés au registre.</p>'}</div>`;
  const knowledge = `<div class="g2 grid"><div class="card"><h2>Savoir-faire</h2><div class="list">${knowHow || '<span class="small off">Aucun.</span>'}</div></div>
      <div class="card"><h2>Lacunes</h2><div class="list">${gapRows || '<span class="small off">Aucune lacune connue.</span>'}</div></div></div>`;
  const candRows = (g.candidates || []).map((c) => `<tr><td><b>${esc(c.name)}</b><div class="small off">${esc(c.source)}</div></td><td class="small">${esc((c.command || [c.url || ""]).join(" ").slice(0, 80))}</td><td class="small">${c.adoptable ? "l’usine peut le brancher seule" : esc(c.why)}</td></tr>`).join("");
  const missionRows = (g.missions || []).map((m) => `<tr><td><b>${esc(m.name)}</b><div class="small off">${esc(m.id)}</div></td><td class="small">${esc(m.daily ? "chaque jour " + m.daily : m.every_s ? "toutes les " + m.every_s + " s" : "une fois")}</td><td class="small">${esc(m.next_at || "—")}</td><td class="small">${m.runs} · ${esc(m.last_ticket || "—")}</td><td>${m.enabled ? galaxyPill("available") : galaxyPill("unavailable")}</td></tr>`).join("");
  const discoveryCard = `<div class="card"><h2>Serveurs MCP trouvés sur ce PC <span class="small off">${(g.candidates || []).length}</span></h2>
      ${candRows ? `<table><thead><tr><th>Serveur</th><th>Lancement</th><th>Usine</th></tr></thead><tbody>${candRows}</tbody></table>` : '<p class="small muted">Aucun serveur MCP non connecté dans les fichiers de configuration connus.</p>'}</div>
    <div class="card"><h2>Missions planifiées <span class="small off">${(g.missions || []).length}</span></h2>
      ${missionRows ? `<table><thead><tr><th>Mission</th><th>Rythme</th><th>Prochain lancement</th><th>Lancées · dernier ticket</th><th>État</th></tr></thead><tbody>${missionRows}</tbody></table>` : '<p class="small muted">Aucune mission planifiée (<code>usine mission add</code>).</p>'}</div>`;
  if (which === "competences") return skillsCard + knowledge;
  if (which === "connecteurs") return connsCard + toolsCard + discoveryCard;
  return skillsCard + connsCard + toolsCard + knowledge + discoveryCard;
}

function galaxyMcpDialog() {
  return `<dialog id="galaxy-mcp-dialog" class="galaxy-dialog">
    <form id="galaxy-mcp-form" method="dialog">
      <div class="spread"><h2>Connecter un serveur MCP</h2><button type="button" class="ghost" id="galaxy-mcp-close" aria-label="Fermer">✕</button></div>
      <p class="small muted">L’Usine démarre le serveur, lit sa liste d’outils par le protocole MCP et ajoute chaque outil au registre comme compétence. Sans correspondance explicite, une compétence est nommée <code>mcp.&lt;serveur&gt;.&lt;outil&gt;</code> avec la description fournie par le serveur. Tu peux aussi choisir un nom normalisé (ex. <code>media.musique=generate_music</code>).</p>
      <div class="galaxy-form-grid">
        <label>Nom du connecteur<input name="name" required maxlength="120" placeholder="Studio Musique"></label>
        <label>Identifiant (optionnel)<input name="id" maxlength="60" placeholder="mcp.musique"></label>
      </div>
      <label>Description<input name="description" maxlength="600" placeholder="Ce que ce serveur sait faire"></label>
      <label>Commande — un argument par ligne (serveur local, stdio)<textarea name="command" rows="3" placeholder="python&#10;C:/chemin/serveur_mcp.py"></textarea></label>
      <label>… ou adresse d’un serveur MCP HTTP (Streamable HTTP)<input name="url" placeholder="http://127.0.0.1:8189/mcp"></label>
      <label>Variable d’environnement qui contient le jeton (optionnel, jamais le jeton lui-même)<input name="token_env" placeholder="MON_JETON_MCP"></label>
      <div class="galaxy-form-grid">
        <label>Dossier de travail (optionnel)<input name="cwd" placeholder="C:/chemin"></label>
        <label>Variables d’environnement (optionnel, NOM=valeur par ligne)<textarea name="env" rows="2"></textarea></label>
      </div>
      <label>Correspondances de compétences (optionnel, nom.de.competence=outil par ligne)<textarea name="tools" rows="2" placeholder="media.musique=generate_music"></textarea></label>
      <div id="galaxy-mcp-error" class="galaxy-form-error" hidden></div>
      <div class="row nr-actions"><button type="button" class="ghost" id="galaxy-mcp-cancel">Annuler</button><button type="submit" class="primary" id="galaxy-mcp-submit">Connecter et découvrir</button></div>
    </form>
  </dialog>`;
}

function galaxyRender(g) {
  if (GALAXY_STATE.cy) { try { GALAXY_STATE.cy.destroy(); } catch (e) { /* déjà détruit */ } GALAXY_STATE.cy = null; }
  GALAXY_STATE.data = g;
  GALAXY_STATE.index = galaxyIndex(g);
  GALAXY_STATE.pending = null;
  if (GALAXY_STATE.selected && !GALAXY_STATE.index.nodes[GALAXY_STATE.selected]) GALAXY_STATE.selected = null;
  if (!g.providers.some((p) => p.id === GALAXY_STATE.env)) GALAXY_STATE.env = "all";
  const view = GALAXY_STATE.view;
  const graph = view === "carte" ? `${galaxyToolbar(g)}
    <div id="galaxy-graph-view">
      <div class="galaxy-layout">
        <div class="galaxy-stage"><div id="cy-network" class="cy-network galaxy-cy" role="application" aria-label="Graphe des compétences"></div>
          <div class="galaxy-hint small">Molette : zoom · glisser : se déplacer · clic sur un nœud : détails · survol : libellé</div>
          <button class="ghost galaxy-fit small" id="galaxy-fit" title="Recentrer la carte">⤢ Recentrer</button>
        </div>
        <aside class="galaxy-inspector" id="network-inspector"></aside>
      </div>
    </div>` : "";
  const list = view === "carte" ? "" : `<div id="galaxy-list-view">${galaxyListHtml(g, view)}</div>`;
    $("#main").innerHTML = `${galaxyHead(g)}<div id="skill-proposals"></div><div id="skill-versions"></div>${graph}${list}${galaxyMcpDialog()}`;
  galaxyBindChrome(g);
  if (view === "carte") galaxyDrawGraph(g);
  galaxyInspectorShow(GALAXY_STATE.selected);
  galaxyWatchRefresh();
}

function galaxyApplyPending() {
  const g = GALAXY_STATE.pending;
  if (!g || parseRoute()[0] !== "components") return;
  GALAXY_STATE.pending = null;
  galaxyRender(g);
}

function galaxyBindChrome(g) {
  $("#galaxy-refresh").onclick = async () => {
    const b = $("#galaxy-refresh"); if (b.disabled) return;
    b.disabled = true; const label = b.textContent; b.textContent = "Actualisation…";
    try { const g2 = await api("/api/galaxy/refresh", {}); toast("Galaxie actualisée depuis le registre"); galaxyRender(g2); }
    catch (e) { b.disabled = false; b.textContent = label; }
  };
  $("#galaxy-add-mcp").onclick = () => {
    const dlg = $("#galaxy-mcp-dialog"); $("#galaxy-mcp-error").hidden = true;
    if (typeof dlg.showModal === "function") dlg.showModal(); else dlg.setAttribute("open", "");
    setTimeout(() => { const n = $("#galaxy-mcp-form").elements.name; if (n) n.focus(); }, 30);
  };
  const close = () => { $("#galaxy-mcp-dialog").close(); galaxyApplyPending(); };
  $("#galaxy-mcp-close").onclick = close; $("#galaxy-mcp-cancel").onclick = close;
  $("#galaxy-mcp-form").addEventListener("submit", galaxySubmitMcp);
  document.querySelectorAll(".gal-filter").forEach((b) => b.addEventListener("click", () => {
    GALAXY_STATE.env = b.dataset.galaxyEnv;
    document.querySelectorAll(".gal-filter").forEach((x) => x.classList.toggle("on", x === b));
    galaxyApplyFilter();
  }));
  const list = $("#galaxy-list-view");
  if (list) list.addEventListener("click", async (e) => {
    const check = e.target.closest("[data-galaxy-check]");
    if (check) { await galaxyTestComponent(check.dataset.galaxyCheck, check); return; }
    const rem = e.target.closest("[data-galaxy-remove]");
    if (rem) await galaxyRemoveConnector(rem.dataset.galaxyRemove, rem);
  });
  // délégation pour les liens internes à l'inspecteur (son contenu est réécrit à chaque sélection)
  $("#network-inspector")?.addEventListener("click", async (e) => {
    const link = e.target.closest("[data-galaxy-node]");
    if (link) { galaxySelect(link.dataset.galaxyNode); return; }
    const test = e.target.closest("[data-galaxy-test]");
    if (test) { await galaxyTestSkill(test.dataset.galaxyTest, test); return; }
    const rem = e.target.closest("[data-galaxy-remove]");
    if (rem) await galaxyRemoveConnector(rem.dataset.galaxyRemove, rem);
  });
}

async function galaxySubmitMcp(e) {
  e.preventDefault();
  const form = e.currentTarget, fd = new FormData(form), btn = $("#galaxy-mcp-submit"), errBox = $("#galaxy-mcp-error");
  errBox.hidden = true;
  const command = String(fd.get("command") || "").split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  const env = {}, tools = {};
  for (const line of String(fd.get("env") || "").split(/\r?\n/)) { const i = line.indexOf("="); if (i > 0) env[line.slice(0, i).trim()] = line.slice(i + 1).trim(); }
  for (const line of String(fd.get("tools") || "").split(/\r?\n/)) { const i = line.indexOf("="); if (i > 0) tools[line.slice(0, i).trim()] = line.slice(i + 1).trim(); }
  const body = { name: String(fd.get("name") || "").trim(), description: String(fd.get("description") || "").trim(), command };
  const url = String(fd.get("url") || "").trim(); if (url) { body.url = url; delete body.command; }
  const tokenEnv = String(fd.get("token_env") || "").trim(); if (tokenEnv && url) body.token_env = tokenEnv;
  const id = String(fd.get("id") || "").trim(); if (id) body.id = id;
  const cwd = String(fd.get("cwd") || "").trim(); if (cwd) body.cwd = cwd;
  if (Object.keys(env).length) body.env = env;
  if (Object.keys(tools).length) body.tools = tools;
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = "Connexion et découverte…";
  try {
    const r = await api("/api/mcp/servers", body);
    const n = ((r.introspection && r.introspection.tools) || []).length;
    toast(`Connecteur ${r.id} connecté — ${n} outil(s) découvert(s)`);
    $("#galaxy-mcp-dialog").close();
    GALAXY_STATE.selected = `connector:${r.id}`;
    const g = await api("/api/galaxy");
    galaxyRender(g);
  } catch (err) {
    errBox.textContent = err.message || String(err); errBox.hidden = false;
    btn.disabled = false; btn.textContent = label;
  }
}

// Cytoscape (~750 Ko) n'est plus chargé avec la page : uniquement à l'ouverture de l'onglet Carte.
const CY_VENDOR = "20261221-nav";
let cyLoader = null;
function loadScript(src) {
  return new Promise((ok, bad) => {
    const s = document.createElement("script");
    s.src = src; s.async = false;
    s.onload = () => ok(); s.onerror = () => bad(new Error("script illisible : " + src));
    document.head.appendChild(s);
  });
}
function ensureCytoscape() {
  if (window.cytoscape && window.cytoscapeFcose) return Promise.resolve();
  if (!cyLoader) cyLoader = (async () => {
    for (const f of ["cytoscape.min.js", "layout-base.js", "cose-base.js", "cytoscape-fcose.js"]) await loadScript(`/static/vendor/${f}?v=${CY_VENDOR}`);
  })().catch((e) => { cyLoader = null; throw e; });
  return cyLoader;
}

async function galaxyDrawGraph(g) {
  const host = $("#cy-network");
  if (!host) return;
  host.innerHTML = `<div class="empty"><span class="spin"></span> Positionnement de la carte…</div>`;
  try { await ensureCytoscape(); } catch (e) { if (host.isConnected) host.innerHTML = `<div class="empty">Cytoscape.js n’a pas pu être chargé : ${esc(e.message || e)}</div>`; return; }
  if (GALAXY_STATE.data !== g || !host.isConnected) return;
  host.innerHTML = "";
  cytoscape.use(cytoscapeFcose);
  const elements = [
    ...g.graph.nodes.map((n) => ({ data: { ...n } })),
    ...g.graph.edges.map((e) => ({ data: { ...e } })),
  ];
  const style = [
    { selector: "node", style: { "font-family": "Segoe UI, system-ui, sans-serif", "background-color": "data(color)", "background-opacity": 0.95, "border-width": 0, width: 11, height: 11, label: "", "overlay-opacity": 0, "z-index": 10 } },
    { selector: "node[role='provider']", style: { shape: "round-rectangle", label: "data(label)", color: "#f2fbff", "font-size": 12, "font-weight": 700, "text-halign": "center", "text-valign": "center", "text-wrap": "wrap", "text-max-width": 110, width: 118, height: 42, "background-color": "#0c1726", "background-opacity": 0.95, "border-width": 1.5, "border-color": "data(color)", "underlay-color": "data(color)", "underlay-opacity": 0.15, "underlay-padding": 12, "underlay-shape": "round-rectangle", "z-index": 20 } },
    { selector: "node[role='connector']", style: { shape: "round-rectangle", label: "data(label)", color: "#fff6dd", "font-size": 11, "font-weight": 600, "text-wrap": "wrap", "text-max-width": 126, "text-halign": "center", "text-valign": "center", width: 144, height: 40, "background-color": "#1b1608", "background-opacity": 0.96, "border-width": 1.5, "border-color": "data(color)", "underlay-color": "data(color)", "underlay-opacity": 0.18, "underlay-padding": 10, "underlay-shape": "round-rectangle", "z-index": 18 } },
    { selector: "node[role='skill']", style: { width: 12, height: 12, "border-width": 1.5, "border-color": "#ffffff", "border-opacity": 0.25, "underlay-color": "data(color)", "underlay-opacity": 0.28, "underlay-padding": 7, "z-index": 12 } },
    { selector: "node[role='tool']", style: { shape: "diamond", width: 11, height: 11, "background-color": "data(color)", "border-width": 1, "border-color": "#3a2a05", "z-index": 11 } },
    { selector: "node[role='skill'].hovered, node[role='skill']:selected, node[role='tool'].hovered, node[role='tool']:selected", style: { label: "data(label)", "font-size": 11, color: "#f4fbff", "text-background-color": "#06101c", "text-background-opacity": 0.94, "text-background-padding": 4, "text-border-opacity": 0, "text-valign": "bottom", "text-halign": "center", "text-margin-y": 6 } },
    { selector: "node[state='unavailable'], node[state='disabled'], node[state='missing']", style: { opacity: 0.45 } },
    { selector: "node[state='empty']", style: { opacity: 0.32, "border-style": "dashed" } },
    { selector: "node[role='tool'][state='detected']", style: { opacity: 0.6 } },
    { selector: "node.hovered", style: { "border-color": "#ffffff", "border-opacity": 0.9 } },
    { selector: "node.sel", style: { "border-width": 2, "border-color": "#ffffff", "border-opacity": 1, "underlay-opacity": 0.42 } },
    { selector: "edge", style: { width: 1, "line-color": "#7ac8ff", "line-opacity": 0.28, "curve-style": "bezier", "target-arrow-shape": "none", "overlay-opacity": 0 } },
    { selector: "edge[kind='hosts']", style: { "line-color": "#fbbf24", "line-opacity": 0.3 } },
    { selector: "edge[kind='exposes']", style: { "line-color": "#fbbf24", "line-opacity": 0.3 } },
    { selector: "edge[kind='implements']", style: { "line-color": "#ffd166", "line-opacity": 0.55 } },
    { selector: "edge[state='unavailable'], edge[state='missing']", style: { "line-style": "dashed", "line-opacity": 0.18 } },
    { selector: ".dim", style: { opacity: 0.08 } },
    { selector: ".faded", style: { opacity: 0.045 } },
  ];
  const cy = cytoscape({
    container: host, elements, style, minZoom: 0.25, maxZoom: 3,
    layout: { name: "fcose", quality: "proof", randomize: true, animate: false, fit: true, padding: 46, nodeRepulsion: 16000, idealEdgeLength: 125, edgeElasticity: 0.18, nestingFactor: 0.2, gravity: 0.18, gravityRange: 3.8, numIter: 2600, tile: true, tilingPaddingVertical: 60, tilingPaddingHorizontal: 60, nodeDimensionsIncludeLabels: false },
  });
  GALAXY_STATE.cy = cy;
  cy.on("tap", "node", (e) => galaxySelect(e.target.id()));
  cy.on("tap", (e) => { if (e.target === cy) galaxySelect(null); });
  cy.on("mouseover", "node", (e) => e.target.addClass("hovered"));
  cy.on("mouseout", "node", (e) => e.target.removeClass("hovered"));
  $("#galaxy-fit").onclick = () => cy.animate({ fit: { padding: 54 }, duration: 320 });
  galaxyApplyFilter();
  if (GALAXY_STATE.selected) galaxySelect(GALAXY_STATE.selected); else galaxyHighlight();
}

function galaxyApplyFilter() {
  const cy = GALAXY_STATE.cy; if (!cy) return;
  const env = GALAXY_STATE.env;
  cy.batch(() => {
    cy.nodes().forEach((n) => {
      const ok = env === "all" || n.data("env") === env || (n.data("envs") || []).includes(env);
      n.toggleClass("faded", !ok);
    });
    cy.edges().forEach((e) => e.toggleClass("faded", e.source().hasClass("faded") || e.target().hasClass("faded")));
  });
}

function galaxyHighlight() {
  const cy = GALAXY_STATE.cy; if (!cy) return;
  cy.batch(() => {
    cy.elements().removeClass("dim");
    cy.nodes().removeClass("sel");
    const id = GALAXY_STATE.selected; if (!id) return;
    const n = cy.getElementById(id); if (!n.length) return;
    n.addClass("sel");
    cy.elements().difference(n.closedNeighborhood()).addClass("dim");
  });
}

function galaxySelect(id) {
  GALAXY_STATE.selected = id || null;
  const cy = GALAXY_STATE.cy;
  if (cy) {
    cy.batch(() => { cy.elements().unselect(); if (id) { const n = cy.getElementById(id); if (n.length) n.select(); } });
  }
  galaxyHighlight();
  galaxyInspectorShow(GALAXY_STATE.selected);
}

function galaxyInspectorShow(id) {
  const box = $("#network-inspector"); if (!box) return;
  const g = GALAXY_STATE.data, ix = GALAXY_STATE.index; if (!g || !ix) return;
  if (!id) {
    box.innerHTML = `<span class="small off">Sélectionne un nœud</span><b>Provenance et relations</b>
      <span class="small muted">La carte vient du registre central : ${g.counts.connectors} connecteurs, ${g.counts.skills} compétences, ${g.counts.servers} serveur(s) MCP et ${g.counts.tools} outil(s) découvert(s).</span>
      <span class="small muted">Clique un fournisseur (constellation), une compétence (étoile), un connecteur MCP ou un outil (losange) pour comprendre ce que l’Usine sait faire, avec qui et par quel outil.</span>
      <span class="small off">Les libellés des petits nœuds s’affichent au survol ; la molette zoome, le glisser déplace la carte.</span>`;
    return;
  }
  if (id.startsWith("env:")) {
    const p = ix.providers[id.slice(4)]; if (!p) return;
    const conns = p.connectors.map((cid) => ix.connectors[cid]).filter(Boolean);
    box.innerHTML = `<span class="small network-origin">CONSTELLATION · ${esc(p.title || p.id)}</span>
      <div class="insp-title"><b>${esc(p.name)}</b> ${galaxyPill(p.state)}</div>
      <span class="small muted">${esc(p.description)}</span>
      <div class="small"><b>${conns.length}</b> connecteur(s) · <b>${p.skills_ready.length}</b>/${p.skills.length} compétence(s) prête(s)</div>
      <div class="insp-block"><div class="insp-label">Connecteurs de cette constellation</div>${conns.map((c) => c.env === "mcp"
        ? `<button class="insp-row" data-galaxy-node="connector:${esc(c.id)}"><b>${esc(c.name)}</b> ${galaxyPill(c.state)}<span class="small off">${esc(c.availability || "")}</span></button>`
        : `<div class="insp-row"><b>${esc(c.name)}</b> ${galaxyPill(c.state)}<span class="small off">${esc(c.availability || "")}</span></div>`).join("") || '<span class="small off">Aucun fournisseur configuré pour cet environnement.</span>'}</div>
      <div class="insp-block"><div class="insp-label">Compétences</div><div class="small">${p.skills.map((n) => `<button class="gal-link" data-galaxy-node="skill:${esc(n)}">${esc(n)}</button>`).join(" · ") || "—"}</div></div>`;
    return;
  }
  if (id.startsWith("skill:")) {
    const s = ix.skills[id.slice(6)]; if (!s) return;
    box.innerHTML = `<span class="small network-origin">COMPÉTENCE · ${esc(s.origin || "")}</span>
      <div class="insp-title"><b>${cap(s.name)}</b> ${galaxyPill(s.state)}${s.operational ? ' <span class="small gal-ok">● opérationnelle (exécution réussie)</span>' : ''}</div>
      <span class="small muted">${esc(s.description || "Compétence déclarée dans le registre.")}</span>
      <div class="insp-block"><div class="insp-label">Fournisseurs</div>${s.providers.map((p) => `<div class="insp-prov"><b>${esc(p.component)}</b> ${p.usable ? '<span class="small gal-ok">● disponible</span>' : `<span class="small gal-no">● ${esc(p.why_not || "indisponible")}</span>`}<div class="small off">${esc(p.origin || "")} · ${esc(p.kind)}${p.runs ? ` · ${p.successes}/${p.runs} réussites` : ""}${p.qualification && p.qualification.state ? ` · ${esc(p.qualification.state)}` : ""}</div></div>`).join("") || '<span class="small off">Aucun fournisseur : c’est une lacune.</span>'}</div>
      ${s.tools.length ? `<div class="insp-block"><div class="insp-label">Outils MCP associés</div>${s.tools.map((t) => `<div class="small"><button class="gal-link" data-galaxy-node="tool:${esc(t.server)}:${esc(t.tool)}">${esc(t.tool)}</button> <span class="off">sur ${esc(t.server)}</span></div>`).join("")}</div>` : ""}
      ${s.sources && s.sources.length ? `<div class="small muted">Source d’acquisition connue : ${s.sources.map(esc).join(", ")}</div>` : ""}
      <button class="primary small galaxy-test" data-galaxy-test="${esc(s.name)}">Tester cette compétence</button>`;
    return;
  }
  if (id.startsWith("tool:")) {
    const rest = id.slice(5), key = rest.replace(":", ":"); // clé serveur:outil
    const t = ix.tools[rest] || Object.values(ix.tools).find((x) => `${x.server}:${x.name}` === rest); if (!t) return;
    box.innerHTML = `<span class="small network-origin">OUTIL MCP · ${esc(t.server_name)}</span>
      <div class="insp-title"><b>${esc(t.name)}</b> ${galaxyPill(t.state)}</div>
      <span class="small muted">${esc(t.description || "Outil exposé par le serveur MCP.")}</span>
      <div class="insp-block"><div class="insp-label">États</div><div class="small">${t.detected ? '<span class="gal-ok">● détecté</span>' : '<span class="gal-no">● absent de la découverte</span>'} · ${t.configured ? '<span class="gal-ok">● configuré</span>' : '<span class="off">○ non configuré</span>'} · ${t.tested ? '<span class="gal-ok">● testé</span>' : '<span class="off">○ non testé</span>'} · ${t.available ? '<span class="gal-ok">● disponible</span>' : '<span class="off">○ indisponible</span>'} · ${t.operational ? '<span class="gal-ok">● opérationnel (exécution réussie)</span>' : '<span class="off">○ pas encore exécuté avec succès</span>'}</div></div>
      <div class="insp-block"><div class="insp-label">Paramètres exposés</div><div class="small">${t.inputs.map((x) => `<code>${esc(x)}</code>`).join(", ") || '<span class="off">aucun paramètre déclaré</span>'}</div></div>
      <div class="insp-block"><div class="insp-label">Compétences servies</div>${t.skills.map((n) => `<button class="gal-link" data-galaxy-node="skill:${esc(n)}">${esc(n)}</button>`).join("<br>") || '<span class="small off">Aucune : détecté mais non configuré.</span>'}</div>
      ${t.tested && t.available ? "" : `<button class="ghost small" data-galaxy-test="${esc(t.skills[0] || "")}">Tester via sa compétence</button>`}`;
    return;
  }
  if (id.startsWith("connector:")) {
    const c = ix.connectors[id.slice(10)]; if (!c) return;
    const m = c.mcp || {};
    const srv = m.server || {};
    box.innerHTML = `<span class="small network-origin">CONNECTEUR MCP · ${esc(c.env.toUpperCase())}</span>
      <div class="insp-title"><b>${esc(c.name)}</b> ${galaxyPill(c.state)}</div>
      <span class="small small off">${esc(c.id)} · ${esc(c.kind)}</span>
      <span class="small muted">${esc(c.description || "")}</span>
      <div class="insp-block"><div class="insp-label">Disponibilité</div><div class="small">${esc(c.availability || "")}</div><div class="small off">${c.qualification && c.qualification.state ? `qualification : ${esc(c.qualification.state)}${c.qualification.at ? ` (${esc(String(c.qualification.at).slice(0, 16).replace("T", " "))})` : ""}` : "jamais testé"}</div></div>
      ${m.command ? `<div class="insp-block"><div class="insp-label">Serveur</div><div class="small">${esc(srv.name || c.name)}${srv.version ? ` v${esc(srv.version)}` : ""}${srv.protocol ? ` · protocole ${esc(srv.protocol)}` : ""}</div><div class="small off">dernière découverte : ${esc(String(m.last_refresh || "").slice(11, 19) || "jamais")}${m.stale ? " · outils précédents (serveur muet)" : ""}</div>${m.error ? `<div class="small gal-no">${esc(m.error)}</div>` : ""}</div>` : ""}
      <div class="insp-block"><div class="insp-label">Outils exposés (${(m.tools_count || 0)})</div>${g.tools.filter((t) => t.server === c.id).map((t) => `<button class="insp-row" data-galaxy-node="tool:${esc(t.server)}:${esc(t.name)}"><b>${esc(t.name)}</b> ${galaxyPill(t.state)}</button>`).join("") || '<span class="small off">Aucun outil découvert.</span>'}</div>
      <div class="insp-block"><div class="insp-label">Compétences fournies</div><div class="small">${c.skills.map((n) => `<button class="gal-link" data-galaxy-node="skill:${esc(n)}">${esc(n)}</button>`).join(" · ") || "—"}</div></div>
      ${c.removable ? `<button class="ghost small danger" data-galaxy-remove="${esc(c.id)}">Retirer ce connecteur</button>` : ""}`;
  }
}

async function galaxyTestSkill(name, btn) {
  if (!name) return;
  const label = btn.textContent; btn.disabled = true; btn.textContent = "Test en cours…";
  try {
    const r = await api(`/api/skills/${encodeURIComponent(name)}/test`, {});
    const detail = (r.tested && r.tested[0] && !r.tested[0].ok) ? ` — ${r.tested[0].detail || r.tested[0].component}` : "";
    toast(r.ok ? `Test réussi : ${name}` : `Test échoué : ${name}${detail}`);
    const g = await api("/api/galaxy");
    galaxyRender(g);
  } catch (e) { btn.disabled = false; btn.textContent = label; }
}

async function galaxyTestComponent(cid, btn) {
  const label = btn.textContent; btn.disabled = true; btn.textContent = "Test…";
  try {
    await api(`/api/components/${encodeURIComponent(cid)}`, { check: true });
    toast(`Connecteur testé : ${cid}`);
    galaxyRender(await api("/api/galaxy"));
  } catch (e) { btn.disabled = false; btn.textContent = label; }
}

async function galaxyRemoveConnector(cid, btn) {
  if (!confirm(`Retirer le connecteur MCP « ${cid} » ?\n\nSes compétences découvertes disparaîtront du registre et du Planner.`)) return;
  const label = btn.textContent; btn.disabled = true; btn.textContent = "Retrait…";
  try {
    await api(`/api/mcp/servers/${encodeURIComponent(cid)}/remove`, {});
    toast(`Connecteur ${cid} retiré`);
    if (GALAXY_STATE.selected && GALAXY_STATE.selected.includes(cid)) GALAXY_STATE.selected = null;
    galaxyRender(await api("/api/galaxy"));
  } catch (e) { btn.disabled = false; btn.textContent = label; }
}

// ------------------------------------------------------------------ 3a. ComfyUI: start it, see the workflows (18/12)

const WF_GIVES = { "3d": "un modèle 3D", image: "une image", video: "une vidéo", unknown: "un résultat non identifié" };
const WF_TRAIT = { textured: "texturé", uv: "dépliage UV", coloured: "en couleur", normal_map: "carte de normales", grey: "gris, sans couleur ni texture" };
function wfDoes(p) {
  if (!p) return "";
  const takes = (p.takes || []).includes("image") ? "à partir d'une image" : (p.takes || []).includes("text") ? "à partir d'un texte" : "";
  const traits = (p.traits || []).map((t) => WF_TRAIT[t] || t).join(", ");
  return `Fabrique ${WF_GIVES[p.gives] || p.gives} ${takes}${traits ? ` (${traits})` : ""}${p.needs_several_views ? " ; demande plusieurs vues de l'objet" : ""}.`;
}
function explorationCard(x) {
  if (!x) return "";
  const rows = (x.standings || []).map((s, i) => `<tr><td>${i + 1}</td><td><b>${esc(s.title)}</b></td><td>${s.accepted}/${s.similar} <span class="small muted">sur ce genre de demande</span></td><td class="small">${s.measured_files ? `${s.measured_files} fichier(s) mesuré(s)` : `<span class="muted">aucun fichier mesuré</span>`}</td><td class="small muted">${esc(s.why)}</td></tr>`).join("");
  const todo = (x.to_try || []).map((t) => `<div class="small"><b>${esc(t.workflow)}</b> <span class="muted">${esc(t.reason)}</span></div>`).join("") || `<span class="small muted">Rien : chaque workflow a assez de verdicts récents.</span>`;
  const last = (x.recent || []).slice().reverse().map((r) => `<div class="small muted">${esc(r.at.replace("T", " "))} · ${esc(r.workflow)} <span class="off">(${esc(r.reason)})</span></div>`).join("");
  return `<div class="card"><div class="spread"><h2>Classement 3D constaté par l'usine</h2>
      <button class="ghost" id="explo-toggle" data-on="${x.active}">${x.active ? "Désactiver les essais de nuit" : "Activer les essais de nuit"}</button></div>
    <p class="small muted">Ce classement n'est pas écrit dans le code : il vient des verdicts du juge et de ce que contiennent vraiment les fichiers produits, les plus récents comptant le plus.
      ${x.active ? `La nuit (${esc(x.window)}), quand l'usine n'a rien d'autre à faire, elle rejoue une vraie demande passée avec le workflow qui manque le plus de verdicts (un nouveau d'abord).` : "Les essais de nuit sont désactivés."}</p>
    <table><thead><tr><th>#</th><th>Workflow</th><th>Verdicts acceptés</th><th>Mesures</th><th>Pourquoi</th></tr></thead><tbody>${rows || `<tr><td colspan="5" class="empty">Aucun.</td></tr>`}</tbody></table>
    <h3>Encore à essayer</h3>${todo}${last ? `<h3>Derniers essais de nuit</h3>${last}` : ""}</div>`;
}

async function comfyui() {
  const d = await api("/api/comfyui");
  const state_ = d.alive ? `<span class="pill s-succeeded">ComfyUI tourne</span> <span class="small muted">${esc(d.url)}</span>` : `<span class="pill s-failed">ComfyUI est arrêté</span>`;
  const btn = d.alive ? `<a class="ghost" href="${esc(d.url)}" target="_blank" rel="noopener">Ouvrir ComfyUI</a><button class="ghost" id="comfy-restart" title="Arrête puis relance le serveur ComfyUI">Redémarrer ComfyUI</button>` : d.installed ? `<button class="primary" id="comfy-start">Lancer ComfyUI</button>` : `<span class="small off">ComfyUI n'est pas installé dans ${esc(d.dir)}</span>`;
  const usable = d.workflows.filter((w) => w.state === "usable");
  const others = d.workflows.filter((w) => w.state !== "usable");
  const row = (w) => {
    const p = w.profile || {};
    const models = (p.models || []).map((m) => `<div class="small ${(p.missing_models || []).includes(m) ? "err" : "muted"}">${(p.missing_models || []).includes(m) ? "✗ manquant" : "✓ installé"} : ${esc(m)}</div>`).join("") || `<span class="small muted">aucun fichier de modèle chargé</span>`;
    const learnt = w.trials ? `<b>${w.accepted}/${w.trials}</b> <span class="small muted">acceptés par le juge</span>` : `<span class="small muted">jamais essayé</span>`;
    const imgs = (w.inputs || []).length ? `<div class="small muted">${w.inputs.length} entrée(s) image : ${w.inputs.map((x) => esc(x.key)).join(", ")}</div>` : "";
    return `<tr><td><b>${esc(w.title)}</b><div class="small off">${esc(w.name)}</div></td>
      <td class="small">${esc(wfDoes(p))}${imgs}</td>
      <td>${p.available === false ? `<span class="pill s-failed">modèles manquants</span>` : `<span class="pill s-succeeded">prêt</span>`}${models}</td>
      <td>${learnt}</td></tr>`;
  };
$("#main").innerHTML = `<h1>ComfyUI</h1>${systemTabs("comfyui")}
    <div class="card"><div class="spread"><div>${state_}<div class="small muted" style="margin-top:4px">Dossier ${esc(d.dir)}. Lancer ComfyUI ne génère rien : seule l'usine envoie des travaux, un à la fois, sur la carte graphique.</div></div><div class="row">${btn}</div></div>${clearButtons()}<div id="comfy-msg" class="small"></div></div>
    <div class="card"><h2>Workflows utilisables par l'usine <span class="small off">(${usable.length})</span></h2>
      <table><thead><tr><th>Workflow</th><th>Ce qu'il fait</th><th>Modèles</th><th>Constaté par l'usine</th></tr></thead><tbody>${usable.map(row).join("") || `<tr><td colspan="4" class="empty">Aucun.</td></tr>`}</tbody></table></div>
    ${explorationCard(d.exploration)}
    ${others.length ? `<div class="card"><h2>Existants mais non utilisables <span class="small off">(${others.length})</span></h2><table><tbody>${others.map((w) => `<tr><td><b>${esc(w.name)}</b></td><td class="small muted">${esc(w.why_not)}</td></tr>`).join("")}</tbody></table></div>` : ""}`;
  const tg = $("#explo-toggle");
  if (tg) tg.addEventListener("click", async () => { await api("/api/comfyui/exploration", { active: tg.dataset.on !== "true" }); comfyui(); });
  const rb = $("#comfy-restart");
  if (rb) rb.addEventListener("click", async () => {
    rb.disabled = true;
    try {
      const probe = await api("/api/comfyui/restart", {});
      if (probe.needs_confirmation) {
        const q = probe.queue, busy = [...(probe.busy || []), ...(probe.media && probe.media.titre ? [probe.media.titre] : [])].map((x) => `« ${x} »`).join(", ");
        if (!confirm(`ComfyUI est occupé : ${q.running} calcul(s) en cours et ${q.waiting} en file.${busy ? `\n${busy} sera mis en pause.` : ""}\nLe redémarrer coupe ce travail. Redémarrer quand même ?`)) return;
      }
      await pressed(rb, "Redémarrage (jusqu'à 5 min)…", async () => { const r = await api("/api/comfyui/restart", { confirm: true }); return r.alive; }, "ComfyUI a redémarré");
      comfyui();
    } catch (err) { console.error(err); } finally { rb.disabled = false; }
  });
  const b = $("#comfy-start");
  if (b) b.addEventListener("click", async () => { await pressed(b, "Démarrage (jusqu'à 5 min)…", async () => { const r = await api("/api/comfyui/start", {}); return r.alive; }, "ComfyUI tourne"); comfyui(); });
}

// ------------------------------------------------------------------ 3b. models

let MIN_SAMPLE_SHOWN = 20; // updated from the API each time the page opens
const pct = (x) => `${Math.round(x * 100)} %`;
const DUR = (s) => (s == null ? "" : s < 1 ? (s <= 0 ? "non mesurée" : "< 1 s") : s < 90 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${String(Math.round(s % 60)).padStart(2, "0")}`);
const TIME = (r) => (r && r.median_s != null ? ` <span class="small muted" title="Durée médiane d'un essai${r.tokens_s != null ? `, ${r.tokens_s} jetons/s` : ""}">⏱ ${DUR(r.median_s)}</span>` : "");
const RATE = (r) => (r ? `<b>${pct(r.rate)}</b> <span class="small muted">${r.successes}/${r.trials} · ${pct(r.low)}–${pct(r.high)}</span>${r.low_sample ? ` <span class="pill s-blocked" title="Moins de ${MIN_SAMPLE_SHOWN} essais : à confirmer par un nouveau banc">échantillon faible</span>` : ""}${TIME(r)}` : `<span class="muted">jamais mesuré ici</span>`);
const CLAIM = (r) => (r ? `<b>${pct(r.rate)}</b> <span class="small muted">${esc(r.model)} · ${esc(r.harness || "banc inconnu")} · ${r.reported_by === "independent" ? "indépendant" : "annoncé par l'éditeur"}</span>` : `<span class="muted">aucune donnée publiée saisie</span>`);

// « X » et « X:latest » sont le même modèle ; les quantifications (-q3, etc.) restent séparées.
function mergeLatest(models) {
  const byName = new Map();
  for (const m of models || []) {
    const name = String(m.model).replace(/:latest$/, "");
    const cur = byName.get(name);
    if (!cur) { byName.set(name, { ...m, model: name, by_role: [...(m.by_role || [])] }); continue; }
    for (const x of m.by_role || []) {
      const i = cur.by_role.findIndex((y) => y.role === x.role && y.source === x.source);
      if (i < 0) cur.by_role.push(x);
      else if ((x.trials || 0) > (cur.by_role[i].trials || 0)) cur.by_role[i] = x;
    }
  }
  return [...byName.values()];
}
const ROLE_FR = {
  coder: ["Développeur", "écrit le code de chaque ticket (avec Aider)"],
  planner: ["Planificateur", "transforme une demande en étapes ; prépare aussi les tickets de code"],
  writer: ["Rédacteur", "écrit la consigne détaillée d'un ticket et les contenus (storyboard, textes)"],
  architect: ["Architecte", "fait le plan technique avant le code : fichiers à toucher, étapes, risques"],
  reviewer: ["Relecteur", "relit le changement et le plan, répond ok ou ko avec les problèmes"],
  decomposer: ["Découpeur", "redécoupe une demande trop grosse en demandes plus petites"],
  ui_tester: ["Testeur d'écran", "regarde la capture de l'écran du ticket (modèle qui voit les images)"],
  judge: ["Juge du test", "vérifie qu'un test de ticket est juste avant de s'en servir"],
};
const NOTE_FR = {
  "no model chosen and never measured": "Aucun modèle choisi et jamais mesuré.",
  "never measured here": "Jamais mesuré ici.",
  "bench file not found: no local measurement is shown": "Aucun fichier de mesures du développeur trouvé : aucune mesure locale affichée.",
};
// Les avertissements du comparateur viennent du serveur en anglais et contiennent des chiffres : traduits ici par motif.
function noteFr(x) {
  if (NOTE_FR[x]) return NOTE_FR[x];
  let m;
  if ((m = /^best local result for '(.+)' rests on only (\d+) trials: re-bench before switching$/.exec(x))) return `Le meilleur résultat local (${m[1]}) ne repose que sur ${m[2]} essais : refaire un banc avant de changer de modèle.`;
  if ((m = /^'(.+)' (clearly|probably) beats the selected '(.+)' locally \((\d+)% of (\d+) against (\d+)% of (\d+)\)$/.exec(x))) return `${m[1]} fait ${m[2] === "clearly" ? "nettement" : "probablement"} mieux que le modèle choisi ${m[3]} sur mes mesures (${m[4]} % sur ${m[5]} essais contre ${m[6]} % sur ${m[7]}).`;
  if ((m = /^selected model '(.+)' has no local measurement for role '(.+)'$/.exec(x))) return `Le modèle choisi (${m[1]}) n'a aucune mesure locale pour le rôle « ${(ROLE_FR[m[2]] || [m[2]])[0]} ».`;
  if ((m = /^'(.+)' is claimed best \((\d+)%, (.+)\) but was never measured here: re-bench$/.exec(x))) return `${m[1]} est annoncé meilleur (${m[2]} %, ${m[3]}) mais n'a jamais été mesuré ici : refaire un banc.`;
  if ((m = /^'(.+)' is claimed best and also beats the selected model locally$/.exec(x))) return `${m[1]} est annoncé meilleur et fait aussi mieux que le modèle choisi sur mes mesures.`;
  return x;
}
const whereFr = (w) => (w === "models" ? "réglé dans usine.toml, section [models]" : w === "platform_default" ? "valeur par défaut de la plateforme" : w === "loop_default" ? "valeur par défaut de la boucle de tickets" : w.startsWith("project:") ? `clé ${w.split(":")[2]} du projet ${w.split(":")[1]}` : w);

const MODELS_TABS = [["roles", "Par rôle"], ["modeles", "Par modèle"], ["bancs", "Bancs d'essai"]];

async function models(arg, arg2, tab) {
  const active = MODELS_TABS.some(([k]) => k === tab) ? tab : "roles";
  const [d, jobs] = await Promise.all([api("/api/models"), api("/api/models/bench")]);
  MIN_SAMPLE_SHOWN = d.min_sample ?? MIN_SAMPLE_SHOWN;
  let eff = {};
  d.available = []; d.switchable_roles = []; d.bench_roles = [];
  if (active === "roles") {
    const [av, effective] = await Promise.all([
      api("/api/models/available"),
      api("/api/models/effective").catch((e) => { if (isStale(e)) throw e; return {}; }), // ce que la boucle appelle vraiment, par projet et rôle
    ]);
    eff = effective;
    d.available = av.models; d.switchable_roles = av.switchable_roles; d.bench_roles = ["coder"];
  }
  if (active === "roles" || active === "bancs") state.projects = await api("/api/projects?resume=1"); // le bouton bench a besoin des projets à boucle
  const roleCard = (r) => {
    // 15/12: the role's name in French and what it does; the model really called even when [models] says nothing
    const info = ROLE_FR[r.role] || [r.role, ""];
    const head = `<h2>${esc(info[0])} <span class="small off">${esc(r.role)}</span></h2>${info[1] ? `<div class="small muted">${esc(info[1])}</div>` : ""}`;
    if (!r.selected && !r.measured && r.note) return `<div class="card">${head}<div class="muted">${esc(NOTE_FR[r.note] || r.note)}</div></div>`;
    const warn = (r.incongruities || []).map((x) => `<div class="result err small">⚠ ${esc(noteFr(x))}</div>`).join("");
    const canSwitch = (d.switchable_roles || []).includes(r.role);
    const canBench = (d.bench_roles || []).includes(r.role);
    const options = (d.available || []).map((m) => `<option value="${esc(m)}"${m === r.selected ? " selected" : ""}>${esc(m)}</option>`).join("");
    const controls = (canSwitch || canBench) ? `<div class="row" style="margin:8px 0">
        ${canSwitch ? `<select data-model-for="${esc(r.role)}">${options || `<option value="">(Ollama ne répond pas : saisir le nom)</option>`}</select>
        <button class="primary" data-switch="${esc(r.role)}">Utiliser ce modèle</button>` : ""}
        ${canBench ? `<button data-bench="${esc(r.role)}">Lancer le bench de ce modèle</button>` : `<span class="small muted">pas de bench pour ce rôle</span>`}
      </div>` : "";
    const real = Object.entries(eff).map(([pid, roles]) => {
      const x = roles[r.role]; if (!x) return "";
      const seq = x.detail ? ` · séquence ${x.detail.map(([m, n]) => `${esc(m)} ×${n}`).join(", puis ")}` : "";
      return `<div class="small"><b>${esc(pid)}</b> : ${esc(x.model || "—")} <span class="muted">(clé <code>${esc(x.key)}</code>, ${x.source === "project" ? "réglé dans usine.toml" : "valeur par défaut de l'usine"}${seq})</span></div>`;
    }).join("");
    const realBox = real ? `<div class="result small" style="margin:6px 0"><b>Ce que la boucle de tickets appelle vraiment :</b>${real}</div>` : "";
    const note = (r.selected_local || r.best_local || {}).note;
    const compare = `<details class="fold"><summary>Comparer avec les autres modèles et la littérature</summary>
      <table style="margin-top:8px"><thead><tr><th></th><th>Mes mesures (banc ici)</th><th>Annoncé (littérature)</th></tr></thead><tbody>
        <tr><td><b>Modèle choisi</b><div class="small">${esc(r.selected || "—")}</div></td><td>${RATE(r.selected_local)}</td><td class="muted small">—</td></tr>
        <tr><td><b>Meilleur</b>${r.best_local?.low_sample ? ` <span class="small off">(provisoire)</span>` : ""}</td><td>${r.best_local ? `${esc(r.best_local.model)} — ${RATE(r.best_local)}` : `<span class="muted">aucun</span>`}</td><td>${CLAIM(r.best_claim)}</td></tr>
        <tr><td class="small muted">…ici, ce que ça vaut chez moi</td><td class="small">${r.best_claim_local ? RATE(r.best_claim_local) : (r.best_claim ? `<span class="muted">jamais mesuré chez moi : à rebencher</span>` : "")}</td><td></td></tr>
        <tr><td><b>Les 2 meilleurs</b></td><td class="small">${(r.top_local || []).map((x) => `${esc(x.model)} ${pct(x.rate)} (n=${x.trials})${TIME(x)}`).join("<br>") || "—"}</td><td class="small">${(r.top_claims || []).map((x) => `${esc(x.model)} ${pct(x.rate)}`).join("<br>") || "—"}</td></tr>
      </tbody></table>${warn}</details>`;
    return `<div class="card role-card">${head}<div class="small" style="margin-top:4px">Modèle utilisé : <b>${esc(r.selected || "—")}</b>${r.where ? ` <span class="muted">(${esc(whereFr(r.where))})</span>` : ""}${note ? ` · <span class="muted">${esc(note)}</span>` : ""}</div>${controls}${realBox ? `<details class="fold"><summary class="small">Ce que la boucle de tickets appelle vraiment</summary>${realBox}</details>` : ""}${compare}</div>`;
  };
  const modelCard = (m) => `<div class="card"><h3>${esc(m.model)}</h3><table><thead><tr><th>Rôle</th><th>Source</th><th>Réussite</th></tr></thead><tbody>${m.by_role.map((x) => `<tr><td>${esc((ROLE_FR[x.role] || [x.role])[0])} <span class="small off">${esc(x.role)}</span></td><td class="small">${x.source === "claim" ? "annoncé" : "mon banc"}</td><td>${RATE(x)}</td></tr>`).join("")}</tbody></table></div>`;
  const tabs = tabBar(MODELS_TABS.map(([key, label]) => ({ key, label, href: hashOf("/models", { tab: key === "roles" ? "" : key }) })), active);
  const benchTable = `<div class="card"><h2>Bancs d'essai <span class="small off">${jobs.length}</span></h2>${jobs.length ? `<table><thead><tr><th>Modèle</th><th>Rôle</th><th>Projet</th><th>État</th><th>Progression</th><th>Démarré</th></tr></thead><tbody>${jobs.map((j) => `<tr><td><a href="#/bench/${esc(j.id)}"><b>${esc(j.model)}</b></a></td><td>${esc(j.role || "")}</td><td>${esc(j.project || "")}</td><td>${j.alive ? `<span class="pill s-running">en cours</span>` : `<span class="pill s-done">terminé</span>`}</td><td>${j.progress ? `${j.progress.done}/${j.progress.expected} essais, ${j.progress.ok} réussis` : "—"}</td><td class="small">${esc(j.started || "")}</td></tr>`).join("")}</tbody></table>` : `<div class="empty">Aucun banc d'essai lancé.</div>`}</div>`;
  let body;
  if (active === "roles") body = `<h2>Par rôle</h2>${d.roles.map(roleCard).join("")}`;
  else if (active === "modeles") body = `<h2>Par modèle</h2>${mergeLatest(d.models).map(modelCard).join("") || `<div class="empty">Aucune mesure.</div>`}`;
  else body = benchTable;
$("#main").innerHTML = `<h1>Modèles</h1>${systemTabs("models")}${tabs}
    <details class="fold help"><summary class="small">Comment lire ces chiffres ?</summary><p class="muted small">Pour chaque rôle : le modèle utilisé, son taux de réussite sur <b>mes</b> essais, le meilleur modèle selon mon banc et selon ce qui est annoncé ailleurs. Un pourcentage s'affiche avec le nombre d'essais et son intervalle : un écart qui se recouvre n'est pas une différence.</p></details>
    ${(d.notes || []).map((n) => `<div class="result err small">${esc(NOTE_FR[n] || n)}</div>`).join("")}
    ${jobs.filter((j) => j.alive).map((j) => `<div class="result err">Bench en cours : <b>${esc(j.model)}</b> (${j.progress.done}/${j.progress.expected} essais, ${j.progress.ok} réussis) — la production est en pause. <a href="#/bench/${esc(j.id)}"><b>Voir l'exécution</b></a> <button data-bench-stop="${esc(j.id)}">Arrêter</button></div>`).join("")}
    ${body}`;
  $("#main").querySelectorAll("[data-switch]").forEach((b) => b.addEventListener("click", async () => {
    const role = b.dataset.switch;
    const sel = $(`select[data-model-for="${role}"]`).value;
    if (!sel) return toast("Choisis un modèle.");
    if (!confirm(`Utiliser « ${sel} » pour le rôle ${role} ?\n\nusine.toml sera modifié (une copie de sauvegarde est faite) : la clé que la boucle de tickets lit pour ce rôle, dans chaque projet qui a une boucle. La boucle la relit entre deux tickets ; les composants de la plateforme le prennent au prochain démarrage.`)) return;
    const ok = await pressed(b, "Changement…", async () => { const r = await api("/api/models/switch", { role, model: sel }); toast(Object.keys(r.changed).length ? "Modèle changé : " + Object.keys(r.changed).join(", ") : "Déjà ce modèle."); return true; }, "Modèle changé");
    if (ok) setTimeout(render, 1500);
  }));
  $("#main").querySelectorAll("[data-bench]").forEach((b) => b.addEventListener("click", async () => {
    const role = b.dataset.bench;
    const model = $(`select[data-model-for="${role}"]`)?.value;
    if (!model) return toast("Choisis d'abord un modèle dans la liste.");
    const project = (state.projects.find((p) => (p.settings || {}).repo) || {}).id || "studio";
    let r = await api("/api/models/bench", { role, model, project, trials: 1, confirm: false });
    if (!r.needs_confirmation) return;
    if (!confirm(`Lancer le bench de « ${model} » ?\n\nDurée estimée : environ ${r.minutes_estimated} minutes.\nLa production s'arrête pendant ce temps : le bench attend la fin du ticket en cours, puis met tout en pause et décharge les modèles.`)) return;
    r = null;
    const ok = await pressed(b, "Lancement…", async () => { r = await api("/api/models/bench", { role, model, project, trials: 1, confirm: true }); return !!r.started; }, "Lancé");
    if (ok && r.job) location.hash = `#/bench/${r.job.id}`; else toast("Bench non lancé.");
  }));
  $("#main").querySelectorAll("[data-bench-stop]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("Arrêter le bench en cours ? La production reprend.")) return;
    await pressed(b, "Arrêt…", async () => { await api(`/api/models/bench/${b.dataset.benchStop}/stop`, {}); return true; }, "Arrêté");
    render();
  }));
}

// ------------------------------------------------------------------ 3c. bench screen

let benchTimer = null;
const fmtDur = (s) => (s == null ? "—" : s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min` : s >= 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s} s`);
const PHASE_LABEL = { waiting: "En attente de la pause de l'usine", running: "Mesure en cours", done: "Terminé", stopped: "Arrêté avant la fin" };

async function benchView(id) {
  clearTimeout(benchTimer);
  const d = await api(`/api/models/bench/${encodeURIComponent(id)}`);
  const j = d.job, live = d.phase === "waiting" || d.phase === "running";
  const pctDone = d.expected ? Math.round((d.done / d.expected) * 100) : 0;
  const keepLog = $("#bench-log"); const stick = !keepLog || keepLog.scrollTop + keepLog.clientHeight >= keepLog.scrollHeight - 8;
  $("#main").innerHTML = `<div class="spread"><h1>Bench de ${esc(j.model)}</h1><a href="#/models">← Modèles</a></div>
    <div class="card"><div class="spread"><h2>${esc(PHASE_LABEL[d.phase] || d.phase)} ${live ? `<span class="spin"></span>` : ""}</h2>
      ${live ? `<button data-bench-stop="${esc(j.id)}">Arrêter le bench</button>` : ""}</div>
      <div class="bar"><div class="fill" style="width:${pctDone}%"></div></div>
      <div class="small muted">${d.done} essai(s) sur ${d.expected} · ${d.ok} réussi(s) · écoulé ${fmtDur(d.elapsed_s)}${live ? ` · reste environ ${fmtDur(d.remaining_s)}` : ""}</div>
      <dl class="kv"><dt>Rôle</dt><dd>${esc(j.role)}</dd><dt>Projet</dt><dd>${esc(j.project)}</dd><dt>Démarré</dt><dd>${esc(j.started)}</dd><dt>Essais par ticket</dt><dd>${j.trials} × ${j.n_tickets} tickets</dd></dl>
      ${d.phase === "waiting" ? `<div class="result small">La production est en pause demandée : le bench attend la fin du ticket en cours avant de mesurer.</div>` : ""}
      ${d.phase === "stopped" ? `<div class="result err small">Le processus s'est arrêté avant la fin : ${d.done} essai(s) sur ${d.expected} sont conservés.</div>` : ""}
    </div>
    <h2>Essais mesurés</h2>
    ${d.trials.length ? `<table><thead><tr><th>Heure</th><th>Ticket</th><th>Essai</th><th>Résultat</th><th>Durée</th><th>Jetons (entrée / sortie)</th><th>Vitesse</th><th>Lignes +/−</th><th>GPU</th></tr></thead><tbody>
      ${d.trials.map((t) => `<tr><td class="small">${esc((t.t || "").slice(11))}</td><td>${esc(t.ticket)}</td><td>${esc(t.attempt)}</td>
        <td>${t.ok ? `<span class="pill s-done">réussi</span>` : `<span class="pill s-blocked">échec</span>`}${(t.out_of_scope || []).length ? ` <span class="pill s-blocked" title="${esc(t.out_of_scope.join(", "))}">hors périmètre</span>` : ""}</td>
        <td>${fmtDur(Math.round(t.seconds || 0))}</td><td class="small">${t.tokens_in ?? "—"} / ${t.tokens_out ?? "—"}</td><td class="small">${t.tokens_per_s ? Math.round(t.tokens_per_s) + " jetons/s" : "—"}</td>
        <td class="small">+${t.lines_added ?? 0} / −${t.lines_removed ?? 0}</td><td class="small">${t.gpu_temp_c ? t.gpu_temp_c + " °C" : "—"}${t.vram_mb ? ` · ${(t.vram_mb / 1024).toFixed(1)} Go` : ""}</td></tr>`).join("")}
      </tbody></table>` : `<div class="empty">Aucun essai mesuré pour l'instant.${live ? " Cette page se met à jour toute seule." : ""}</div>`}
    <h2>Journal du bench</h2><pre id="bench-log" class="log">${esc(d.log_tail || "(vide)")}</pre>`;
  const lg = $("#bench-log"); if (lg && stick) lg.scrollTop = lg.scrollHeight;
  $("#main").querySelectorAll("[data-bench-stop]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("Arrêter le bench en cours ? La production reprend.")) return;
    await pressed(b, "Arrêt…", async () => { await api(`/api/models/bench/${b.dataset.benchStop}/stop`, {}); return true; }, "Arrêté");
    benchView(id);
  }));
  if (live && location.hash === `#/bench/${id}`) benchTimer = setTimeout(() => benchView(id).catch(() => {}), 3000);
}

// ------------------------------------------------------------------ restart button

// 16/12 (the owner: « quand je clique sur redémarrer, souvent il ne se passe rien »): a banner says what is happening. Nothing
// is cut: the factory waits for the work in progress; « tout de suite » cuts it, « annuler » gives up the restart.
let restartWatch = null;
function restartBanner(html) {
  let el = $("#restart-banner");
  if (!html) { el?.remove(); return null; }
  if (!el) { el = document.createElement("div"); el.id = "restart-banner"; document.body.appendChild(el); }
  if (el.dataset.html !== html) { el.innerHTML = html; el.dataset.html = html; }
  return el;
}
function watchRestart() {
  clearInterval(restartWatch);
  let downSince = 0;
  const look = async () => {
    let st;
    try {
      const r = await fetch("/api/factory/restart", { cache: "no-store" });
      if (!r.ok) return;
      st = await r.json();
    } catch {
      downSince ||= Date.now();
      const s = Math.round((Date.now() - downSince) / 1000);
      restartBanner(s < 90 ? `<b>Redémarrage en cours…</b> <span>${s} s</span>` : `<b>L'usine n'a pas redémarré.</b> <span>Lance usine.cmd.</span>`);
      return;
    }
    if (downSince) { location.reload(); return; }
    if (!st.pending) { clearInterval(restartWatch); restartBanner(null); return; }
    const el = restartBanner(`<b>Redémarrage prévu.</b> <span>${st.waiting_for.length ? `Aucun nouveau travail ne démarre (demandes comprises) tant que ceci n'est pas fini : ${esc(st.waiting_for.join(" · "))}` : "Rien en cours, l'usine s'arrête…"}</span>
      <button data-restart="force">Redémarrer tout de suite (coupe)</button><button data-restart="cancel">Annuler</button>`);
    el.onclick = async (e) => {
      const what = e.target.dataset?.restart;
      if (!what || (what === "force" && !confirm("Couper le travail en cours et redémarrer ?"))) return;
      await api("/api/factory/restart", what === "force" ? { confirm: true, force: true } : { cancel: true });
      look();
    };
  };
  restartWatch = setInterval(look, 2000);
  look();
}
// 23/12: hover on « Redémarrer l'usine » tells when the factory last started (Paris time)
function paintVersion(v) {
  const el = document.getElementById("top-version"); if (!el || !v) return;
  const wait = v.pending?.length || 0;
  const hv = v.hot ? ` · réglages ${v.hot.version}` : "";
  el.textContent = (wait ? `${v.loaded} → ${v.disk}` : v.loaded) + hv + (v.hot?.errors?.length ? " ⚠" : "");
  const lines = (v.last || []).map((e) => `${e.active ? "✓" : "⏳ après redémarrage"} ${e.title}`);
  const hotLines = v.hot ? `\nRéglages rechargés à chaud : ${v.hot.version} (consignes, usine.toml, composants : pris en compte sans redémarrage, après validation).` + (v.hot.errors?.length ? "\nRefusés, l'ancienne version reste en vigueur :\n- " + v.hot.errors.join("\n- ") : "") : "";
  el.title = `Version de l'usine en cours d'exécution : ${v.loaded}.` + hotLines + (wait ? ` ${wait} correctif(s) fusionné(s) attendent un redémarrage (${v.disk}).` : "") + "\n\n" + lines.join("\n");
  const dg = v.degraded || [];
  el.classList.toggle("warn", wait > 0 || dg.length > 0);
  if (dg.length) {
    el.textContent += " \u26a0" + dg.length;
    el.title += "\n\nFonctions secondaires d\u00e9grad\u00e9es (la production continue) :\n" + dg.map((d) => `- ${d.feature} : ${d.error} (${d.count} \u00e9chec(s))`).join("\n");
  }
}
function paintLastRestart(startedAt) {
  const b = document.getElementById("restart-factory"); if (!b || !startedAt) return;
  const d = new Date(Number(startedAt) * 1000);
  const P = Object.fromEntries(new Intl.DateTimeFormat("fr-FR", { timeZone: "Europe/Paris", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(d).map((x) => [x.type, x.value]));
  const t = `${P.day}/${P.month} à ${P.hour}:${P.minute}`;
  b.title = `Dernier redémarrage : ${t}. Arrête l'usine puis la relance toute seule.`;
}
async function askFactoryRestart() {
  try {
    const r = await api("/api/factory/restart", { confirm: false });
    const busy = r.waiting_for?.length ? `Rien ne sera coupé : l'usine attendra la fin de :\n${r.waiting_for.join("\n")}` : "Rien n'est en cours : elle redémarre tout de suite.";
    if (!confirm("Redémarrer l'usine ?\n\n" + busy)) return;
    await api("/api/factory/restart", { confirm: true });
    watchRestart();
  } catch (e) {
    restartBanner(`<b>Redémarrage refusé.</b> <span>${esc(e.message || e)}</span>`);
    setTimeout(() => restartBanner(null), 15000);
  }
}
$("#restart-factory")?.addEventListener("click", askFactoryRestart);
fetch("/api/factory/restart", { cache: "no-store" }).then((r) => r.json()).then((st) => st.pending && watchRestart()).catch(() => {});

// ------------------------------------------------------------------ 4. projects

function projectRoots(p) {
  return (p.tickets || []).filter((t) => !t.parent_id).sort((a, b) => {
    const live = (t) => ["active", "waiting_decision", "paused"].includes(t.status) ? 0 : 1;
    return live(a) - live(b) || String(b.created_at || "").localeCompare(String(a.created_at || ""));
  });
}

// Avancement réel d'un projet : les étapes faites sur les étapes planifiées de ses demandes
// (les demandes annulées ne comptent pas). Le ton donne le jeu de couleurs de la barre.
function projectProgress(p, tks) {
  const rows = (tks || []).filter((t) => t.project_id === p.id && t.status !== "cancelled");
  const done = rows.reduce((s, t) => s + Number(t.tasks_done || 0), 0);
  const total = rows.reduce((s, t) => s + Number(t.tasks_total || 0), 0);
  const livrees = rows.filter((t) => t.status === "done").length;
  const enCours = rows.filter((t) => ["active", "waiting_decision", "paused"].includes(t.status)).length;
  const pct = total ? Math.round((100 * done) / total) : (rows.length && livrees === rows.length ? 100 : 0);
  const tone = !total ? "empty" : pct >= 100 ? "done" : pct >= 70 ? "high" : pct >= 30 ? "mid" : "low";
  return { pct, done, total, livrees, enCours, count: rows.length, tone };
}

const PROJECT_RECAP_CACHE = {};
const fmtEntier = (n) => Number(n || 0).toLocaleString("fr-FR");
const frJourDate = (iso) => {
  if (!iso) return "—";
  const d = new Date(iso); if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleDateString("fr-FR", { day: "numeric", month: "short", year: "numeric" });
};
const frHeureDate = (iso) => {
  if (!iso) return "";
  const d = new Date(iso); if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
};
const frDateCourte = (iso) => {
  if (!iso) return "—";
  const d = new Date(iso); if (Number.isNaN(d.getTime())) return "—";
  return `${d.toLocaleDateString("fr-FR", { day: "2-digit", month: "2-digit" })} ${d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })}`;
};
const fmtDureeFr = (sec) => {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  if (s >= 3600) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
  if (s >= 60) return `${Math.floor(s / 60)} min ${s % 60} s`;
  return `${s} s`;
};

function projectProductsHtml(r) {
  const pr = r.products || {};
  const del = (pr.deliverables || []).slice(0, 4);
  const media = (pr.media || []).slice(0, 6);
  const counts = pr.counts || {};
  const total = Number(counts.media_total || 0) + Number(counts.deliverables_total || 0);
  const hrefAll = `#/tickets?tab=produits&projet=${encodeURIComponent(r.project_id)}`;
  const deliverables = del.map((x) => {
    const label = x.type === "projet" ? "Projet récupérable" : "Livraison globale";
    return `<a class="project-deliverable" href="${esc(x.url)}" target="_blank" rel="noopener" title="Ouvrir ${esc(x.short_name)}"><span class="rp-zip rp-zip-${esc(x.type)}">${x.type === "projet" ? "PROJET" : "ZIP"}</span><span class="pd-main"><b>${label} <span class="off">· ${esc(x.short_name)}</span></b><span class="small off">${esc(x.ticket_title)} · ${fmtOctets(x.size_bytes)}</span></span><span class="small pd-open">Ouvrir →</span></a>`;
  }).join("");
  const thumbs = media.map((m) => {
    let thumb;
    if (m.type === "image") thumb = `<img src="${esc(m.url)}" alt="${esc(m.short_name)}" loading="lazy" decoding="async">`;
    else if (m.type === "video") thumb = `<video src="${esc(m.url)}" muted preload="metadata" playsinline></video><span class="pt-play" aria-hidden="true">▶</span>`;
    else if (m.type === "audio") thumb = `<span class="pt-glb">♪<small>AUDIO</small></span>`;
    else thumb = `<span class="pt-glb">◈<small>GLB</small></span>`;
    return `<a class="project-thumb project-thumb-${esc(m.type)}" href="${esc(m.url)}" target="_blank" rel="noopener" title="Ouvrir ${esc(m.short_name)}"><span class="pt-media">${thumb}</span><span class="pt-name">${esc(m.short_name)}</span></a>`;
  }).join("");
  const any = del.length || media.length;
  return `<div class="project-products">
      <div class="spread project-products-head"><h3>Ce que le projet a produit</h3><a class="small" href="${hrefAll}">Tous les produits du projet${total ? ` (${total})` : ""} →</a></div>
      ${any ? `<div class="project-products-body">${deliverables ? `<div class="project-deliverables">${deliverables}</div>` : ""}${thumbs ? `<div class="project-media-strip">${thumbs}</div>` : ""}</div>` : `<div class="small muted">Rien de produit pour l’instant. Les livrables et médias du projet apparaîtront ici.</div>`}
    </div>`;
}

function lifeSay(e) {
  if (e.type !== "run.failed") return say(e);
  const d = e.data || {};
  let err = String(fr(d.error) || e.summary || "").replace(/\s+/g, " ").trim();
  const brace = err.indexOf("{");
  if (brace > 0) err = err.slice(0, brace).trim();
  if (err.length > 170) err = `${err.slice(0, 170).trim()}…`;
  const who = d.agent_id && d.agent_name ? ` chez ${agentEventHtml(d, d.component)}` : "";
  return `<b>${esc(titreFr(d.title || ""))}</b> a échoué${who}${err ? ` — ${esc(err)}` : ""}`;
}

function projectRecapInner(r) {
  const tickets = r.tickets || {}, tasks = r.tasks || {}, runs = r.runs || {}, tok = r.tokens || {};
  const events = r.events || [];
  const ended = r.ended_at ? frJourDate(r.ended_at) : "En cours";
  const dateSub = (iso) => frHeureDate(iso);
  const tiles = [
    ["Début", frJourDate(r.started_at), dateSub(r.started_at)],
    ["Fin", ended, r.ended_at ? `${dateSub(r.ended_at)} · durée ${fmtDureeFr(r.duration_seconds)}` : `dernière activité ${frDateCourte(r.last_activity_at)}`],
    ["Demandes", fmtEntier(tickets.total), `${fmtEntier(tickets.done)} livrée${tickets.done > 1 ? "s" : ""}${tickets.active ? ` · ${fmtEntier(tickets.active)} en cours` : ""}${tickets.cancelled ? ` · ${fmtEntier(tickets.cancelled)} annulée${tickets.cancelled > 1 ? "s" : ""}` : ""}`],
    ["Étapes", `${fmtEntier(tasks.done)} / ${fmtEntier(tasks.total)}`, `${fmtEntier(tasks.pct)} %`],
    ["Jetons", fmtEntier(tok.total), `${fmtEntier(tok.prompt)} entrée · ${fmtEntier(tok.output)} sortie`],
    ["Appels LLM", fmtEntier(tok.llm_calls), `temps LLM ${fmtDureeFr(tok.llm_seconds)}`],
    ["Exécutions", fmtEntier(runs.total), runs.failed ? `${fmtEntier(runs.failed)} échec${runs.failed > 1 ? "s" : ""}` : "aucun échec"],
    ["Temps de calcul", fmtDureeFr(tok.compute_seconds), `${fmtEntier(tok.compute_seconds)} s cumulées`],
  ].map(([k, v, sub]) => `<div class="recap-tile"><span class="recap-k">${esc(k)}</span><b class="recap-v">${esc(v)}</b>${sub ? `<span class="recap-sub">${esc(sub)}</span>` : ""}</div>`).join("");
  const timeline = events.length ? `<div class="timeline project-life-timeline">${events.map((e) => `<div class="ev"><time>${esc(frDateCourte(e.ts))}</time><div>${lifeSay(e)}${e.ticket_title ? ` <a class="life-ticket small" href="#/tickets/${esc(e.ticket_id)}">${esc(String(e.ticket_title).slice(0, 70))}</a>` : ""}</div></div>`).join("")}</div>` : `<div class="small muted" style="margin-top:8px">Aucun fait marquant pour l’instant.</div>`;
  const more = (r.events_total || 0) > events.length;
  return `<div class="project-recap-box">
      <div class="spread project-recap-head"><div><div class="eyebrow">FICHE RÉCAP</div><h3>Le projet en chiffres</h3></div><span class="small off">${esc(frDateCourte(r.started_at))} → ${r.ended_at ? esc(frDateCourte(r.ended_at)) : "en cours"}</span></div>
      <div class="recap-grid">${tiles}</div>
      ${projectProductsHtml(r)}
      <details class="fold project-life" data-key="project-life-${esc(r.project_id)}"><summary><b>Vie du projet</b> <span class="small off">· ${fmtEntier(r.events_total || events.length)} faits marquants${more ? ` — les ${events.length} plus récents` : ""}</span></summary>${timeline}</details>
    </div>`;
}

async function ensureProjectRecap(pid, force = false) {
  const host = document.querySelector("#project-recap");
  if (!host || host.dataset.project !== pid) return;
  const cached = PROJECT_RECAP_CACHE[pid];
  if (cached && !force) {
    if (!host.querySelector(".recap-grid")) host.innerHTML = projectRecapInner(cached.data);
    if (Date.now() - cached.at < 12000) return;
  }
  try {
    const data = await api(`/api/projects/${encodeURIComponent(pid)}/recap`);
    PROJECT_RECAP_CACHE[pid] = { at: Date.now(), data };
    const h = document.querySelector("#project-recap");
    if (h && h.dataset.project === pid) h.innerHTML = projectRecapInner(data);
  } catch (e) {
    if (isStale(e)) return;
    const h = document.querySelector("#project-recap");
    if (h && h.dataset.project === pid && !cached) h.innerHTML = `<div class="small muted">Impossible de lire le dossier du projet : ${esc(String(e.message || e))}</div>`;
  }
}

function projectDetailHTML(p, loose, progress, recap) {
  const roots = projectRoots(p);
  const actives = roots.filter((t) => ["active", "waiting_decision", "paused"].includes(t.status)).length;
  const pg = progress || { pct: 0, done: 0, total: 0, livrees: 0, enCours: 0, count: 0, tone: "empty" };
  const rows = roots.map((t) => `<div class="project-ticket">
    <div class="pt-main">${kindChip(t.kind)} <a href="#/tickets/${esc(t.id)}"><b>${esc(t.title)}</b></a><span class="small off">${esc(t.id)}</span></div>
    <div class="row pt-actions">${pill(t.status)}<button type="button" class="tiny ghost" data-detach="${esc(t.id)}" title="Retirer cette demande du projet sans la supprimer">Détacher</button></div>
  </div>`).join("");
  return `<div class="card project-detail" data-project-detail="${esc(p.id)}">
    <div class="spread project-head"><div><div class="eyebrow">PROJET</div><h2>${esc(p.name)}</h2><span class="small off">${esc(p.id)}</span></div>
      <button type="button" class="primary" data-ask="${esc(p.id)}">＋ Nouvelle demande</button></div>
    <p class="project-description">${esc(p.description || "Aucune description pour ce projet.")}</p>
    <div class="project-progress project-progress-big" data-tone="${pg.tone}" title="Progression des étapes : bleu-vert < 30 %, cuivre 30–69 %, ambre 70–99 %, vert = 100 %. Les demandes annulées ne comptent pas.">
      <div class="spread"><span class="small off">Avancement du projet</span><span class="pg-pct">${pg.total ? `${pg.pct} %` : "Pas encore planifié"}</span></div>
      <span class="pg-track" role="progressbar" aria-label="Avancement du projet" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pg.total ? pg.pct : 0}"><i class="pg-fill" style="width:${pg.total ? pg.pct : 0}%"></i></span>
      <div class="small off">${pg.total ? `${pg.done} / ${pg.total} étapes réalisées` : "Aucune étape planifiée pour l’instant"}${pg.livrees ? ` · ${pg.livrees} demande${pg.livrees > 1 ? "s" : ""} livrée${pg.livrees > 1 ? "s" : ""}` : ""}${pg.enCours ? ` · ${pg.enCours} en cours` : ""}</div>
    </div>
    <div id="project-recap" class="project-recap" data-project="${esc(p.id)}">${recap ? projectRecapInner(recap) : `<div class="small muted"><span class="spin"></span> Lecture du dossier du projet…</div>`}</div>
    <div class="project-facts">
      <div><span class="small off">Demandes</span><b>${roots.length}</b><span class="small off">${actives ? ` · ${actives} en cours` : " · aucune en cours"}</span></div>
      <div><span class="small off">Dossier local</span><code>${esc(p.root || "Projet de regroupement — aucun dossier local")}</code></div>
      <div><span class="small off">Contexte MCP</span>${p.mcp_servers.map(esc).join(", ") || "Aucun"}</div>
    </div>
    <details class="project-edit"><summary>Modifier le nom ou la description</summary>
      <form id="edit-project" class="row" style="margin-top:10px;flex-wrap:wrap">
        <input type="text" name="name" value="${esc(p.name)}" required maxlength="80" style="flex:1;min-width:180px" aria-label="Nom du projet">
        <input type="text" name="description" value="${esc(p.description)}" maxlength="400" placeholder="Description (facultatif)" style="flex:2;min-width:220px" aria-label="Description du projet">
        <button class="primary">Enregistrer</button>
      </form>
    </details>
    <div class="project-subhead"><h3>Demandes du projet <span class="off small">${roots.length}</span></h3>
      ${loose.length ? `<select data-attach="${esc(p.id)}" aria-label="Rattacher une demande existante"><option value="">Rattacher une demande existante…</option>${loose.map((t) => `<option value="${esc(t.id)}">${esc(t.title.slice(0, 60))}</option>`).join("")}</select>` : ""}
    </div>
    <div class="project-tickets">${rows || `<div class="empty">Aucune demande dans ce projet. Créez-en une avec « Nouvelle demande » ou rattachez une demande existante.</div>`}</div>
    <details class="structure" data-structure="${esc(p.id)}"${state.openStructure?.has(p.id) ? " open" : ""}><summary>Structure et informations du projet</summary><div class="small muted">Chargement…</div></details>
    <details class="project-danger"><summary>Zone sensible</summary>
      <div class="spread" style="margin-top:8px"><span class="small muted">Supprimer le projet efface aussi toutes ses demandes, leurs étapes et leur historique.</span><button type="button" class="danger" id="delete-project">Supprimer le projet…</button></div>
    </details>
  </div>`;
}

async function projects() {
  const [ps, tks] = await Promise.all([api("/api/projects?resume=1"), api("/api/tickets?resume=1")]);
  state.projects = ps;
  if (document.activeElement?.closest("#projects-view input, #projects-view textarea, #projects-view select")) return; // ne pas effacer une saisie en cours
  // Le lien « Projet » de la carte héros arrive avec ?projet=<id> : on ouvre ce projet une seule fois.
  const wantedProject = String(state.params.projet || "");
  if (!wantedProject) lastProjectParamKey = "";
  else if (lastProjectParamKey !== wantedProject) {
    lastProjectParamKey = wantedProject;
    if (ps.some((p) => p.id === wantedProject)) state.projectSelected = wantedProject;
  }
  if (!state.projectSelected || !ps.some((p) => p.id === state.projectSelected)) state.projectSelected = ps[0]?.id || null;
  const selected = ps.find((p) => p.id === state.projectSelected) || null;
  const loose = tks.filter((t) => !t.project_id && !t.parent_id).slice(0, 40);
  const rows = ps.map((p) => {
    const roots = projectRoots(p), active = roots.filter((t) => ["active", "waiting_decision", "paused"].includes(t.status)).length;
    const pg = projectProgress(p, tks);
    return `<button type="button" class="project-row project-progress${p.id === state.projectSelected ? " on" : ""}" data-tone="${pg.tone}" data-open-project="${esc(p.id)}" data-search="${esc(`${p.name} ${p.description} ${p.id}`.toLowerCase())}" title="Avancement : ${pg.total ? `${pg.pct} % — ${pg.done} / ${pg.total} étapes` : "pas encore planifié"}">
      <span class="pr-top"><span class="pr-name">${esc(p.name)}</span><span class="pg-pct">${pg.total ? `${pg.pct} %` : "—"}</span></span>
      <span class="pr-meta">${roots.length} demande${roots.length > 1 ? "s" : ""}${active ? ` · ${active} en cours` : ""}${pg.total ? ` · ${pg.done}/${pg.total} étapes` : ""}</span>
      <span class="pg-track" role="progressbar" aria-label="Avancement de ${esc(p.name)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pg.total ? pg.pct : 0}"><i class="pg-fill" style="width:${pg.total ? pg.pct : 0}%"></i></span>
    </button>`;
  }).join("");
  const looseRows = loose.map((t) => `<div class="spread loose-row"><span>${kindChip(t.kind)} <a href="#/tickets/${esc(t.id)}">${esc(t.title.slice(0, 90))}</a></span>${selected ? `<button type="button" class="tiny" data-quick-attach="${esc(t.id)}">Rattacher à ${esc(selected.name.slice(0, 28))}</button>` : ""}</div>`).join("");
  const cachedRecap = selected ? (PROJECT_RECAP_CACHE[selected.id]?.data || null) : null;
  $("#main").innerHTML = `<div id="projects-view">
    <div class="spread"><div><h1>Projets</h1><p class="muted small" style="margin:0">Regroupez les demandes par projet, puis créez, rattachez, modifiez ou détachez-les.</p></div><button type="button" class="primary" id="new-project-toggle">${state.projectNewOpen ? "Fermer" : "＋ Nouveau projet"}</button></div>
    <div class="projects-layout">
      <aside class="card projects-side">
        <div class="spread"><h2>${ps.length} projet${ps.length > 1 ? "s" : ""}</h2></div>
        <input type="search" id="project-filter" placeholder="Filtrer les projets…" aria-label="Filtrer les projets">
        <form id="new-project" class="project-new-form"${state.projectNewOpen ? "" : " hidden"}>
          <input type="text" name="name" placeholder="Nom du nouveau projet" required maxlength="80" aria-label="Nom du nouveau projet">
          <input type="text" name="description" placeholder="À quoi il sert (facultatif)" maxlength="400" aria-label="Description du nouveau projet">
          <button class="primary">Créer le projet</button>
        </form>
        <div id="project-list">${rows || `<div class="empty">Aucun projet pour l'instant.</div>`}</div>
        <div id="project-filter-empty" class="empty small" hidden>Aucun projet ne correspond à ce filtre.</div>
      </aside>
      <section class="project-content">${selected ? projectDetailHTML(selected, loose, projectProgress(selected, tks), cachedRecap) : `<div class="card empty">Créez un premier projet pour y regrouper vos demandes.</div>`}
        ${loose.length ? `<details class="card project-loose"><summary>Demandes sans projet <span class="off">(${loose.length}${loose.length === 40 ? "+" : ""})</span></summary>
          <div class="small muted" style="margin:6px 0">Sélectionnez un projet à gauche puis rattachez une demande, ou créez une nouvelle demande depuis ce projet.</div>
          ${looseRows}
        </details>` : ""}
      </section>
    </div>
  </div>`;
  $("#new-project-toggle").addEventListener("click", () => { state.projectNewOpen = !state.projectNewOpen; projects(); });
  $("#project-filter").addEventListener("input", (e) => {
    const q = e.target.value.trim().toLowerCase(); let shown = 0;
    document.querySelectorAll("#project-list .project-row").forEach((row) => { const ok = !q || row.dataset.search.includes(q); row.hidden = !ok; if (ok) shown++; });
    $("#project-filter-empty").hidden = shown > 0;
  });
  document.querySelectorAll("[data-open-project]").forEach((b) => b.addEventListener("click", () => { state.projectSelected = b.dataset.openProject; projects(); }));
  $("#new-project").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.currentTarget, fd = new FormData(form);
    const made = await api("/api/projects", { name: fd.get("name"), description: fd.get("description") });
    state.projectNewOpen = false; state.projectSelected = made.id; document.activeElement?.blur(); toast("Projet créé"); projects();
  });
  document.querySelectorAll("details.structure").forEach((d) => {
    const load = () => structureView(d);
    d.addEventListener("toggle", () => {
      state.openStructure ??= new Set();
      d.open ? state.openStructure.add(d.dataset.structure) : state.openStructure.delete(d.dataset.structure);
      if (d.open) load();
    });
    if (d.open) load();
  });
  document.querySelectorAll("[data-attach]").forEach((s) => s.addEventListener("change", async () => {
    if (!s.value) return;
    await api(`/api/tickets/${s.value}`, { action: "set_project", project_id: s.dataset.attach });
    s.blur(); toast("Demande rattachée"); projects();
  }));
  document.querySelectorAll("[data-quick-attach]").forEach((b) => b.addEventListener("click", async () => {
    if (!selected) return;
    await api(`/api/tickets/${b.dataset.quickAttach}`, { action: "set_project", project_id: selected.id });
    b.blur(); toast("Demande rattachée au projet"); projects();
  }));
  document.querySelectorAll("[data-detach]").forEach((b) => b.addEventListener("click", async () => {
    await api(`/api/tickets/${b.dataset.detach}`, { action: "set_project", project_id: "" });
    b.blur(); toast("Demande détachée — elle reste dans les demandes sans projet"); projects();
  }));
  document.querySelectorAll("[data-ask]").forEach((b) => b.addEventListener("click", () => openNewRequest(b.dataset.ask)));
  $("#edit-project")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    const ok = await pressed(e.currentTarget.querySelector("button"), "Enregistrement…", async () => {
      await api(`/api/projects/${selected.id}`, { name: fd.get("name"), description: fd.get("description") });
      toast("Projet modifié"); return true;
    }, "Enregistré");
    if (ok) projects();
  });
  $("#delete-project")?.addEventListener("click", async (e) => {
    if (!confirm(`Supprimer le projet « ${selected.name} » et toutes ses demandes ?`)) return;
    if (prompt(`Tape le nom exact du projet pour confirmer :\n${selected.name}`) !== selected.name) { toast("Suppression annulée"); return; }
    const ok = await pressed(e.currentTarget, "Suppression…", async () => {
      await api(`/api/projects/${selected.id}/delete`, { confirm: selected.id, by: "web" });
      state.projectSelected = null; toast("Projet supprimé"); return true;
    }, "Supprimé");
    if (ok) projects();
  });
  if (selected) ensureProjectRecap(selected.id);
}

// Structure du projet (17/12) : les rubriques auxquelles chaque demande se rattache ; the owner y ajoute ses lignes et ses rubriques.
const SRC = { owner: "the owner", delivery: "livraison", dossier: "dossier", video: "vidéo", deduced: "à confirmer" };

async function structureView(d) {
  const pid = d.dataset.structure;
  const st = await fetch(`/api/projects/${pid}/structure`, { cache: "no-store" }).then((r) => r.json());
  const body = d.querySelector("div.sbody") || d.appendChild(Object.assign(document.createElement("div"), { className: "sbody" }));
  d.querySelectorAll(":scope > .small.muted").forEach((x) => x.remove());
  body.innerHTML = `<div class="small muted">Type : <b>${esc(st.kind)}</b> · ${st.pending.length ? `${st.pending.length} livraison(s) à relire` : "à jour"}</div>
    ${st.sections.map((s) => `<h3>${esc(s.title)} <span class="small off">${esc(s.role)}</span></h3>
      <div class="list">${s.items.slice(-8).reverse().map((i) => `<div class="spread"><span>${esc(i.text)}</span><span class="small off">${esc(SRC[i.src] || i.src)} <a href="#" data-rm="${esc(i.id)}" title="Retirer">×</a></span></div>`).join("") || `<div class="empty small">${esc(s.hint)}</div>`}</div>`).join("")}
    <form class="row sadd"><select name="section">${st.sections.map((s) => `<option value="${esc(s.id)}">${esc(s.title)}</option>`).join("")}</select><input type="text" name="text" placeholder="Ajouter une information au projet" style="flex:1"><button>Ajouter</button></form>
    <form class="row snew"><input type="text" name="title" placeholder="Nouvelle rubrique (ex. Colonnes du fichier)" style="flex:1"><button>Créer</button></form>`;
  const post = async (b) => { await api(`/api/projects/${pid}/structure`, b); structureView(d); };
  body.querySelector(".sadd").addEventListener("submit", (e) => { e.preventDefault(); const f = new FormData(e.currentTarget); if (f.get("text")) post({ action: "add_item", section: f.get("section"), text: f.get("text") }); });
  body.querySelector(".snew").addEventListener("submit", (e) => { e.preventDefault(); const f = new FormData(e.currentTarget); if (f.get("title")) post({ action: "add_section", title: f.get("title") }); });
  body.querySelectorAll("[data-rm]").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); post({ action: "remove_item", item: a.dataset.rm }); }));
}

// ------------------------------------------------------------------ code factories (usine repo run <project>)

const ST = { a_faire: "à faire", en_cours: "en cours", a_valider: "à valider", fait: "fait", bloque: "bloqué", abandonne: "abandonné", decoupe: "découpé" };
const isLive = (t) => ["a_faire", "en_cours", "a_valider", "bloque"].includes(t.statut);
const isTestOrigin = (t) => !!(t.origine_test || t.origine === "reparation");
const recentRow = (f, s, t) => `<tr class="clickable${t.id === s.ticket ? " active" : ""}" data-href="#/code/${esc(f.project)}/${esc(t.id)}"><td>${esc(t.id)}</td><td>${esc(t.titre)}${isTestOrigin(t) ? ` <span class="small off" title="Ticket créé après un test rouge">· issu de test</span>` : ""}${t.raison_blocage ? `<div class="small muted">${esc(t.raison_blocage)}</div>` : ""}</td><td>${esc(ST[t.statut] || t.statut)}${t.etat_final ? ` <span class="small off">${esc(t.etat_final)}</span>` : ""}</td><td>${esc(t.essais ?? "")}</td></tr>`;

const CODE_VIEWS = [
  ["actifs", "En cours & à faire", (t) => ["a_faire", "en_cours"].includes(t.statut)],
  ["a_valider", "À valider", (t) => t.statut === "a_valider"],
  ["bloque", "Bloqués", (t) => t.statut === "bloque"],
  ["tests", "Issus des tests", isTestOrigin],
  ["archives", "Archives", (t) => ["fait", "abandonne", "decoupe"].includes(t.statut)],
];

async function code(arg, arg2, tab) {
  const fs = await api("/api/code");
  if (!fs.length) {
    $("#main").innerHTML = `<div class="page-head"><h1>Fabrique</h1><p class="page-sub">Les tickets de code, projet par projet, et Git.</p></div>${codeSpaceTabs("code")}<div class="card empty">Aucune usine de code lancée. Configure un projet avec [projects.settings.repo] dans usine.toml puis lance « usine repo run &lt;projet&gt; ».</div>`;
    return;
  }
  const projects = fs.map((f) => f.project);
  const wantedProject = projects.includes(tab) ? tab : (projects.includes(state.codeProject) ? state.codeProject : projects[0]);
  state.codeProject = wantedProject;
  const f = fs.find((x) => x.project === wantedProject) || fs[0];
  const vue = ["actifs", "a_valider", "bloque", "tests", "archives", "messages"].includes(state.params.vue) ? state.params.vue : "actifs";
  // Seul le projet affiché est chargé : le backlog d'une seule application, pas de tous les projets.
  const boxData = await softApi(`/api/apps/${encodeURIComponent(f.project)}/backlog`).catch((e) => { if (isStale(e)) throw e; return null; });
  const box = boxData?.items?.length ? `<details class="backlog"><summary>Backlog de l'application</summary><div class="list">${boxData.items.map((i) => `<div><b>${esc(i.id)}</b> ${esc(i.title)} <span class="small off">${i.kind === "bug" ? "bug" : ""}</span></div>`).join("")}</div></details>` : "";
  const s = f.state || {};
  const since = s.phase_ts ? Math.round((Date.now() / 1000 - s.phase_ts) / 60) : null;
  const projectTabs = fs.length > 1 ? tabBar(fs.map((x) => ({ key: x.project, label: x.project, href: hashOf("/code", { tab: x.project, vue }) })), wantedProject) : "";
  const counts = Object.fromEntries(CODE_VIEWS.map(([k, , fn]) => [k, f.tickets.filter(fn).length]));
  const subTabs = tabBar([
    ...CODE_VIEWS.map(([key, label]) => ({ key, label, n: counts[key], href: hashOf("/code", { tab: wantedProject, vue: key }) })),
    { key: "messages", label: "Messages", href: hashOf("/code", { tab: wantedProject, vue: "messages" }) },
  ], vue);
  let contenu;
  if (vue === "messages") {
    contenu = `<div class="card"><h3>Messages</h3><pre class="log">${esc(f.notifications.slice(-60).reverse().join("\n")) || "—"}</pre></div>`;
  } else {
    const def = CODE_VIEWS.find(([k]) => k === vue);
    const all = f.tickets.filter(vue === "archives" ? (t) => !isLive(t) : def[2]);
    const rows = vue === "archives" ? all.slice(0, 30) : all;
    contenu = `<div class="card"><h3>${esc(def[1])} <span class="small off">${all.length}</span></h3><table><thead><tr><th>Ticket</th><th>Titre</th><th>État</th><th>Essais</th></tr></thead><tbody>
      ${rows.map((t) => recentRow(f, s, t)).join("") || `<tr><td colspan="4" class="empty">Aucun ticket dans cette vue.</td></tr>`}
      </tbody></table>${vue === "archives" && all.length > rows.length ? `<div class="small off" style="margin-top:6px">Les ${rows.length} plus récents sur ${all.length}.</div>` : ""}
      ${vue === "archives" ? `<div class="small muted" style="margin-top:8px">Les archives restent lisibles dans « Tickets de code », filtre « Archives ».</div>` : ""}</div>`;
  }
  $("#main").innerHTML = `<div class="page-head"><h1>Fabrique</h1><p class="page-sub">Les tickets de code, projet par projet, et Git.</p></div>${codeSpaceTabs("code")}${projectTabs}
  <p class="muted small">Les tickets de code lancés par <code>usine repo run &lt;projet&gt;</code> : le modèle écrit dans une copie à part, sur des branches à lui, et la page se met à jour toute seule.</p>
  <div class="card">
    <div class="spread"><h2>${esc(f.project)}</h2><span class="small ${f.state_recent ? "" : "off"}">${f.state_recent ? "active" : "rien depuis plus d'une heure"}</span></div>
    ${box}
    ${nowBox(f, f.tickets.find((t) => t.id === s.ticket))}
    <dl class="kv">
      <dt>Phase</dt><dd><b>${esc(s.phase || "—")}</b>${since != null ? ` depuis ${since} min` : ""}</dd>
      <dt>Ticket</dt><dd>${esc(s.ticket || "—")}${s.essai ? `, essai ${esc(s.essai)}` : ""}</dd>
      <dt>Tickets</dt><dd>${Object.entries(f.counts).map(([k, v]) => `${esc(ST[k] || k)} ${v}`).join(" · ") || "—"}</dd>
      ${f.courbe && f.courbe.taux_usine_global != null ? `<dt>Courbe</dt><dd>usine seule : ${f.courbe.taux_usine_global} % au total, ${f.courbe.taux_usine_10_derniers} % sur les 10 derniers</dd>` : ""}
    </dl>
  </div>
  ${subTabs}${contenu}`;
  document.querySelectorAll("tr[data-href]").forEach((tr) => tr.addEventListener("click", () => (location.hash = tr.dataset.href)));
}
setInterval(() => liveTick("code", 10000), 5000);

// ------------------------------------------------------------------ 4b. one code ticket (usine repo run): what it is, what was done, what to do

const ST_PILL = { a_faire: "pending", en_cours: "running", a_valider: "waiting_decision", fait: "done", bloque: "failed", abandonne: "cancelled", decoupe: "planned" };
const codePill = (s) => `<span class="pill s-${ST_PILL[s] || "pending"}">${esc(ST[s] || s || "?")}</span>`;
const FILTERS = [
  ["a_valider", "À valider", (t) => t.statut === "a_valider"],
  ["bloque", "Bloqués", (t) => t.statut === "bloque"],
  ["tests", "Issus des tests", isTestOrigin],
  ["abandonne", "Abandonnés", (t) => t.statut === "abandonne"],
  ["actifs", "À faire", (t) => ["a_faire", "en_cours"].includes(t.statut)],
  ["fait", "Faits", (t) => t.statut === "fait"],
  ["decoupe", "Découpés", (t) => t.statut === "decoupe"],
  ["tous", "Tous", () => true],
];
state.codeFilter = state.codeFilter || {};

// what the factory is doing right now, in one line with a link
function nowBox(f, runT) {
  const s = f.state || {};
  if (!f.state_recent) return `<div class="result" style="margin:0 0 10px"><b>L'usine ne tourne pas</b> <span class="small muted">(rien depuis plus d'une heure)</span></div>`;
  const since = s.phase_ts ? Math.max(0, Math.round((Date.now() / 1000 - s.phase_ts) / 60)) : null;
  if (!s.ticket) return `<div class="result" style="margin:0 0 10px"><b>En ce moment :</b> ${esc(s.phase || "—")}${since != null ? ` <span class="small muted">depuis ${since} min</span>` : ""}</div>`;
  return `<a class="result now" href="#/code/${esc(f.project)}/${esc(s.ticket)}" style="display:block;margin:0 0 10px;text-decoration:none;color:inherit">
    <span class="spin"></span> <b>En ce moment : ${esc(s.ticket)}</b> ${esc(runT?.titre || "")}
    <div class="small muted">${esc(s.phase || "")}${s.essai ? `, essai ${esc(s.essai)}` : ""}${since != null ? `, depuis ${since} min` : ""} · clique pour voir le ticket</div></a>`;
}

// only the code cards refresh every 15 s (the factory writes files, not events); the request form keeps what is typed
let codeCardsTimer = null;
async function refreshCodeCards() {
  clearTimeout(codeCardsTimer);
  const [, , , tab] = parseRoute();
  if (!$("#code-cards") || parseRoute()[0] !== "tickets" || tab !== "code") return;
  if (state.params.projet) codeQ().projet = state.params.projet;
  const fs = await api("/api/code");
  // a folder of .home/repos that is not a configured project (a backup, say) answers 404: skip it instead of losing every card
  const got = await Promise.all(fs.map(async (f) => {
    try { return { f, tks: await softApi(`/api/code/${encodeURIComponent(f.project)}/tickets`) }; } catch (e) { if (isStale(e)) throw e; return { f, tks: null }; }
  }));
  state.codeData = got.filter((x) => Array.isArray(x.tks));
  state.codeProjects = state.codeData.map((x) => x.f.project);
  // the epic list (origin of the tickets: backlog item E…, ticket T…) for the filter, most recent first
  const epics = [...new Set(state.codeData.flatMap(({ tks }) => tks.filter((t) => t.origine).sort((a, b) => b.modifie - a.modifie).map((t) => t.origine)))];
  state.codeEpics = epics;
  const sel = $("#q-epopee");
  if (sel && document.activeElement !== sel) {
    const v = codeQ().epopee;
    sel.innerHTML = `<option value="">Toutes les épopées</option>` + epics.map((e) => `<option value="${esc(e)}"${v === e ? " selected" : ""}>${esc(e)}</option>`).join("");
  }
  const ps = $("#q-projet");
  if (ps && document.activeElement !== ps) {
    const have = new Set([...ps.options].map((o) => o.value));
    for (const p of state.codeProjects) if (!have.has(p)) ps.add(new Option(p, p));
  }
  drawCodeCards();
  codeCardsTimer = setTimeout(refreshCodeCards, 15000);
}

// the order of the queue as the loop takes it (server: repo/ordre.py), only the tickets still to do
const queueOf = (tks) => tks.filter((t) => t.file).sort((a, b) => a.file - b.file);

function drawCodeCards() {
  const el = $("#code-cards");
  if (!el || !state.codeData) return;
  const q = codeQ();
  const hay = (t) => `${t.id} ${t.titre || ""} ${t.origine || ""} ${t.parent || ""} ${t.raison_blocage || ""} ${t.fait_par || ""}`.toLowerCase();
  const keep = (t) => (!q.epopee || t.origine === q.epopee || t.parent === q.epopee) && matchText(hay(t), q.texte);
  const out = [];
  const want = q.projet || state.params.projet || state.codeProjects?.[0] || "";
  const shown = state.codeData.filter(({ f }) => f.project === want);
  for (const { f, tks: all } of shown) {
    if (q.projet && f.project !== q.projet) continue;
    const tks = all.filter(keep);
    const run = f.state?.ticket;
    const filters = [["en_cours", "En cours", (t) => t.id === run], ...FILTERS];
    const counts = Object.fromEntries(filters.map(([k, , fn]) => [k, tks.filter(fn).length]));
    const cur = state.codeFilter[f.project] || (counts.a_valider ? "a_valider" : counts.bloque ? "bloque" : "actifs");
    let list = tks.filter(filters.find(([k]) => k === cur)[2]);
    const ordering = cur === "actifs";
    if (ordering) list = [...list].sort((a, b) => (a.id === run ? -1 : b.id === run ? 1 : (a.file || 1e9) - (b.file || 1e9)));
    const runT = all.find((t) => t.id === run);
    const queue = queueOf(all);
    const custom = queue.some((t) => t.rang);
    const filtered = q.texte || q.epopee;
    const moveBtns = (t) => {
      if (!ordering || !t.file) return "";
      const i = queue.findIndex((x) => x.id === t.id);
      const b = (dir, label, title, off) => `<button class="ghost small" ${off ? "disabled" : ""} title="${title}" data-move="${esc(f.project)}|${esc(t.id)}|${dir}">${label}</button>`;
      return `<div class="row" style="gap:2px;flex-wrap:nowrap">${b("top", "⤒", "Mettre en tête de la file", i <= 0)}${b("up", "▲", "Monter d'un cran", i <= 0)}${b("down", "▼", "Descendre d'un cran", i >= queue.length - 1)}${b("bottom", "⤓", "Mettre en fin de file", i >= queue.length - 1)}</div>`;
    };
    const place = (t) => (t.id === run ? `<span class="pill s-running">en cours</span>` : t.file ? `<b>${t.file}</b>${t.rang ? "" : ` <span class="small off" title="Pas encore placé par toi : ordre automatique (priorité puis numéro)">auto</span>`}` : "");
    out.push(`<div class="card"><div class="spread"><h2>Tickets de code · ${esc(f.project)}</h2>
      <span class="small muted">${esc(f.state?.phase || "")}${f.state?.ticket ? ` · ${esc(f.state.ticket)}` : ""}</span></div>
      ${nowBox(f, runT)}
      <div class="row" style="margin-bottom:10px">${filters.map(([k, label]) => `<button class="${k === cur ? "primary" : "ghost"}" data-cfilter="${esc(f.project)}|${k}">${label} (${counts[k]})</button>`).join("")}</div>
      ${ordering ? `<div class="small muted" style="margin-bottom:8px">Ordre de la file : la boucle prend le premier ticket prêt de cette liste. Les réparations de tests rouges passent toujours avant ; un ticket qui en attend un autre fait passer celui-ci avec lui.${custom ? ` <button class="ghost small" data-move="${esc(f.project)}||auto">Revenir à l'ordre automatique</button>` : ""}${filtered ? " <b>Filtre actif : les flèches déplacent le ticket dans la file complète.</b>" : ""}</div>` : ""}
      <table><thead><tr>${ordering ? "<th>N°</th>" : ""}<th>Ticket</th><th>De quoi il s'agit</th><th>Épopée</th><th>État</th><th title="0 = très haute, 9 = basse">Priorité</th><th>Qui l'a fait / pourquoi</th>${ordering ? "<th>Ordre</th>" : ""}</tr></thead><tbody>
      ${list.map((t) => `<tr class="clickable" data-href="#/code/${esc(f.project)}/${esc(t.id)}">${ordering ? `<td>${place(t)}</td>` : ""}<td><b>${esc(t.id)}</b>${t.parent ? `<div class="small off">partie de ${esc(t.parent)}</div>` : ""}</td>
        <td>${esc(t.titre)}${t.attend?.length ? `<div class="small muted">attend ${esc(t.attend.join(", "))}</div>` : ""}</td>
        <td class="small">${t.origine ? `<a href="#" data-epic="${esc(t.origine)}" title="Ne montrer que cette épopée">${esc(t.origine)}</a>` : ""}</td>
        <td>${t.id === run ? `<span class="pill s-running">en cours</span>` : codePill(t.statut)}${t.analyse_demandee ? `<div class="small muted">analyse demandée</div>` : ""}</td>
        <td>${t.statut === "a_faire" && t.id !== run ? prioSel(`code|${esc(f.project)}|${esc(t.id)}`, t.priorite) : `<span class="small off">${esc(t.priorite ?? "")}</span>`}</td>
        <td class="small">${esc(t.fait_par)}</td>${ordering ? `<td>${moveBtns(t)}</td>` : ""}</tr>`).join("") || `<tr><td colspan="${ordering ? 8 : 6}" class="empty">Aucun ticket ici${filtered ? " avec ce filtre" : ""}.</td></tr>`}
      </tbody></table></div>`);
  }
  const projectTabs = state.codeData.length > 1 ? tabBar(state.codeData.map(({ f }) => ({ key: f.project, label: f.project, href: hashOf("/tickets", { tab: "code", projet: f.project }) })), want) : "";
  el.innerHTML = projectTabs + (out.join("") || (q.projet ? `<div class="card empty">Aucune usine de code pour ${esc(q.projet)}.</div>` : ""));
  el.querySelectorAll("tr[data-href]").forEach((tr) => tr.addEventListener("click", (e) => { if (!e.target.closest("button, a")) location.hash = tr.dataset.href; }));
}

async function moveInQueue(p, id, dir) {
  const d = (state.codeData || []).find((x) => x.f.project === p);
  if (!d) return;
  let ids = queueOf(d.tks).map((t) => t.id);
  if (dir === "auto") ids = [];
  else {
    const i = ids.indexOf(id);
    if (i < 0) return;
    ids.splice(i, 1);
    const j = dir === "top" ? 0 : dir === "bottom" ? ids.length : dir === "up" ? Math.max(0, i - 1) : Math.min(ids.length, i + 1);
    ids.splice(j, 0, id);
  }
  await api(`/api/code/${encodeURIComponent(p)}/ordre`, { ordre: ids, by: "the owner" });
  toast(dir === "auto" ? `${p} : ordre automatique rétabli` : `${id} : ${dir === "top" ? "en tête de la file" : dir === "bottom" ? "en fin de file" : dir === "up" ? "monté d'un cran" : "descendu d'un cran"}`);
  await refreshCodeCards();
}

document.addEventListener("click", (e) => {
  const m = e.target.closest("[data-move]");
  if (m) { e.preventDefault(); e.stopPropagation(); const [p, id, dir] = m.dataset.move.split("|"); m.disabled = true; moveInQueue(p, id, dir).catch(() => {}); return; }
  const ep = e.target.closest("[data-epic]");
  if (ep) { e.preventDefault(); e.stopPropagation(); codeQ().epopee = ep.dataset.epic; const s = $("#q-epopee"); if (s) s.value = ep.dataset.epic; filterPlatformRows(); drawCodeCards(); return; }
  const b = e.target.closest("[data-cfilter]");
  if (!b) return;
  const [p, k] = b.dataset.cfilter.split("|");
  state.codeFilter[p] = k; drawCodeCards();
});

const ETAPE = {
  architecte: (e) => `Architecte : plan en ${e.etapes} étape(s)`,
  dev: (e) => `Développeur : essai ${e.essai} écrit`,
  progres: (e) => (e.identique ? "Aucun changement de code par rapport à l'essai précédent" : "Le code a changé"),
  controles: (e) => (e.ok ? "Tests du ticket : <b class='ok'>verts</b>" : "Tests du ticket : <b class='err'>rouges</b>"),
  lint: (e) => (e.ok ? "Relecture automatique du code : ok" : `Relecture automatique : refus (${esc(e.detail || "")})`),
  non_regression: (e) => (e.ok ? `Non-régression : ${e.tests} tests de l'app toujours verts` : `Non-régression : ${esc((e.rouges || []).join(", "))} cassé(s)`),
  non_regression_reference: (e) => `Référence avant travail : ${(e.ecartes || []).length} test(s) déjà rouges écartés`,
  relecture: (e) => (e.ok ? "Relecteur IA : ok" : `Relecteur IA : refus (${esc(e.problemes || "")})`),
  relecture_retrogradee: (e) => `Remarque du relecteur non prouvée, gardée pour info : ${esc(e.detail || "")}`,
  capture: (e) => (e.ok ? `Capture d'écran${e.page ? ` de la page <code>${esc(e.page)}</code>` : ""} : la page s'affiche` : `Capture d'écran${e.page ? ` de <code>${esc(e.page)}</code>` : ""} : problème (${esc(e.problemes || "")})`),
  regles: (e) => (e.ok === false ? `Amélioration des règles : indisponible (${esc(e.erreur || "")})` : `Amélioration des règles : ${e.ajoutees || 0} règle(s) pour le prochain essai${e.regles ? ` : ${esc(e.regles)}` : ""}`),
  revue_plan: (e) => (e.ok === false ? `Revue de plan : indisponible (${esc(e.erreur || "")})` : e.revise ? `Revue de plan : <b>plan réécrit</b>, ${esc(e.raison || "")}` : `Revue de plan : plan gardé, ${esc(e.raison || "")}`) + (e.fichier_manquant ? ` · fichier manquant : <code>${esc(e.fichier_manquant)}</code>` : ""),
  controle_ticket: () => "Contrôle du ticket : test présent, cohérent avec les fichiers autorisés, aucun fichier ignoré par git",
  design: (e) => (e.ok ? "Designer IA : ok" : `Designer IA : remarque (${esc(e.problemes || "")})`),
  resync: (e) => `Remise à jour avec l'intégration (${e.commits} commit(s))`,
  juge_test_erreur: (e) => `Juge du test indisponible (${esc(e.erreur || "")})`,
  reparation: (e) => `Réparation : ${esc(e.action || "")} ${esc(e.test || "")}`,
  redacteur_refus: (e) => `Rédacteur : ticket refusé par l'auditeur (${esc(e.problemes || "")})`,
  simplification: () => "Spec réécrite plus simple",
  redecoupe_abandon: () => "Redécoupage impossible",
  controles_tableau: (e) => `Contrôles relancés depuis le tableau de bord : ${e.ok ? "verts" : "rouges"}`,
  analyse_demandee: (e) => `Analyse demandée par ${esc(e.par || "")}${e.note ? ` : ${esc(e.note)}` : ""}`,
  relance_tableau: (e) => `Relancé par ${esc(e.par || "")} depuis le tableau de bord`,
  abandon_confirme: (e) => `Abandon confirmé par ${esc(e.par || "")}`,
};
function sayCode(e) {
  if (e.etape === "duree_phase") return null;
  if (e.etape && ETAPE[e.etape]) return ETAPE[e.etape](e);
  if (e.statut === "decoupe") return `Découpé en ${esc((e.sous_tickets || []).join(", "))}`;
  if (e.statut) return `État : <b>${esc(ST[e.statut] || e.statut)}</b>${e.essais != null ? ` après ${e.essais} essai(s)` : ""}${e.integre ? ", intégré à la branche d'intégration" : ""}${e.validation ? ` (validation : ${esc(e.validation)})` : ""}`;
  if (e.etape) return `${esc(e.etape)}${e.ok === true ? " : ok" : e.ok === false ? " : échec" : ""}${e.detail ? ` (${esc(String(e.detail).slice(0, 200))})` : ""}`;
  return esc(JSON.stringify(e).slice(0, 200));
}

// a two-step button instead of a browser dialog: first click arms it, the second one acts
function armed(btn, fn) {
  const label = btn.innerHTML;
  btn.dataset.label = label; // pressed() restores this, not the "Confirmer : ..." text shown while armed
  btn.addEventListener("click", () => {
    if (btn.dataset.armed) { delete btn.dataset.armed; btn.classList.remove("armed"); return fn(); }
    btn.dataset.armed = "1"; btn.innerHTML = `Confirmer : ${label}`; btn.classList.add("armed");
    setTimeout(() => { if (btn.dataset.armed) { delete btn.dataset.armed; btn.innerHTML = label; btn.classList.remove("armed"); } }, 6000);
  });
}

// A button that does something must show that the click was taken: disabled, spinner and label while it works,
// then the outcome (done / failed) for a moment. `fn` returns true or nothing on success, false to stay silent.
async function pressed(btn, label, fn, done = "Fait") {
  const html = btn.dataset.label ?? btn.innerHTML;
  btn.classList.remove("armed");
  btn.disabled = true; btn.classList.add("busy"); btn.innerHTML = `<span class="spin"></span> ${label}`;
  let ok = true;
  try { ok = (await fn()) !== false; } catch (e) { ok = false; console.error(e); }
  btn.classList.remove("busy");
  if (!btn.isConnected) return ok; // the page was redrawn meanwhile: nothing left to restore
  btn.innerHTML = ok ? `✓ ${done}` : "✗ Échec";
  btn.classList.add(ok ? "done" : "failed");
  setTimeout(() => { if (!btn.isConnected) return; btn.disabled = false; btn.innerHTML = html; btn.classList.remove("done", "failed"); }, 1800);
  return ok;
}

state.flash = {};
const flash = (key, ok, text) => { state.flash[key] = { ok, text, t: new Date().toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" }) }; };
const flashBox = (key) => { const f = state.flash[key]; return f ? `<div class="result ${f.ok ? "ok" : "err"}" style="margin:8px 0"><b>${f.ok ? "✓" : "✗"}</b> ${esc(f.text)} <span class="small muted">(${f.t})</span></div>` : ""; };
const historyLine = (v) => (v ? `<div class="small muted" style="margin-top:8px">Dernière tentative de validation (${esc(v.t)}) : ${v.ok ? "réussie" : "refusée"}, ${esc(v.message)}</div>` : "");

function conflictHtml(txt) {
  return txt.split("\n").map((l) => l.startsWith("<<<<<<<") ? `<span class="hunk">▼ ta version (main)</span>`
    : l.startsWith("=======") ? `<span class="hunk">▼ version de l'usine</span>`
    : l.startsWith(">>>>>>>") ? `<span class="hunk">▲ fin du conflit</span>` : esc(l)).join("\n");
}

function mergeBox(d, p) {
  const a = d.apercu_fusion || {};
  // 16/12 (the owner: « si j'en valide 1 le second disparaît aussi »): one branch holds them all, so the button says so
  const lot = (d.lot_a_valider || []).map((x) => x.id);
  const all = lot.length > 1 ? ` les ${lot.length} tickets (${esc(lot.join(", "))})` : "";
  if (d.bloquants.length) {
    return `<div class="result err"><b>${d.bloquants.length} fichier(s) non commité(s) bloquent la validation</b>
      <div class="small">La validation apporte aussi ces fichiers. Regarde tes modifications, puis commite-les ou mets-les de côté :</div>
      ${fileRows(p, d.bloquants)}
      <div class="row" style="margin-top:8px"><input type="text" id="u-msg" value="Travail en cours de the owner (avant validation de l'usine)" style="flex:1"></div>
      <div class="row" style="margin-top:8px"><button class="primary" data-unblock="commit">Commiter ces fichiers puis valider${all}</button>
        <button data-unblock="stash" title="Tes modifications sont gardées dans la vue Git, à réappliquer après">Mettre de côté puis valider${all}</button>
        <a href="#/git" class="small">Ouvrir la vue Git</a></div></div>`;
  }
  if (a.ok === false && a.conflits?.length) {
    return `<div class="result warn"><b>La fusion bloquera sur ${a.conflits.length} fichier(s) : main et l'usine ont modifié les mêmes lignes.</b>
      <div class="small">Choisis quelle version garder pour ces lignes seulement ; tout le reste de la fusion est appliqué normalement.</div>
      ${a.conflits.map((c) => `<div style="margin-top:8px"><code>${esc(c.fichier)}</code>${c.extraits.map((x) => `<pre class="log diff">${conflictHtml(x)}</pre>`).join("")}</div>`).join("")}
      <div class="row" style="margin-top:8px"><button class="primary" data-val="mienne">Valider${all} en gardant ma version</button><button data-val="usine">Valider${all} en gardant la version de l'usine</button></div></div>`;
  }
  return `<div class="result ok"><b>✓ La fusion passera sans conflit.</b>
    <div class="row" style="margin-top:8px"><button class="primary" data-val="">Valider${all}</button></div></div>`;
}

function resultBox(v, p) {
  if (!v) return "";
  const files = v.fichiers || [];
  let unblock = "";
  if (!v.ok && files.length && v.cause === "non_commite") {
    unblock = `<div style="margin-top:10px"><div class="small muted">Tes fichiers non commités que la validation apporte aussi :</div>${fileRows(p, files)}
      <div class="row" style="margin-top:8px"><input type="text" id="u-msg" value="Travail en cours de the owner (avant validation de l'usine)" style="flex:1"></div>
      <div class="row" style="margin-top:8px"><button class="primary" data-unblock="commit">Commiter ces fichiers puis valider</button>
        <button data-unblock="stash" title="Tes modifications sont gardées dans la vue Git, à réappliquer après">Mettre de côté puis valider</button>
        <a href="#/git" class="small">Ouvrir la vue Git</a></div></div>`;
  } else if (!v.ok && files.length) {
    unblock = `<div style="margin-top:10px"><div class="small muted">Fichiers en conflit :</div>${fileRows(p, files)}<div class="small" style="margin-top:6px"><a href="#/git">Ouvrir la vue Git</a></div></div>`;
  }
  return `<div class="result ${v.ok ? "ok" : "err"}"><b>${v.ok ? "✓ Validé" : "✗ Validation refusée, rien n'a changé"}</b> <span class="small muted">(${esc(v.t)})</span><div>${esc(v.message)}</div>${unblock}</div>`;
}
const miniCard = (p, t, here) => `<a class="node ${here ? "sel" : ""}" href="#/code/${esc(p)}/${esc(t.id)}" style="text-decoration:none;color:inherit">
  <div class="spread"><b>${esc(t.id)}</b>${codePill(t.statut)}</div><div class="title small">${esc(t.titre)}</div></a>`;

// The ticket's progression, like the workflow graph of the other tickets: one node per step of the factory's loop, for the
// attempt in progress (or the last one), with the attempts above it.
const PIPE = [
  ["controle", "Contrôle du ticket", ["controle_ticket"], ""],
  ["reference", "Référence", ["non_regression_reference"], "non-régression (référence)"],
  ["architecte", "Plan (architecte)", ["architecte"], "architecte"],
  ["dev", "Développeur", ["dev", "progres"], "développeur"],
  ["controles", "Tests du ticket", ["controles"], "contrôles"],
  ["lint", "Relecture auto", ["lint"], "lint"],
  ["nr", "Non-régression", ["non_regression"], "non-régression"],
  ["relecture", "Relecteur IA", ["relecture"], "relecture"],
  ["capture", "Écran", ["capture", "design"], "capture"],
  ["integration", "Intégration", ["integration_echec"], "intégration"],
  ["validation", "Ta validation", [], ""],
];
// 14/12 (the owner): the loops that bring a ticket BACK to an earlier step, drawn under the steps they link
// [key, label, journal steps, phase, first column, span, way back]
const LOOPS = [
  ["revue", "Revue de plan", ["revue_plan"], "revue de plan", 2, 2, "Tests du ticket ratés 2 fois → le plan est relu, réécrit si besoin → ↑ Plan"],
  ["regles", "Amélioration des règles", ["regles"], "amélioration des règles", 4, 2, "Tests du ticket ratés → règles pour l'essai suivant → ↑ Développeur"],
  ["juge", "Juge du test", ["juge_test", "juge_test_corrige", "juge_test_non_prouve", "juge_test_erreur"], "juge du test", 6, 1, "Même erreur 2 fois → le test est-il faux ? → ↑ Tests du ticket"],
  ["retour", "Retour au développeur", [], "", 7, 3, "Relecture, non-régression, relecteur ou écran refuse → ↑ Développeur (essai suivant)"],
  ["reprise", "Simplifier ou redécouper", ["spec_simplifiee", "simplification_echec", "redecoupe_refus", "redecoupe_abandon"], "simplification de la spec|redécoupage", 10, 2, "Budget atteint ou même erreur 3 fois → spec simplifiée (↑ Plan) ou nouveaux tickets"],
];
const GUARD_FAIL = { test_introuvable: "test introuvable", test_incoherent: "test incohérent avec les fichiers", fichier_ignore_par_git: "fichier ignoré par git" };
function pipeline(d) {
  const t = d.ticket, J = d.journal;
  const n = d.en_cours ? Number(d.etat_usine.essai || 0) : Math.max(0, ...J.map((e) => Number(e.essai || 0)));
  const before = ["architecte", "non_regression_reference", "controle_ticket"]; // done once, before the first attempt
  const ofAttempt = J.filter((e) => Number(e.essai || 0) === n || before.includes(e.etape));
  const phase = d.en_cours ? String(d.etat_usine.phase || "") : "";
  const status = (keys, ph) => {
    const evs = ofAttempt.filter((e) => keys.includes(e.etape));
    if (d.en_cours && ph && phase.startsWith(ph) && !(ph === "non-régression" && phase.includes("référence"))) return "run";
    if (!evs.length) return "wait";
    return evs.some((e) => e.ok === false || e.etape === "integration_echec") ? "err" : "ok";
  };
  const nodes = PIPE.map(([k, label, keys, ph]) => {
    let st = status(keys, ph), note = "";
    if (k === "dev") note = n ? `essai ${n}` : "";
    if ((k === "reference" || k === "architecte" || k === "controle") && st === "wait" && n > 0) st = "ok"; // older than the journal kept on the page
    if (k === "architecte" && J.some((e) => e.etape === "revue_plan" && e.revise)) note = "plan revu";
    if (k === "controle") {
      const g = J.filter((e) => GUARD_FAIL[e.raison]).slice(-1)[0];
      if (g && t.statut === "bloque") { st = "err"; note = `${GUARD_FAIL[g.raison]} : ${(g.tests || g.fichiers || []).join(", ")}`; }
    }
    if (k === "integration") st = t.integre ? "ok" : st;
    if (k === "validation") st = t.statut === "fait" ? "ok" : t.statut === "a_valider" ? "ask" : "wait";
    const last = ofAttempt.filter((e) => keys.includes(e.etape)).slice(-1)[0];
    if (k === "capture") note = last && last.page ? `page ${last.page}` : st === "wait" ? "si l'écran change" : "";
    if (last && st === "err") note = sayCode(last)?.replace(/<[^>]+>/g, "").slice(0, 90) || note;
    return { k, label, st, note };
  });
  const back = J.filter((e) => ["lint", "non_regression", "relecture", "capture"].includes(e.etape) && e.ok === false);
  const loops = LOOPS.map(([k, label, keys, ph, col, span, way]) => {
    const evs = k === "retour" ? back : J.filter((e) => keys.includes(e.etape));
    let st = !evs.length ? "wait" : evs[evs.length - 1].ok === false && k !== "retour" ? "err" : "ok";
    if (d.en_cours && ph && ph.split("|").some((p) => phase.startsWith(p))) st = "run";
    if (k === "reprise" && t.statut === "decoupe") st = "ok";
    let note = evs.length ? `${evs.length} fois` : "pas utilisé";
    const lastL = evs[evs.length - 1];
    if (k === "regles" && t.regles?.length) note = `${t.regles.length} règle(s) en vigueur`;
    if (k === "revue" && lastL) note = `${evs.length} revue(s)${evs.some((e) => e.revise) ? ", plan réécrit" : ", plan gardé"}`;
    if (k === "retour" && lastL) note = `${evs.length} fois, dernier : ${({ lint: "relecture auto", non_regression: "non-régression", relecture: "relecteur IA", capture: "écran" })[lastL.etape]}`;
    return { k, label, st, note, col, span, way, detail: lastL ? sayCode(lastL)?.replace(/<[^>]+>/g, "") : "" };
  });
  const kind = { ok: "ok", err: "err", run: "run", wait: "wait", ask: "ask" };
  const lbl = { ok: "fait", err: "raté", run: "en cours", wait: "à venir", ask: "à toi" };
  const pillK = { ok: "succeeded", err: "failed", run: "running", wait: "pending", ask: "waiting_decision" };
  const tries = d.tentatives.map((x) => `<span class="pill s-${x.echec ? "failed" : "succeeded"}" title="${esc(x.extrait || "")}">essai ${esc(x.essai)} ${x.echec ? `raté : ${esc(x.echec)}` : "réussi"}</span>`).join(" ");
  const rules = (t.regles || []).length ? `<details style="margin-top:10px"><summary class="small muted">Règles apprises sur ce ticket (lues par le développeur à chaque essai)</summary><ul class="small">${t.regles.map((r) => `<li>${esc(r)}</li>`).join("")}</ul></details>` : "";
  return `<div class="card"><div class="spread"><h3>Progression${n ? ` · essai ${n}` : ""}</h3>${d.en_cours ? `<span class="small muted"><span class="spin"></span> mise à jour toutes les 10 s</span>` : ""}</div>
    ${tries ? `<div class="row" style="margin-bottom:10px">${tries}</div>` : ""}
    <div class="pipe pipe-grid">${nodes.map((x, i) => `<div class="node k-${kind[x.st]}${i < nodes.length - 1 ? " has-next" : ""}" style="grid-column:${i + 1}" title="${esc(x.note)}">
      <div class="spread"><b class="small">${esc(x.label)}</b></div><span class="pill s-${pillK[x.st]}">${x.st === "run" ? `<span class="spin"></span> ` : ""}${lbl[x.st]}</span>
      ${x.note ? `<div class="comp">${esc(x.note)}</div>` : ""}</div>`).join("")}
    <div class="loops-label small muted" style="grid-column:1/-1">Boucles de retour</div>
    ${loops.map((x) => `<div class="node loop k-${kind[x.st]}" style="grid-column:${x.col} / span ${x.span}" title="${esc(x.detail || x.way)}">
      <div class="loop-up">↑</div><b class="small">${esc(x.label)}</b> <span class="pill s-${pillK[x.st]}">${x.st === "run" ? `<span class="spin"></span> en cours` : esc(x.note)}</span>
      <div class="comp">${esc(x.way)}</div></div>`).join("")}</div>${rules}</div>`;
}

// 18/12 (the owner: « je valide souvent sans comprendre »): a plain-language summary of a ticket waiting for validation,
// built from what the ticket page already knows: the request, what was done, the proof, the risk
function resumeClair(d) {
  const t = d.ticket;
  const spec = String(d.spec || "").replace(/\s+/g, " ").trim();
  const demande = spec ? (spec.length > 320 ? `${spec.slice(0, 320)}…` : spec) : "(pas de description)";
  const commits = d.commits || [];
  const nbFichiers = new Set(commits.flatMap((c) => String(c.fichiers || "").split("\n").map((l) => l.trim()).filter(Boolean))).size || (t.fichiers || []).length;
  const fait = commits.length
    ? `${commits.length} modification(s) enregistrée(s) dans ${nbFichiers} fichier(s) : ${commits.slice(0, 3).map((c) => esc(c.message)).join(" ; ")}${commits.length > 3 ? "…" : ""}`
    : `Modification de ${nbFichiers} fichier(s) : ${(t.fichiers || []).slice(0, 4).map(esc).join(", ") || "—"}`;
  const nbTests = (t.controles || []).length, essais = t.essais || 0;
  const cr = d.controles_relances;
  const preuve = [
    `${nbTests} test(s) propre(s) au ticket${essais ? `, réussis à l'essai ${esc(essais)}` : ""}`,
    cr ? `contrôles relancés le ${esc(cr.t)} : ${cr.ok ? "tous verts" : "ROUGES"}` : "contrôles pas encore relancés par toi",
    d.captures?.length ? `${d.captures.length} capture(s) d'écran à regarder plus bas` : "",
  ].filter(Boolean).join(" · ");
  const risques = [];
  let niveau = "faible";
  if (cr && !cr.ok) { niveau = "élevé"; risques.push("les contrôles relancés sont rouges"); }
  if ((d.bloquants || []).length) { niveau = "élevé"; risques.push(`${d.bloquants.length} fichier(s) à toi non commité(s) bloquent la validation`); }
  if (d.apercu_fusion?.ok === false && d.apercu_fusion.conflits?.length) { if (niveau === "faible") niveau = "moyen"; risques.push(`conflit prévu sur ${d.apercu_fusion.conflits.length} fichier(s) : tu devras choisir une version`); }
  const lot = d.lot_a_valider || [];
  if (lot.length > 1) { if (niveau === "faible") niveau = "moyen"; risques.push(`valider passe aussi ${lot.length - 1} autre(s) ticket(s) en « fait »`); }
  if (essais >= 3) { if (niveau === "faible") niveau = "moyen"; risques.push(`il a fallu ${essais} essais`); }
  if (nbFichiers > 8) risques.push(`beaucoup de fichiers touchés (${nbFichiers})`);
  const risque = risques.length ? risques.join(" ; ") : "rien de particulier : fusion sans conflit, tests verts";
  return { demande, fait, preuve, niveau, risque };
}

function resumeCard(d, p, { lien = false } = {}) {
  const r = resumeClair(d), t = d.ticket;
  const tone = { faible: "ok", moyen: "warn", "élevé": "err" }[r.niveau];
  return `<div class="card situation tone-${tone}"><div class="sit-head">${lien ? `<a href="#/code/${esc(p)}/${esc(t.id)}"><b>${esc(t.id)}</b> ${esc(t.titre)}</a>` : "En clair, avant de valider"} <span class="small off">· risque ${esc(r.niveau)}</span></div>
    <div class="sit-line"><span>Demande</span><div>${esc(r.demande)}</div></div>
    <div class="sit-line"><span>Ce qui a été fait</span><div>${r.fait}</div></div>
    <div class="sit-line"><span>Preuve</span><div>${r.preuve}</div></div>
    <div class="sit-line"><span>Risque</span><div>${esc(r.risque)}</div></div>
    ${lien ? `<div class="row" style="margin-top:8px"><a class="button primary" href="#/code/${esc(p)}/${esc(t.id)}">Voir le détail et valider</a></div>` : ""}</div>`;
}

// the list behind « À valider » on the Overview: every ticket waiting for the owner, with its plain summary
async function valider(only) {
  $("#main").innerHTML = `<h1>Tickets à valider</h1><div class="empty">Chargement des tickets et de leur état git…</div>`;
  const fs = (await api("/api/code")).filter((f) => !only || f.project === only);
  const rows = [];
  for (const f of fs) {
    const tks = await fetch(`/api/code/${encodeURIComponent(f.project)}/tickets`).then((r) => (r.ok ? r.json() : [])).catch(() => []);
    for (const t of tks.filter((x) => x.statut === "a_valider")) rows.push([f.project, t.id]);
  }
  const cards = await Promise.all(rows.map(async ([p, id]) => {
    try { return resumeCard(await api(`/api/code/${encodeURIComponent(p)}/tickets/${encodeURIComponent(id)}`), p, { lien: true }); }
    catch (e) { return `<div class="card"><a href="#/code/${esc(p)}/${esc(id)}"><b>${esc(id)}</b></a> <span class="small off">résumé indisponible (${esc(e.message)})</span></div>`; }
  }));
  if (parseRoute()[0] !== "valider") return;
  $("#main").innerHTML = `<div class="small"><a href="#/">← Vue d'ensemble</a></div><h1>Tickets à valider${only ? ` · ${esc(only)}` : ""}</h1>
    <p class="muted small">Pour chacun : ce qui était demandé, ce que l'usine a fait, la preuve que ça marche, et le risque. Le bouton Valider est sur la page du ticket.</p>
    ${cards.join("") || `<div class="card empty">Rien à valider pour l'instant.</div>`}`;
}

let codeTicketTimer = null;
async function codeTicketView(p, id) {
  clearTimeout(codeTicketTimer);
  if (!$("#main").dataset.view || $("#main").dataset.view !== `code:${p}/${id}`) $("#main").innerHTML = `<div class="empty">Chargement du ticket ${esc(id)} et de l'état git du dépôt…</div>`;
  $("#main").dataset.view = `code:${p}/${id}`;
  const d = await api(`/api/code/${encodeURIComponent(p)}/tickets/${encodeURIComponent(id)}`);
  const t = d.ticket, st = t.statut;
  const capPage = (n) => { const e = d.journal.filter((x) => x.etape === "capture" && String(x.png || "").endsWith(n)).slice(-1)[0]; return e && e.page ? `<div class="small muted" style="margin-top:10px">${esc(n)} · page <code>${esc(e.page)}</code></div>` : `<div class="small muted" style="margin-top:10px">${esc(n)} · page non notée (capture d'avant le 14/12 : sans page dans le ticket, c'était l'accueil mobile, pas l'écran du ticket)</div>`; };
  const caps = d.captures.map((n) => capPage(n) + `<a href="/code-captures/${esc(p)}/${esc(id)}/${esc(n)}" target="_blank"><img src="/code-captures/${esc(p)}/${esc(id)}/${esc(n)}" alt="${esc(n)}" style="max-width:100%;border:1px solid var(--border);border-radius:8px;margin-top:8px"></a>`).join("");
  const others = d.lot_a_valider.filter((x) => x.id !== id);
  let todo = "";
  if (st === "a_valider") {
    todo = `${resumeCard(d, p)}<div class="card situation tone-warn"><div class="sit-head">À toi : vérifier puis valider</div>
      <div class="sit-line"><span>Comment vérifier</span><div>${d.comment_verifier.map(esc).join("<br>") || "—"}</div></div>
      ${d.controles_relances ? `<div class="sit-line"><span>Contrôles relancés</span><div>${d.controles_relances.ok ? "<b class='ok'>verts</b>" : "<b class='err'>rouges</b>"} le ${esc(d.controles_relances.t)}
        <details><summary class="small muted">détail</summary>${d.controles_relances.resultats.map((r) => `<pre class="log">$ ${esc(r.cmd)}\n→ code ${esc(r.code)}\n${esc(r.sortie)}</pre>`).join("")}</details></div></div>` : ""}
      ${others.length ? `<div class="sit-line"><span>Avec lui</span><div><b>Impossible de valider ${esc(id)} seul</b> : leur code est empilé sur la même branche. Valider les passe tous en « fait » :<br>${others.map((x) => `<a href="#/code/${esc(p)}/${esc(x.id)}">${esc(x.id)}</a> ${esc(x.titre)}`).join("<br>")}</div></div>` : ""}
      ${flashBox(id)}
      ${mergeBox(d, p)}
      <div class="row" style="margin-top:10px"><button id="c-ctl">Relancer les contrôles</button><span id="c-busy" class="small muted"></span></div>
      ${historyLine(d.validation_tableau)}</div>`;
  } else if (st === "bloque") {
    todo = `<div class="card situation tone-err"><div class="sit-head">Bloqué après ${esc(t.essais || 0)} essai(s)</div>
      ${t.raison_blocage ? `<div class="sit-line"><span>Raison</span><div>${esc(t.raison_blocage)}</div></div>` : ""}
      ${t.dernier_retour ? `<div class="sit-line"><span>Dernier retour</span><div><pre class="log">${esc(t.dernier_retour)}</pre></div></div>` : ""}
      ${t.analyse_demandee ? `<div class="sit-line"><span>Analyse</span><div>demandée le ${esc(t.analyse_demandee)} : la supervision (Claude) la traite à son prochain passage (8 h, 12 h, 18 h 30)</div></div>` : ""}
      <div class="row" style="margin-top:12px"><input type="text" id="c-note" placeholder="Une piste pour l'analyse (facultatif)" style="flex:1">
        <button class="primary" id="c-ana">Envoyer à Claude pour analyse</button><button id="c-rel" title="Remet le ticket dans la file, essais remis à zéro">Relancer tel quel</button></div></div>`;
  } else if (st === "abandonne") {
    todo = `<div class="card situation tone-off"><div class="sit-head">Abandonné</div>
      ${t.raison_blocage || t.dernier_retour ? `<div class="sit-line"><span>Pourquoi</span><div>${esc(t.raison_blocage || t.dernier_retour)}</div></div>` : ""}
      <div class="row" style="margin-top:12px"><button class="danger" id="c-ab">Confirmer l'abandon et le retirer du backlog</button></div></div>`;
  } else {
    todo = `<div class="card situation tone-${st === "fait" ? "ok" : "run"}"><div class="sit-head">${d.en_cours ? "En cours" : esc(d.fait_par || ST[st] || st)}</div>${d.en_cours ? `<div class="sit-line"><span>En ce moment</span><div><span class="spin"></span> l'usine travaille dessus : <b>${esc(d.etat_usine.phase || "")}</b>${d.etat_usine.essai ? `, essai ${esc(d.etat_usine.essai)}` : ""}${d.etat_usine.phase_ts ? `, depuis ${Math.max(0, Math.round((Date.now() / 1000 - d.etat_usine.phase_ts) / 60))} min` : ""}</div></div>` : ""}${st === "fait" ? resultBox(d.validation_tableau, p) : ""}</div>`;
  }
  const journal = d.journal.map((e) => [e, sayCode(e)]).filter(([, s]) => s);
  $("#main").innerHTML = `<div class="back-row"><a class="back-link" href="#/dev/${esc(p)}">← Studio Dev</a></div>
    <div class="spread"><h1>${esc(t.id)} · ${esc(t.titre)}</h1>${codePill(st)}</div>
    <div class="small muted" style="margin:-8px 0 16px">${esc(d.fait_par)}${t.origine ? ` · issu de ${esc(t.origine)}` : ""}${t.auteur ? ` · écrit par ${esc(t.auteur)}` : ""}</div>
    ${todo}
    ${pipeline(d)}
    <div class="ticket-layout"><div>
      <div class="card"><h3>De quoi il s'agit</h3><div class="spec">${esc(d.spec)}</div>
        ${d.spec_initiale && d.spec_initiale !== d.spec ? `<details><summary class="small muted">Spec initiale (avant simplification)</summary><div class="spec">${esc(d.spec_initiale)}</div></details>` : ""}
        <dl class="kv" style="margin-top:10px"><dt>Fichiers</dt><dd>${(t.fichiers || []).map(esc).join("<br>") || "—"}</dd>
          <dt>Tests du ticket</dt><dd>${(t.controles || []).map((c) => `<code>${esc(typeof c === "string" ? c : c.cmd)}</code>`).join("<br>") || "—"}</dd></dl></div>
      ${caps ? `<div class="card"><h3>Ce que l'usine a vu à l'écran</h3>${caps}</div>` : ""}
      ${d.parent || d.sous_tickets.length ? `<div class="card"><h3>Découpage</h3><div class="graph">
        ${d.parent ? `<div class="wave"><div class="wave-label">TICKET D'ORIGINE</div><div class="wave-nodes">${miniCard(p, d.parent)}</div></div>` : ""}
        <div class="wave"><div class="wave-label">CE TICKET</div><div class="wave-nodes">${miniCard(p, { id: t.id, titre: t.titre, statut: st }, true)}</div></div>
        ${d.sous_tickets.length ? `<div class="wave"><div class="wave-label">DÉCOUPÉ EN</div><div class="wave-nodes">${d.sous_tickets.map((x) => miniCard(p, x)).join("")}</div></div>` : ""}
      </div></div>` : ""}
      ${d.plan ? `<div class="card"><h3>Plan d'origine (${esc(t.origine)}${t.increment ? `, incrément ${esc(t.increment)}` : ""})</h3><div class="spec">${esc(d.plan)}</div></div>` : ""}
      ${d.commits.length ? `<div class="card"><h3>Code livré</h3>${d.commits.map((c) => `<div style="margin-bottom:10px"><div class="spread"><b>${esc(c.message)}</b><span class="small ${c.dans_main ? "" : "muted"}">${c.dans_main ? "dans main" : "pas encore dans main"}</span></div>
        <div class="small off">${esc(c.sha)} · ${esc(c.quand)}</div><pre class="log">${esc(c.fichiers)}</pre></div>`).join("")}</div>` : ""}
    </div><div class="panel">
      ${webCard(d.web)}
      <div class="card"><h3>Déroulé</h3><div class="timeline">${journal.slice().reverse().map(([e, s]) => `<div class="ev"><time>${esc((e.t || "").slice(5, 16))}</time><div>${s}</div></div>`).join("") || `<div class="empty">Rien dans le journal pour ce ticket.</div>`}</div></div>
      ${d.tentatives.length ? `<div class="card"><h3>Essais</h3>${d.tentatives.map((x) => `<details><summary>Essai ${esc(x.essai)} · ${esc(x.t)} · ${x.echec ? `<span class="err">raté : ${esc(x.echec)}</span>` : "<span class='ok'>réussi</span>"}</summary>${x.extrait ? `<pre class="log">${esc(x.extrait)}</pre>` : ""}</details>`).join("")}</div>` : ""}
      ${d.plan_ticket ? `<div class="card"><details><summary><h3 style="display:inline">Plan de l'architecte</h3></summary><div class="spec">${esc(d.plan_ticket)}</div></details></div>` : ""}
      ${d.rapport ? `<div class="card"><details><summary><h3 style="display:inline">Rapport de livraison</h3></summary><pre class="log">${esc(d.rapport)}</pre></details></div>` : ""}
    </div></div>`;
  const act = async (action, extra = {}) => api(`/api/code/${encodeURIComponent(p)}/tickets/${encodeURIComponent(id)}`, { action, by: "the owner", ...extra });
  const busy = (txt) => { const b = $("#c-busy"); if (b) b.textContent = txt; document.querySelectorAll("#main button").forEach((x) => (x.disabled = !!txt)); };
  const working = (btn, label, note) => {
    document.querySelectorAll("#main button").forEach((x) => (x.disabled = true));
    btn.innerHTML = `<span class="spin"></span> ${label}`; btn.classList.add("busy");
    const b = $("#c-busy"); if (b) b.textContent = note || "";
  };
  $("#c-ctl")?.addEventListener("click", async (e) => {
    working(e.currentTarget, "Contrôles en cours…", "les tests tournent dans la copie d'intégration, cela peut prendre quelques minutes");
    try { const r = await act("controles"); flash(id, r.ok, r.ok ? "Contrôles verts." : "Contrôles rouges : voir le détail ci-dessous."); }
    catch (err) { flash(id, false, err.message); }
    codeTicketView(p, id);
  });
  document.querySelectorAll("[data-val]").forEach((btn) => armed(btn, async () => {
    working(btn, "Fusion en cours…", "fusion de la branche d'intégration dans main");
    try { const r = await act("valider", { garder: btn.dataset.val }); flash(id, true, r.message); }
    catch (err) { flash(id, false, err.message); }
    codeTicketView(p, id);
  }));
  document.querySelectorAll("[data-unblock]").forEach((btn) => armed(btn, async () => {
    const how = btn.dataset.unblock;
    working(btn, how === "commit" ? "Commit puis fusion…" : "Mise de côté puis fusion…");
    let step = "";
    try {
      const g = await api(`/api/git/${encodeURIComponent(p)}`, { action: how, paths: d.bloquants, message: $("#u-msg").value });
      step = g.message + " ";
      const r = await act("valider");
      flash(id, true, step + r.message);
    } catch (err) { flash(id, false, step ? `${step}La fusion n'est pas encore passée : ${err.message}` : err.message); }
    codeTicketView(p, id);
  }));
  $("#c-ana")?.addEventListener("click", async (e) => { const ok = await pressed(e.currentTarget, "Envoi…", async () => { await act("analyse", { note: $("#c-note").value }); flash(id, true, "Analyse demandée : la supervision la traitera à son prochain passage."); return true; }, "Demandée"); if (ok) setTimeout(() => codeTicketView(p, id), 1200); });
  const rel = $("#c-rel"); if (rel) rel.addEventListener("click", async () => { working(rel, "Relance…"); try { await act("relancer"); flash(id, true, `${id} remis dans la file.`); } catch (err) { flash(id, false, err.message); } codeTicketView(p, id); });
  if (d.en_cours || d.ticket.statut === "a_faire") codeTicketTimer = setTimeout(() => { const [sp, a, b] = parseRoute(); if (sp === "codeTicketView" && a === p && b === id) codeTicketView(p, id); }, 10000);
  const ab = $("#c-ab"); if (ab) armed(ab, async () => { const ok = await pressed(ab, "Retrait…", async () => { await act("abandon"); toast(`${id} retiré du backlog`); return true; }, "Retiré"); if (ok) setTimeout(() => { location.hash = "#/tickets"; }, 900); else { flash(id, false, "Le ticket n'a pas pu être retiré."); codeTicketView(p, id); } });
}

// ------------------------------------------------------------------ 4c. git view of a project's repository

// files listed with a diff toggle; used by the Git view and by a refused validation
function fileRows(p, files, { checks = false, blocking = null } = {}) {
  return `<div class="files">${files.map((f) => {
    const path = typeof f === "string" ? f : f.chemin;
    return `<div class="file"><div class="row">
      ${checks ? `<input type="checkbox" class="fsel" value="${esc(path)}" ${blocking && f.touche_validation ? "checked" : ""}>` : ""}
      <code style="flex:1">${esc(path)}</code>
      ${typeof f === "object" ? `<span class="small muted">${esc(f.etat)}</span>` : ""}
      ${typeof f === "object" && f.touche_validation ? `<span class="pill s-blocked">bloque la validation</span>` : ""}
      <button class="ghost small" data-diff="${esc(p)}|${esc(path)}">voir le diff</button></div>
      <pre class="log diff" hidden></pre></div>`;
  }).join("")}</div>`;
}

document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-diff]");
  if (!b) return;
  const pre = b.closest(".file").querySelector("pre.diff");
  if (!pre.hidden) { pre.hidden = true; b.textContent = "voir le diff"; return; }
  const [p, path] = b.dataset.diff.split("|");
  b.textContent = "…";
  const d = await api(`/api/git/${encodeURIComponent(p)}`, { action: "diff", path });
  pre.innerHTML = colorDiff(d.diff) + (d.coupe ? "\n… (coupé)" : "");
  pre.hidden = false; b.textContent = "masquer le diff";
});

const colorDiff = (txt) => esc(txt).split("\n").map((l) =>
  l.startsWith("+") && !l.startsWith("+++") ? `<span class="add">${l}</span>` : l.startsWith("-") && !l.startsWith("---") ? `<span class="del">${l}</span>` : l.startsWith("@@") ? `<span class="hunk">${l}</span>` : l).join("\n");

const GIT_VIEWS = [
  ["travail", "Travail non commité"],
  ["validation", "Validation"],
  ["branches", "Branches & commits"],
];

async function gitView(arg, arg2, tab) {
  if ($("#main").dataset.view !== "git") $("#main").innerHTML = `<div class="empty"><span class="spin"></span> Lecture du dépôt git…</div>`;
  $("#main").dataset.view = "git";
  const projects = await api("/api/git");
  const header = `<h1>Git</h1>${codeSpaceTabs("git")}`;
  if (!projects.length) { $("#main").innerHTML = `${header}<div class="card empty">Aucun projet avec un dossier (root) dans usine.toml.</div>`; return; }
  const project = projects.find((p) => p.project === tab) || projects.find((p) => p.project === state.gitProject) || projects[0];
  state.gitProject = project.project;
  const vue = GIT_VIEWS.some(([k]) => k === state.params.vue) ? state.params.vue : "travail";
  const projectTabs = tabBar(projects.map((p) => ({ key: p.project, label: p.name || p.project, href: hashOf("/git", { tab: p.project, vue }) })), project.project);
  let g;
  try { g = await api(`/api/git/${encodeURIComponent(project.project)}`); }
  catch (e) {
    if (isStale(e)) throw e;
    $("#main").innerHTML = `${header}${projectTabs}<div class="card">${esc(project.name)} : dépôt illisible (${esc(project.root)})</div>`;
    return;
  }
  const blocking = g.travail.filter((f) => f.touche_validation);
  const showAll = state.gitAll?.[project.project];
  const list = showAll || !blocking.length ? g.travail : blocking;
  const counts = { travail: g.travail.length, validation: g.apporte_validation.length, branches: g.branches.length };
  const subTabs = tabBar(GIT_VIEWS.map(([key, label]) => ({ key, label, n: counts[key], href: hashOf("/git", { tab: project.project, vue: key }) })), vue);
  const work = `<div class="card"><h3>Travail non commité (${g.travail.length})</h3>
      ${blocking.length ? `<div class="result err" style="margin:0 0 10px"><b>${blocking.length} fichier(s) bloquent la validation</b><div class="small">La validation apporte aussi ces fichiers : commite-les ou mets-les de côté.</div></div>` : ""}
      ${blocking.length && g.travail.length > blocking.length ? `<div class="row small" style="margin-bottom:6px"><button class="ghost" data-gitall="${esc(project.project)}">${showAll ? "seulement ceux qui bloquent" : `voir les ${g.travail.length} fichiers`}</button></div>` : ""}
      ${flashBox("git:" + project.project)}
      <div class="git-files" data-project="${esc(project.project)}">
      ${list.length ? `<label class="row small" style="margin-bottom:4px"><input type="checkbox" class="fall"> tout cocher (${list.length})</label>` : ""}
      ${fileRows(project.project, list, { checks: true, blocking: blocking.length })}
      ${g.travail.length ? `<div class="row" style="margin-top:10px"><input type="text" class="gmsg" placeholder="Message du commit (facultatif)" value="${esc(blocking.length ? "Travail en cours de the owner (avant validation de l'usine)" : `Travail de the owner du ${new Date().toLocaleString("fr-FR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })}`)}" style="flex:1">
        <button class="primary" data-gitact="commit">Commiter la sélection</button><button data-gitact="stash">Mettre de côté</button></div>` : `<div class="empty">Rien à commiter.</div>`}</div></div>`;
  const validation = `<div class="card"><h3>Ce que la validation apportera dans ${esc(g.principale)}</h3>
      ${g.apercu_fusion ? (g.apercu_fusion.ok ? `<div class="result ok" style="margin:0 0 8px"><b>✓ La fusion passera sans conflit.</b></div>`
        : `<div class="result warn" style="margin:0 0 8px"><b>Conflit prévu sur ${g.apercu_fusion.conflits.length} fichier(s)</b> : ${g.apercu_fusion.conflits.map((c) => `<code>${esc(c.fichier)}</code>`).join(", ")}. Tu choisiras quelle version garder au moment de valider.</div>`) : ""}
      ${g.a_valider ? `<div style="margin-bottom:8px"><a class="button primary" href="#/code/${esc(project.project)}/${esc(g.a_valider)}">Aller valider</a></div>` : ""}
      ${g.apporte_validation.length ? `<div class="small muted" style="margin-bottom:6px">${g.apporte_validation.length} commit(s), ${g.fichiers_validation} fichier(s) · valide depuis la page d'un ticket « à valider » (<a href="#/tickets?tab=code">Tickets de code</a>)</div>
        <div class="list small">${g.apporte_validation.map((c) => `<div><b>${esc(c.message)}</b><div class="off">${esc(c.sha)} · ${esc(c.quand)} · ${esc(c.auteur)}</div></div>`).join("")}</div>` : `<div class="empty">Rien : main contient déjà tout.</div>`}</div>`;
  const branches = `<div class="card"><h3>Branches</h3><table><tbody>${g.branches_cles.map((b) => `<tr><td><code>${esc(b.nom)}</code></td><td class="small">${b.nom === g.principale ? "branche principale" : `${b.en_avance ?? "?"} commit(s) d'avance, ${b.en_retard ?? "?"} de retard sur ${esc(g.principale)}`}</td></tr>`).join("")}</tbody></table>
      <details><summary class="small muted">Toutes les branches (${g.branches.length})</summary><div class="list small">${g.branches.map((b) => `<div><code>${esc(b.nom)}</code> <span class="off">${esc(b.quand)}</span> ${esc(b.dernier)}</div>`).join("")}</div></details></div>
    ${g.stashes.length ? `<div class="card"><h3>Mis de côté</h3><div class="list small">${g.stashes.map((s) => `<div class="spread"><span>${esc(s.message)} <span class="off">${esc(s.quand)}</span></span><button data-unstash="${esc(project.project)}|${esc(s.ref)}">Réappliquer</button></div>`).join("")}</div></div>` : ""}
    <div class="card"><h3>Derniers commits de ${esc(g.principale)}</h3><div class="list small">${g.commits_main.map((c) => `<div><b>${esc(c.message)}</b><div class="off">${esc(c.sha)} · ${esc(c.quand)} · ${esc(c.auteur)}</div></div>`).join("")}</div></div>`;
  const body = vue === "travail" ? work : vue === "validation" ? validation : branches;
  $("#main").innerHTML = `${header}${projectTabs}
    <h2 style="margin-top:8px">${esc(project.name)} <span class="small muted">${esc(g.racine)} · sur <b>${esc(g.branche)}</b></span></h2>
    ${subTabs}${body}`;
}
document.addEventListener("change", (e) => {
  if (!e.target.classList.contains("fall")) return;
  e.target.closest(".git-files").querySelectorAll(".fsel").forEach((x) => (x.checked = e.target.checked));
});

document.addEventListener("click", async (e) => {
  const all = e.target.closest("[data-gitall]");
  if (all) { state.gitAll = { ...(state.gitAll || {}), [all.dataset.gitall]: !state.gitAll?.[all.dataset.gitall] }; return render(); }
  const un = e.target.closest("[data-unstash]");
  if (un) {
    const [p, ref] = un.dataset.unstash.split("|");
    if (!un.dataset.armed) { un.dataset.armed = "1"; un.textContent = "Confirmer : réappliquer"; return; }
    un.disabled = true; un.innerHTML = `<span class="spin"></span> Réapplication…`;
    try { await api(`/api/git/${encodeURIComponent(p)}`, { action: "unstash", ref }); flash("git:" + p, true, "Modifications réappliquées."); }
    catch (err) { flash("git:" + p, false, err.message); }
    return render();
  }
  const b = e.target.closest("[data-gitact]");
  if (!b) return;
  const box = b.closest(".git-files"), p = box.dataset.project;
  const paths = [...box.querySelectorAll(".fsel:checked")].map((x) => x.value);
  if (!paths.length) return toast("Coche au moins un fichier");
  const message = box.querySelector(".gmsg").value;
  b.disabled = true; b.innerHTML = `<span class="spin"></span> ${b.dataset.gitact === "commit" ? "Commit…" : "Mise de côté…"}`;
  try { const r = await api(`/api/git/${encodeURIComponent(p)}`, { action: b.dataset.gitact, paths, message }); flash("git:" + p, true, r.message); }
  catch (err) { flash("git:" + p, false, err.message); }
  render();
});

// ------------------------------------------------------------------ 5. communication

const TALK_TABS = [["decider", "À décider"], ["fil", "Fil"]];

async function talk(arg, arg2, tab) {
  const decisions = await api("/api/decisions");
  const active = tab === "fil" ? "fil" : tab === "decider" ? "decider" : (decisions.length ? "decider" : "fil");
  const tabs = tabBar(TALK_TABS.map(([key, name]) => ({ key, label: name, n: key === "decider" ? decisions.length : null, href: hashOf("/talk", { tab: key }) })), active);
  let body;
  if (active === "decider") {
    body = decisions.length
      ? `<div class="feed">${decisions.map(decisionCard).join("")}</div>`
      : `<div class="card empty">Aucune décision en attente. Les échanges sont dans l'onglet « Fil » et dans le tiroir Activité.</div>`;
  } else {
    const msgs = await api("/api/messages");
    // Fil lisible : les messages humains et les vrais échecs. Les changements d'état techniques
    // (brouillon → en cours, ticket créé) restent dans le journal du ticket et l'activité.
    const shown = (msgs || []).filter((e) => ["message.posted", "request.created", "run.failed"].includes(e.type)).slice(-40);
    const label = { "request.created": "Nouvelle demande", "run.failed": "Échec" };
    let day = "", feed = "";
    for (const e of shown.reverse()) {
      const d = new Date(e.ts).toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" });
      if (d !== day) { day = d; feed += `<div class="jr-day">${esc(d)}</div>`; }
      const human = e.type === "message.posted" && e.source !== "engine";
      const ctx = e.ticket_id ? ` · <a href="#/tickets/${esc(e.ticket_id)}">ticket</a>` : "";
      const text = e.type === "message.posted" ? esc(e.data.text) : say(e);
      const who = e.type === "message.posted" ? esc(e.data.author) : label[e.type] || e.type;
      feed += `<div class="msg ${human ? "human" : ""}"><div class="meta">${who} · ${esc(e.source)} · ${when(e.ts)}${ctx}</div>${text}</div>`;
    }
    body = `<p class="small muted">Les 40 derniers messages utiles. Le détail technique reste dans le journal de chaque ticket.</p><div class="feed">${feed || `<div class="empty">Aucun échange.</div>`}</div>
      <form class="composer" id="talk-form"><textarea name="text" placeholder="Message général (pour un ticket précis, écris depuis sa page)"></textarea><button class="primary">Envoyer</button></form>`;
  }
  $("#main").innerHTML = `<div class="page-head"><h1>Communication</h1><p class="page-sub">Les décisions à prendre et les échanges utiles.</p></div>${tabs}${body}`;
  if (active === "fil") {
    $("#talk-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = new FormData(e.target).get("text");
      if (text) { await api("/api/messages", { text, author: "the owner" }); }
    });
  }
}

// ------------------------------------------------------------------ boot

render();
connect();


// ------------------------------------------------------------------ ordre de la file à la main (24/12, the owner)
// Une liste lisible sur téléphone : ▲ ▼ ⤒ déplacent une demande ; l'ordre affiché est enregistré tel quel
// (meta manual_order) et l'orchestrateur le suit pour attribuer la carte graphique. « Rendre à l'usine » l'efface.
async function ordre() {
  const d = await api("/api/ordre");
  const projects = await api("/api/projects?resume=1").catch(() => []);
  const pname = (id) => (((projects || []).find((p) => p.id === id) || {}).name || id);
  const items = d.items || [];
  const save = async (ids) => { await api("/api/ordre", { ids, by: "the owner" }); await render(); };
  const row = (it, i) => `<div class="card ord-row${it.has_card ? " ord-head" : ""}" data-id="${esc(it.id)}">
      <div class="ord-top"><span class="ord-n">${i + 1}</span>
        <a href="#/tickets/${esc(it.id)}"><b>${esc(String(it.title || it.id).slice(0, 120))}</b></a></div>
      <div class="small off prod-meta">${it.project_id ? `<span class="tag proj-tag" style="--pc:${window.UsineShell.projColor(pname(it.project_id))}">${esc(pname(it.project_id))}</span>` : ""}<span>priorité ${esc(it.priority)}</span>${it.pinned ? "<span>📌 ordre manuel</span>" : ""}${it.running ? "<span>● en cours</span>" : ""}<span>${esc(it.steps_left)} étape(s)</span></div>
      ${it.has_card ? `<div class="small">A la carte graphique maintenant.</div>` : it.reason ? `<div class="small ord-why">Attend : ${esc(it.reason)}</div>` : ""}
      <div class="ord-btns"><button type="button" class="ghost" data-mv="top" title="En tête">⤒ En tête</button><button type="button" class="ghost" data-mv="up">▲</button><button type="button" class="ghost" data-mv="down">▼</button></div></div>`;
  $("#main").innerHTML = `${productionTabs("ordre")}
    <h1>Ordre de la file</h1>
    <p class="small off">Les demandes qui attendent la carte graphique, dans l'ordre où l'usine les prend. Déplace-les avec les boutons : l'ordre que tu vois est celui qui est enregistré. ${d.manual ? "Un ordre manuel est actif." : "Aucun ordre manuel : l'usine suit ses règles (priorité, demandes directes)."}</p>
    <div class="spread" style="margin:8px 0"><span class="small off">${items.length} sur ${d.total}</span>${d.manual ? `<button type="button" class="ghost" id="ord-reset">Rendre l'ordre à l'usine</button>` : ""}</div>
    ${items.map(row).join("") || `<div class="card empty">Rien n'attend la carte.</div>`}`;
  $("#ord-reset")?.addEventListener("click", () => save([]));
  $("#main").querySelectorAll("[data-mv]").forEach((b) => b.addEventListener("click", () => {
    const ids = items.map((x) => x.id), id = b.closest(".ord-row").dataset.id, i = ids.indexOf(id);
    ids.splice(i, 1);
    ids.splice(b.dataset.mv === "top" ? 0 : b.dataset.mv === "up" ? Math.max(0, i - 1) : Math.min(ids.length, i + 1), 0, id);
    save(ids);
  }));
  // 26/12 (the owner) : glisser une carte sur une autre pour changer l'ordre (meme sauvegarde que les boutons).
  let ordFrom = null;
  $("#main").querySelectorAll(".ord-row").forEach((el) => {
    el.draggable = true;
    el.addEventListener("dragstart", (e) => { ordFrom = el.dataset.id; e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", ordFrom); el.classList.add("dragging"); });
    el.addEventListener("dragend", () => { el.classList.remove("dragging"); $("#main").querySelectorAll(".ord-row").forEach((x) => x.classList.remove("drag-over")); });
    el.addEventListener("dragover", (e) => { e.preventDefault(); e.dataTransfer.dropEffect = "move"; el.classList.add("drag-over"); });
    el.addEventListener("dragleave", () => el.classList.remove("drag-over"));
    el.addEventListener("drop", (e) => {
      e.preventDefault(); el.classList.remove("drag-over");
      const to = el.dataset.id, ids = items.map((x) => x.id);
      const a = ids.indexOf(ordFrom), b = ids.indexOf(to);
      if (!ordFrom || a < 0 || b < 0 || a === b) return;
      ids.splice(a, 1);
      ids.splice(a < b ? ids.indexOf(to) + 1 : ids.indexOf(to), 0, ordFrom);
      save(ids);
    });
  });

}

// 26/12 (the owner) : visionneuse GLB integree dans « Derniers produits » — ouvrir le modele 3D dans le navigateur, sans le telecharger.
function openGlbViewer(url, title) {
  const dlg = document.getElementById("glb-dialog");
  const v = document.getElementById("glb-canvas");
  if (!dlg || !v) return;
  const t = document.getElementById("glb-title"); if (t) t.textContent = title || "Apercu 3D";
  const a = document.getElementById("glb-open"); if (a) a.href = url;
  if (window.GlbViewer) window.GlbViewer.load(url);
  if (typeof dlg.showModal === "function") { if (!dlg.open) dlg.showModal(); } else dlg.setAttribute("open", "");
}
document.addEventListener("click", (e) => {
  const el = e.target && e.target.closest ? e.target : null;
  const b = el ? el.closest("[data-glb-url]") : null;
  if (b) { e.preventDefault(); openGlbViewer(b.getAttribute("data-glb-url"), b.getAttribute("data-glb-title")); return; }
  if (e.target && e.target.id === "glb-close") { const d = document.getElementById("glb-dialog"); if (d) { if (d.close) d.close(); else d.removeAttribute("open"); } }
  if (e.target && e.target.id === "glb-dialog" && e.target.open) { if (e.target.close) e.target.close(); }
});
(function () {
  const dlg = document.getElementById("glb-dialog");
  if (dlg && dlg.addEventListener) dlg.addEventListener("close", () => { if (window.GlbViewer) window.GlbViewer.clear(); });
})();
