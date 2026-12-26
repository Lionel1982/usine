// Statistiques d'usage de l'interface : écrans visités, clics, temps de chargement de chaque écran.
// Tout reste dans le navigateur de ce PC (localStorage) : aucun envoi, aucun service extérieur, aucune saisie enregistrée
// (seulement le nom visible du bouton ou du lien cliqué). Désactivable et effaçable depuis l'écran « Usage » (#/usage).
(function () {
  "use strict";
  const KEY = "usine.usage", OFF = "usine.usage.off", MAX = 4000;
  const on = () => localStorage.getItem(OFF) !== "1";
  let buf = null, timer = null;
  const load = () => { if (buf) return buf; try { buf = JSON.parse(localStorage.getItem(KEY) || "[]"); } catch (e) { buf = []; } if (!Array.isArray(buf)) buf = []; return buf; };
  const flush = () => { timer = null; try { const b = load(); if (b.length > MAX) b.splice(0, b.length - MAX); localStorage.setItem(KEY, JSON.stringify(b)); } catch (e) { /* quota : on ignore */ } };
  const push = (ev) => { if (!on()) return; load().push(ev); if (!timer) timer = setTimeout(flush, 1000); };
  window.addEventListener("pagehide", () => { if (timer) { clearTimeout(timer); flush(); } });

  // « #/tickets/tkt_01abc?vue=plan » -> « /tickets/:id?vue=plan » : on regroupe les écrans du même type.
  const screenOf = (hash) => {
    const [path, qs] = String(hash || "").replace(/^#/, "").split("?");
    const segs = (path || "/").split("/").filter(Boolean).map((s) => (/^(tkt|tsk|req|dec|msn)_|^[0-9a-f]{8,}$|^T-\d+$/i.test(s) ? ":id" : s));
    const tab = qs ? new URLSearchParams(qs).get("tab") || new URLSearchParams(qs).get("vue") : "";
    return "/" + segs.slice(0, 3).join("/") + (tab ? `?${tab}` : "");
  };
  const labelOf = (el) => {
    const t = el.closest("[data-qa],[data-pause],[data-gal],[data-theme],button,a,[role=tab],summary,.ux-chip,.ux-tool,.side-link") || el;
    const txt = (t.getAttribute("aria-label") || t.getAttribute("title") || t.textContent || "").replace(/\s+/g, " ").trim().slice(0, 40);
    const kind = t.dataset && t.dataset.qa ? "action:" + t.dataset.qa : t.id ? "#" + t.id : t.tagName.toLowerCase();
    return { kind, label: txt };
  };

  let t0 = 0, cur = "", obs = null;
  function viewStart() {
    const screen = screenOf(location.hash);
    if (screen === cur && t0) return;
    cur = screen; t0 = performance.now();
    const at = Date.now(), main = document.getElementById("main");
    if (obs) obs.disconnect();
    const done = () => { if (obs) obs.disconnect(); obs = null; push({ t: at, k: "view", s: screen, ms: Math.min(20000, Math.round(performance.now() - t0)) }); };
    if (!main) return push({ t: at, k: "view", s: screen, ms: 0 });
    const ready = () => main.innerText.trim().length > 40;
    if (ready() && main.dataset.usageSeen === screen) return done();
    obs = new MutationObserver(() => { if (ready()) { main.dataset.usageSeen = screen; done(); } });
    obs.observe(main, { childList: true, subtree: true, characterData: true });
    setTimeout(() => { if (obs) done(); }, 20000);
  }
  window.addEventListener("hashchange", () => { t0 = 0; viewStart(); });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", viewStart); else viewStart();
  document.addEventListener("click", (e) => {
    if (!e.target || !e.target.closest || e.target.closest("#usage-root")) return;
    const d = labelOf(e.target);
    if (d.label || d.kind) push({ t: Date.now(), k: "click", s: screenOf(location.hash), a: d.kind, l: d.label });
  }, true);

  // ------------------------------------------------------------ écran « Usage »
  const PER = [["jour", "Aujourd'hui", 864e5], ["semaine", "7 jours", 7 * 864e5], ["tout", "Tout", 1e15]];
  let per = "semaine";
  const med = (a) => { if (!a.length) return 0; const s = [...a].sort((x, y) => x - y); return s[Math.floor(s.length / 2)]; };
  const sec = (ms) => (ms >= 1000 ? (ms / 1000).toFixed(1) + " s" : Math.round(ms) + " ms");
  const dur = (ms) => { const m = Math.round(ms / 60000); return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}` : `${m} min`; };
  const nameOf = (s) => ({ "/": "Accueil", "/missions": "Missions", "/agents": "Agents", "/dev": "Studio Dev", "/studio": "Studio Création", "/regnes": "Règnes", "/ressources": "Ressources", "/parametres": "Paramètres", "/usage": "Usage", "/cockpit": "Cockpit détaillé" }[s] || s);

  function compute() {
    const lim = Date.now() - PER.find((p) => p[0] === per)[2];
    const ev = load().filter((e) => e.t >= lim).sort((a, b) => a.t - b.t);
    const views = ev.filter((e) => e.k === "view"), clicks = ev.filter((e) => e.k === "click");
    const by = {};
    views.forEach((v, i) => {
      const r = (by[v.s] = by[v.s] || { s: v.s, n: 0, ms: [], stay: 0 });
      r.n++; r.ms.push(v.ms);
      const next = views[i + 1];
      r.stay += Math.min(300000, next ? next.t - v.t : Date.now() - v.t);
    });
    const screens = Object.values(by).sort((a, b) => b.n - a.n);
    const ck = {};
    clicks.forEach((c) => { const k = `${c.a}|${c.l}`; const r = (ck[k] = ck[k] || { a: c.a, l: c.l, n: 0, s: {} }); r.n++; r.s[c.s] = (r.s[c.s] || 0) + 1; });
    const hours = new Array(24).fill(0); ev.forEach((e) => hours[new Date(e.t).getHours()]++);
    return { views, clicks, screens, clicksTop: Object.values(ck).sort((a, b) => b.n - a.n).slice(0, 15), hours, slow: [...views].filter((v) => v.ms > 1500).sort((a, b) => b.ms - a.ms).slice(0, 8), total: load().length };
  }

  async function usage() {
    const root = UX.mount("usage", () => `<div id="usage-root">${UX.region("head")}<div class="ux-stack">${UX.region("kpis")}<div class="ux-cols"><div class="ux-stack">${UX.region("screens")}${UX.region("clicks")}</div><div class="ux-stack">${UX.region("slow")}${UX.region("hours")}${UX.region("ctl")}</div></div></div></div>`);
    const d = compute(), off = !on();
    UX.fill(root, "head", UX.head("Usage", "Comment tu utilises l'usine : écrans visités, clics, temps de chargement. Tout reste dans ce navigateur, sur ton PC. Rien n'est envoyé nulle part et rien de ce que tu tapes n'est enregistré.",
      `<nav class="ux-seg" id="usage-per">${PER.map(([k, l]) => `<a href="#/usage" data-per="${k}" class="${per === k ? "on" : ""}" aria-selected="${per === k}">${l}</a>`).join("")}</nav>`));
    const allMs = d.views.map((v) => v.ms).filter((x) => x > 0);
    UX.fill(root, "kpis", `<div class="ux-kpis">${[UX.stat("Écrans ouverts", d.views.length), UX.stat("Clics", d.clicks.length), UX.stat("Chargement médian d'un écran", allMs.length ? sec(med(allMs)) : "—", { tone: med(allMs) > 1500 ? "bad" : "good" }), UX.stat("Écrans lents (> 1,5 s)", d.slow.length ? d.views.filter((v) => v.ms > 1500).length : 0, { sub: allMs.length ? `sur ${allMs.length}` : "" })].join("")}</div>`);
    UX.fill(root, "screens", UX.panel("Écrans les plus visités", d.screens.length ? `<div class="ux-list">${d.screens.slice(0, 14).map((r) => UX.row({ title: nameOf(r.s), sub: `${r.n} visite${r.n > 1 ? "s" : ""} · chargement médian ${sec(med(r.ms))}`, meta: dur(r.stay), href: "#" + (r.s.includes("/:id") ? "/" : r.s.replace(/\?.*/, "")) })).join("")}</div>` : UX.empty(off ? "Enregistrement désactivé." : "Rien d'enregistré sur cette période : navigue un peu, puis reviens ici."), { sub: "temps passé à droite" }));
    UX.fill(root, "clicks", UX.panel("Où tu cliques le plus", d.clicksTop.length ? `<div class="ux-list">${d.clicksTop.map((c) => UX.row({ title: c.l || c.a, sub: `${c.a.startsWith("action:") ? "action rapide" : c.a} · surtout sur ${nameOf(Object.entries(c.s).sort((x, y) => y[1] - x[1])[0][0])}`, meta: `${c.n} ×` })).join("")}</div>` : UX.empty("Aucun clic enregistré."), {}));
    UX.fill(root, "slow", UX.panel("Navigations les plus lentes", d.slow.length ? `<div class="ux-list">${d.slow.map((v) => UX.row({ tone: v.ms > 4000 ? "err" : "warn", title: nameOf(v.s), sub: new Date(v.t).toLocaleString("fr-FR", { weekday: "short", hour: "2-digit", minute: "2-digit" }), meta: sec(v.ms) })).join("")}</div>` : UX.empty("Aucune navigation lente sur la période."), {}));
    const mx = Math.max(1, ...d.hours);
    UX.fill(root, "hours", UX.panel("Quand tu l'utilises", `<div class="usage-hours">${d.hours.map((n, h) => `<span title="${h} h : ${n} actions"><i style="height:${Math.round((100 * n) / mx)}%"></i><b>${h % 6 === 0 ? h : ""}</b></span>`).join("")}</div>`, { sub: "actions par heure" }));
    UX.fill(root, "ctl", UX.panel("Données", `<div class="ux-set"><div class="l"><b>Enregistrement</b><span>${off ? "Désactivé." : "Actif, en local uniquement."} ${d.total} évènements gardés (4 000 au plus, les plus anciens s'effacent).</span></div><button type="button" class="ghost" id="usage-toggle">${off ? "Réactiver" : "Désactiver"}</button></div>
      <div class="ux-set"><div class="l"><b>Exporter</b><span>Télécharge les données brutes en JSON.</span></div><button type="button" class="ghost" id="usage-export">Exporter</button></div>
      <div class="ux-set"><div class="l"><b>Effacer</b><span>Supprime tout l'historique d'usage de ce navigateur.</span></div><button type="button" class="ghost danger" id="usage-clear">Effacer</button></div>`, {}));
    if (!root._wired) {
      root._wired = true;
      root.addEventListener("click", (e) => {
        const p = e.target.closest("[data-per]"); if (p) { e.preventDefault(); per = p.dataset.per; usage(); return; }
        if (e.target.closest("#usage-toggle")) { if (on()) localStorage.setItem(OFF, "1"); else localStorage.removeItem(OFF); usage(); }
        else if (e.target.closest("#usage-clear")) { if (confirm("Effacer tout l'historique d'usage ?")) { buf = []; localStorage.removeItem(KEY); usage(); } }
        else if (e.target.closest("#usage-export")) { const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([JSON.stringify(load(), null, 1)], { type: "application/json" })); a.download = "usine-usage.json"; a.click(); }
      });
    }
  }
  window.UsageStats = { screenOf, compute, load };
  window.UsineStudio = Object.assign(window.UsineStudio || {}, { spaces: Object.assign((window.UsineStudio || {}).spaces || {}, { usage }) });
})();
