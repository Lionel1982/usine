// Coque de l'Usine : navigation par activité, thème, mémoire du contexte de travail.
// Ce fichier ne connaît ni l'API ni les vues : il décrit seulement la carte des espaces (NAV) et
// peint la barre latérale. Une vue se rattache à un espace en listant son nom de route dans `spaces`.
// Chargé avant app.js ; app.js appelle UsineShell.setActive(...) à chaque rendu.
(function () {
  "use strict";

  // Jeu d'icônes unique (trait 1,6 px, 24×24) : toutes les icônes de l'interface viennent d'ici.
  const ICONS = {
    home: "M3 11l9-8 9 8M5 10v10h5v-6h4v6h5V10",
    target: "M12 21a9 9 0 100-18 9 9 0 000 18zM12 17a5 5 0 100-10 5 5 0 000 10zM12 13a1 1 0 100-2 1 1 0 000 2z",
    agents: "M9 11a4 4 0 100-8 4 4 0 000 8zM2 21v-1a6 6 0 016-6h2a6 6 0 016 6v1M17 3.5a4 4 0 010 7.5M22 21v-1a6 6 0 00-3.5-5.4",
    code: "M8 7l-5 5 5 5M16 7l5 5-5 5M14 4l-4 16",
    spark: "M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9zM19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8z",
    crown: "M3 18l2-11 5 5 2-7 2 7 5-5 2 11zM4 21h16",
    galaxy: "M12 12m-2 0a2 2 0 104 0 2 2 0 10-4 0M5 5l3 3M19 5l-3 3M5 19l3-3M19 19l-3-3M12 3v4M12 17v4M3 12h4M17 12h4",
    cpu: "M7 7h10v10H7zM9 3v4M15 3v4M9 17v4M15 17v4M3 9h4M3 15h4M17 9h4M17 15h4",
    models: "M12 3l9 4.5-9 4.5L3 7.5zM3 12l9 4.5 9-4.5M3 16.5L12 21l9-4.5",
    plug: "M9 2v6M15 2v6M6 8h12v4a6 6 0 01-12 0zM12 18v4",
    events: "M4 6h16M4 12h16M4 18h10",
    sliders: "M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0M14 4v4M8 10v4M16 16v4",
    image: "M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M9 9.5a1 1 0 100-.01",
    edit: "M4 20l4-1 11-11-3-3L5 16zM14 6l3 3",
    video: "M3 6h13v12H3zM16 10l5-3v10l-5-3",
    anim: "M4 4h16v16H4zM4 9h16M4 15h16M9 4v16M15 4v16",
    audio: "M4 10v4M8 7v10M12 4v16M16 8v8M20 11v2",
    music: "M9 18V5l11-2v13M9 18a3 3 0 11-6 0 3 3 0 016 0zM20 16a3 3 0 11-6 0 3 3 0 016 0z",
    cube: "M12 2l9 5v10l-9 5-9-5V7zM12 12l9-5M12 12L3 7M12 12v10",
    gallery: "M3 3h8v8H3zM13 3h8v8h-8zM3 13h8v8H3zM13 13h8v8h-8z",
    folder: "M3 6a2 2 0 012-2h4l2 2h8a2 2 0 012 2v9a2 2 0 01-2 2H5a2 2 0 01-2-2z",
    git: "M6 3v12M18 9a3 3 0 100-6 3 3 0 000 6zM6 21a3 3 0 100-6 3 3 0 000 6zM18 9a9 9 0 01-9 9",
    flask: "M9 3h6M10 3v6L4 19a2 2 0 002 3h12a2 2 0 002-3l-6-10V3",
    check: "M5 12l5 5 9-10",
    alert: "M12 3l10 18H2zM12 10v5M12 18h0",
    moon: "M20 14a8 8 0 01-10-10 8 8 0 1010 10z",
    sun: "M12 17a5 5 0 100-10 5 5 0 000 10zM12 1v3M12 20v3M4.2 4.2l2.1 2.1M17.7 17.7l2.1 2.1M1 12h3M20 12h3M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1",
    menu: "M4 6h16M4 12h16M4 18h16",
    more: "M5 12h0M12 12h0M19 12h0",
    send: "M22 2L11 13M22 2l-7 20-4-9-9-4z",
    redo: "M3 12a9 9 0 109-9 9 9 0 00-6.4 2.6L3 8M3 3v5h5",
    bolt: "M13 2L4 14h7l-1 8 9-12h-7z",
    x: "M6 6l12 12M18 6L6 18",
    clip: "M21 11l-9 9a5 5 0 01-7-7l9-9a3.5 3.5 0 015 5l-9 9a2 2 0 01-3-3l8-8",
  };
  const icon = (name, size = 18) => `<svg class="ux-ico" width="${size}" height="${size}" viewBox="0 0 24 24" aria-hidden="true"><path d="${ICONS[name] || ICONS.spark}"/></svg>`;

  // Carte des espaces. `spaces` = noms de routes d'app.js ; `match` précise quand plusieurs entrées
  // partagent une même route (Galaxie / MCP). Ajouter un espace = ajouter une ligne ici.
  const NAV = {
    primary: [
      { id: "accueil", label: "Accueil", icon: "home", href: "#/", spaces: ["accueil", "overview", "parcours"] },
      { id: "missions", label: "Missions", icon: "target", href: "#/missions", spaces: ["missions", "tickets", "ticketView", "lineageView", "ordre"] },
      { id: "projets", label: "Projets", icon: "folder", href: "#/projects", spaces: ["projects"] },
      { id: "agents", label: "Agents", icon: "agents", href: "#/agents", spaces: ["agentsLive", "agents"] },
      { id: "dev", label: "Studio Dev", icon: "code", href: "#/dev", spaces: ["studioDev", "code", "git", "codeTicketView", "valider"] },
      { id: "creation", label: "Studio Création", icon: "spark", href: "#/studio", spaces: ["studioCreation"] },
      { id: "regnes", label: "Règnes", icon: "crown", href: "#/regnes", spaces: ["regnes"] },
    ],
    secondary: [
      { id: "galaxy", label: "Galaxy", icon: "galaxy", href: "#/components", spaces: ["components"], match: (p) => p.tab !== "connecteurs" },
      { id: "ressources", label: "Ressources", icon: "cpu", href: "#/ressources", spaces: ["ressources", "comfyui", "chiffres"] },
      { id: "models", label: "Modèles", icon: "models", href: "#/models", spaces: ["models", "benchView"] },
      { id: "mcp", label: "MCP", icon: "plug", href: "#/components?tab=connecteurs", spaces: ["components"], match: (p) => p.tab === "connecteurs" },
      { id: "events", label: "Événements", icon: "events", href: "#/journal", spaces: ["journal", "talk"] },
      { id: "settings", label: "Paramètres", icon: "sliders", href: "#/parametres", spaces: ["parametres", "usage"] },
    ],
  };
  const ALL = [...NAV.primary, ...NAV.secondary];
  const sectionOf = (space, params = {}) => ALL.find((n) => n.spaces.includes(space) && (!n.match || n.match(params))) || null;

  const store = (() => { try { return window.sessionStorage; } catch { return { getItem: () => null, setItem() {} }; } })();
  const prefs = (() => { try { return window.localStorage; } catch { return { getItem: () => null, setItem() {} }; } })();
  const badges = {};
  let current = null;

  // ---- thème : clair, sombre ou celui du système
  const THEMES = ["auto", "dark", "light"];
  const theme = () => (THEMES.includes(prefs.getItem("usine.theme")) ? prefs.getItem("usine.theme") : "dark");
  function setTheme(t) {
    const v = THEMES.includes(t) ? t : "dark";
    prefs.setItem("usine.theme", v);
    document.documentElement.dataset.theme = v;
  }
  document.documentElement.dataset.theme = theme();

  // ---- barre latérale
  const link = (n, mobile) => {
    const nb = badges[n.id];
    const badge = nb && nb.n ? `<span class="nb ${nb.tone || ""}" title="${nb.title || ""}">${nb.n}</span>` : "";
    if (mobile) return `<a href="${n.href}" data-nav="${n.id}" class="${current === n.id ? "active" : ""}">${icon(n.icon, 20)}<span class="lb">${n.label}</span></a>`;
    return `<a class="side-link${current === n.id ? " active" : ""}" href="${n.href}" data-nav="${n.id}" title="${n.label}">${icon(n.icon)}<span class="lbl">${n.label}</span>${badge}</a>`;
  };
  function paint() {
    const side = document.getElementById("sidebar");
    if (side) {
      side.innerHTML = `<a class="side-brand" href="#/" title="Usine"><span class="logo">${icon("spark", 17)}</span><span><b>Usine</b><small>studio de production IA</small></span></a>
        <nav aria-label="Activités">${NAV.primary.map((n) => link(n)).join("")}</nav>
        <div class="side-group">Outils</div>
        <nav aria-label="Espaces secondaires">${NAV.secondary.map((n) => link(n)).join("")}</nav>
        <div class="side-foot"></div>`;
    }
    const bar = document.getElementById("mobile-bar");
    if (bar) {
      bar.innerHTML = `${NAV.primary.slice(0, 5).map((n) => link(n, true)).join("")}<button type="button" id="mobile-more-btn" aria-label="Plus">${icon("more", 20)}<span class="lb">Plus</span></button>`;
      const more = document.getElementById("mobile-more");
      if (more) more.innerHTML = [...NAV.primary.slice(5), ...NAV.secondary].map((n) => link(n)).join("");
    }
  }

  // Un clic sur une barre d'onglets (anciennes vues) ne change jamais de rubrique : le menu reste là d'où l'on vient,
  // même si l'onglet ouvre une page qui appartient « techniquement » à une autre entrée.
  let keep = null, pin = null; // pin : la rubrique reste figée tant que l'on est sur la page ouverte depuis l'onglet (les rafraîchissements en direct rappellent setActive)
  document.addEventListener("click", (e) => { if (current && e.target.closest && e.target.closest("nav.tabs a, nav.tabs button, nav.ux-seg a")) keep = { id: current, t: Date.now() }; }, true);

  function setActive(space, params = {}) {
    let n = sectionOf(space, params);
    if (keep && Date.now() - keep.t < 4000) { pin = { hash: location.hash, id: keep.id }; keep = null; }
    if (pin && pin.hash === location.hash) n = ALL.find((x) => x.id === pin.id) || n; else pin = null;
    current = n ? n.id : null;
    document.querySelectorAll("[data-nav]").forEach((a) => {
      const on = a.dataset.nav === current;
      a.classList.toggle("active", on);
      if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    });
    // On mémorise où l'on était dans chaque espace : y revenir rend le contexte de travail, pas la page d'accueil de l'espace.
    if (current) store.setItem(`usine.last.${current}`, location.hash || "#/");
    return n;
  }

  function setBadge(id, n, tone = "", title = "") {
    const prev = badges[id];
    if (prev && prev.n === n && prev.tone === tone) return;
    badges[id] = { n, tone, title };
    document.querySelectorAll(`[data-nav="${id}"]`).forEach((a) => {
      a.querySelector(".nb")?.remove();
      if (n && a.classList.contains("side-link")) a.insertAdjacentHTML("beforeend", `<span class="nb ${tone}" title="${title}">${n}</span>`);
    });
  }

  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-nav]");
    if (a) {
      const id = a.dataset.nav;
      document.getElementById("mobile-more")?.setAttribute("hidden", "");
      // Un clic sur une rubrique ouvre toujours sa page d'entrée (la liste), jamais le dernier écran visité : comportement prévisible.
      return;
    }
    if (e.target.closest("#mobile-more-btn")) document.getElementById("mobile-more")?.toggleAttribute("hidden");
    else if (!e.target.closest("#mobile-more")) document.getElementById("mobile-more")?.setAttribute("hidden", "");
    if (e.target.closest("#side-toggle")) {
      const sh = document.querySelector(".app-shell");
      const on = sh.classList.toggle("side-collapsed");
      prefs.setItem("usine.side", on ? "collapsed" : "open");
    }
  });
  if (prefs.getItem("usine.side") === "collapsed") document.addEventListener("DOMContentLoaded", () => document.querySelector(".app-shell")?.classList.add("side-collapsed"));

  // Couleur d'un projet : jeu restreint de 8 teintes, choisie par le nom (même projet = même couleur partout).
  const PROJ_HUES = [28, 160, 205, 265, 340, 95, 48, 305];
  function projColor(name) { let h = 0; for (const ch of String(name || "")) h = (h * 31 + ch.charCodeAt(0)) >>> 0; return `hsl(${PROJ_HUES[h % PROJ_HUES.length]} 68% 62%)`; }
  window.UsineShell = { projColor, NAV, ALL, ICONS, icon, sectionOf, setActive, setBadge, paint, theme, setTheme, THEMES };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", paint); else paint();
})();
