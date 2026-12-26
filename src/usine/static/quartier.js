// Quartier général — assemblage de faits déjà connus de l'Usine : progression du parcours,
// équipe, réseau, journal, conseil et missions. Aucune donnée n'est simulée ici ; le serveur
// fournit le parcours et l'équipe, ce module ne fait que les rendre lisibles.
(function () {
  "use strict";
  const icon = (name, size = 16) => (window.UsineShell ? window.UsineShell.icon(name, size) : "");
  const pct = (value, target) => (target ? Math.max(0, Math.min(100, Math.round(100 * value / target))) : 0);
  const short = (text, n = 30) => { const value = String(text || ""); return value.length > n ? value.slice(0, n - 1) + "…" : value; };
  const initials = (name) => String(name || "?").split(/\s+/).filter(Boolean).slice(0, 2).map((word) => Array.from(word)[0] || "").join("").toUpperCase() || "?";
  const ago = (iso) => {
    if (!iso) return "";
    const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
    if (seconds < 60) return "à l’instant";
    if (seconds < 3600) return `il y a ${Math.round(seconds / 60)} min`;
    if (seconds < 86400) return `il y a ${Math.round(seconds / 3600)} h`;
    return `il y a ${Math.round(seconds / 86400)} j`;
  };

  function emptyPanel(title, text, href, link) {
    return `<section class="qg-panel"><div class="qg-panel-head"><h2>${esc(title)}</h2>${href ? `<a class="ux-link" href="${esc(href)}">${esc(link)} →</a>` : ""}</div><div class="qg-empty">${esc(text)}</div></section>`;
  }

  function summaryCards(p, t) {
    const stage = p.stage || {};
    const s = t.summary || {};
    const user = (p.progress || {}).user || {};
    const domains = p.domains || [];
    const ready = domains.filter((domain) => domain.state === "disponible").length;
    const totalDomains = domains.length || 6;
    const chapters = p.chapters || [];
    const nextChapter = chapters.find((chapter) => chapter.status !== "termine");
    const action = p.next_action || {};
    let nextLabel = nextChapter ? `chapitre ${nextChapter.number} · ${nextChapter.title}` : "inventer la suite";
    if (action.kind !== "done" && action.label) nextLabel = action.label;
    const under = (s.underused_names || []).slice(0, 2);
    const noteAgents = under.length ? `${under.join(" et ")} à remobiliser` : (s.agent_count ? "Équipe mobilisée ou disponible" : "Aucun agent recruté");
    const agentPct = s.agent_count ? pct(s.active || 0, s.agent_count) : 0;
    return `<div class="qg-summary-grid">
      <a class="qg-summary" href="#/parcours">
        <span class="qg-summary-k">VOUS</span>
        <div class="qg-summary-value">Chapitres ${esc(user.chapters_done ?? 0)} <small>/ ${esc(user.chapters_total || chapters.length || 6)}</small></div>
        <div class="qg-summary-label">${esc(user.percent ?? 0)} % de votre parcours${nextChapter ? ` · ${esc(nextChapter.title)}` : " · tous terminés"}</div>
        <div class="qg-progress"><i style="width:${esc(user.percent ?? 0)}%"></i></div>
        <div class="qg-summary-note">Prochain pas : ${esc(nextLabel)}</div>
      </a>
      <a class="qg-summary" href="#/agents?tab=equipe">
        <span class="qg-summary-k">AGENTS</span>
        <div class="qg-summary-value">${esc(s.agent_count || 0)} <small>agents</small></div>
        <div class="qg-summary-label">${esc(s.active || 0)} au travail · ${esc(s.waiting || 0)} en attente · ${esc(s.available || 0)} disponible(s) · ${esc(s.underused || 0)} sous-utilisé(s)</div>
        <div class="qg-progress"><i style="width:${agentPct}%"></i></div>
        <div class="qg-summary-note">${esc(noteAgents)}</div>
      </a>
      <a class="qg-summary" href="#/parcours">
        <span class="qg-summary-k">USINE</span>
        <div class="qg-summary-value">Étape ${esc(stage.number || 1)} <small>sur ${esc(stage.total || 7)}</small></div>
        <div class="qg-summary-label">${esc(stage.label || "Atelier en éveil")} · ${esc(ready)}/${esc(totalDomains)} capacité(s) prête(s)</div>
        <div class="qg-progress"><i style="width:${esc(stage.progress_percent ?? 0)}%"></i></div>
        <div class="qg-summary-note">${stage.next ? `Prochain palier : ${esc(stage.next.label)} · ${esc(stage.next.value)}/${esc(stage.next.target)}` : "Stade maximal atteint"}</div>
      </a>
    </div>`;
  }

  function agentCard(agent) {
    const level = agent.level || {};
    const next = level.next;
    const avatar = typeof crewAvatar === "function" ? crewAvatar(agent, 94) : "";
    const statusTone = agent.team_status || "disponible";
    const working = agent.team_status === "actif" && agent.current_mission;
    const state = working ? "Au travail : " + (agent.current_mission.task_title || "") : agent.next_mission ? "En attente : " + (agent.next_mission.title || "") : (agent.state_label || "Disponible");
    const name = agent.agent_name || agent.name;
    const role = agent.agent_role || (agent.specialties || [])[0] || agent.role || "";
    return `<a class="qg-agent qg-status-${esc(statusTone)}${working ? " is-working" : ""}" href="#/agents/${encodeURIComponent(agent.agent_id)}" title="${esc((name && role ? `${name} — ${role}` : name) + " — " + state)}">
      <div class="qg-agent-portrait">${avatar}</div>
      <div class="qg-agent-name">${esc(name)}</div>
      <div class="qg-agent-role">${esc(role)}</div>
      <div class="qg-agent-level"><span>Niv. ${esc(level.number || 1)}</span><div class="qg-agent-bar"><i style="width:${next ? next.percent : 100}%"></i></div></div>
      <div class="qg-agent-state"><i></i>${esc(state)}</div>
    </a>`;
  }

  function teamPanel(t) {
    const agents = (t.agents || []).slice(0, 5);
    const body = agents.length
      ? `<div class="qg-crew">${agents.map(agentCard).join("")}</div>`
      : `<div class="qg-empty">Aucun agent dans le quartier général pour l’instant. <a class="ux-link" href="#/agents?tab=equipe">Créer ou recruter votre premier agent →</a></div>`;
    const note = agents.length ? '<div class="qg-avatar-note">Style sobre, laiton discret · accessoire lié au rôle · chevrons = niveau mesuré (max. 3) · pastilles = compétences maîtrisées (max. 3).</div>' : "";
    return `<section class="qg-panel"><div class="qg-panel-head"><h2>Mon équipe</h2><a class="ux-link" href="#/agents?tab=equipe">Voir les fiches →</a></div>${body}${note}</section>`;
  }

  function networkSvg(t) {
    const agents = (t.agents || []).slice(0, 7);
    if (!agents.length) return `<div class="qg-empty">Le réseau apparaîtra avec vos premiers agents.</div>`;
    const width = 420, height = 220, cx = width / 2, cy = height / 2 - 8;
    const pos = agents.length === 1
      ? [[cx, cy]]
      : agents.map((_, i) => {
          const angle = -Math.PI / 2 + (i * 2 * Math.PI) / agents.length;
          const rx = agents.length === 2 ? 115 : Math.min(155, 80 + agents.length * 13);
          const ry = agents.length === 2 ? 0 : Math.min(70, 35 + agents.length * 7);
          return [Math.round(cx + Math.cos(angle) * rx), Math.round(cy + Math.sin(angle) * ry)];
        });
    const index = new Map(agents.map((agent, i) => [agent.agent_id, i]));
    const edges = (t.relations || []).map((relation) => {
      const a = index.get(relation.a), b = index.get(relation.b);
      if (a == null || b == null) return "";
      const [x1, y1] = pos[a], [x2, y2] = pos[b];
      const primary = (relation.types || []).includes("affinite") ? "affinite" : (relation.types || []).includes("complementarite") ? "complementarite" : "collaboration";
      const recent = (relation.types || []).includes("recente") ? " recent" : "";
      return `<line class="qg-edge e-${primary}${recent}" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" style="stroke-width:${1.2 + Math.min(relation.shared_count || 0, 3) * 1.05}"><title>${esc(relation.a_name + " × " + relation.b_name + " — " + relation.types_labels.join(", "))}</title></line>`;
    }).join("");
    const nodes = agents.map((agent, i) => {
      const [x, y] = pos[i];
      const name = agent.agent_name || agent.name;
      return `<g class="qg-node" transform="translate(${x} ${y})"><circle r="17"/><text class="qg-node-ini" y="4" text-anchor="middle">${esc(initials(name))}</text><text class="qg-node-name" y="31" text-anchor="middle">${esc(short(name, 19))}</text></g>`;
    }).join("");
    return `<svg class="qg-network-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="Réseau des collaborations entre agents">${edges}${nodes}</svg>`;
  }

  function networkPanel(t) {
    const hasRelations = (t.relations || []).length > 0;
    return `<section class="qg-panel"><div class="qg-panel-head"><h2>Réseau des collaborations</h2><a class="ux-link" href="#/agents?tab=relations">Voir tout →</a></div>
      ${networkSvg(t)}
      <div class="qg-legend"><span><i class="qg-key e-affinite"></i>affinité</span><span><i class="qg-key e-recent"></i>récente</span><span><i class="qg-key e-collaboration"></i>collaboration</span><span><i class="qg-key e-complementarite"></i>complémentarité</span>${hasRelations ? "" : '<span class="muted">Aucune mission commune pour l’instant.</span>'}</div>
    </section>`;
  }

  function eventsPanel(t) {
    const events = (t.events || []).slice(0, 4);
    const body = events.length
      ? `<div class="qg-events">${events.map((event) => `<a class="qg-event" href="${event.ticket_id ? `#/tickets/${encodeURIComponent(event.ticket_id)}` : "#/journal"}"><i class="tone-${esc(event.tone || "info")}"></i><span><b>${esc(short(event.title, 64))}</b><small>${esc(ago(event.at))}</small></span></a>`).join("")}</div>`
      : `<div class="qg-empty">Aucun événement récent. Les prochaines missions l’alimenteront.</div>`;
    return `<section class="qg-panel"><div class="qg-panel-head"><h2>Événements récents</h2><a class="ux-link" href="#/journal">Journal →</a></div>${body}</section>`;
  }

  function advisorPanel(t) {
    const gm = t.game_master || {};
    const recs = (gm.recommendations || []).slice(0, 2);
    const body = recs.length
      ? `<p class="qg-advisor-summary">${esc(gm.summary || "")}</p><ul class="qg-advice">${recs.map((rec) => `<li><a href="#/agents/${encodeURIComponent(rec.agent_id)}"><b>${esc(rec.agent_role ? `${rec.agent_name} — ${rec.agent_role}` : rec.agent_name)}</b></a> — ${esc(rec.title)}</li>`).join("")}</ul>`
      : `<div class="qg-empty">Aucune recommandation prioritaire pour l’instant.</div>`;
    return `<section class="qg-panel qg-advisor"><div class="qg-panel-head"><h2>Conseiller de développement</h2></div>${body}<a class="ux-link qg-panel-link" href="#/agents?tab=equipe">Voir le plan →</a></section>`;
  }

  function missionPanel(p) {
    const chapters = p.chapters || [];
    const current = chapters.find((chapter) => chapter.status === "en_cours") || chapters.find((chapter) => chapter.status !== "termine") || chapters[chapters.length - 1];
    if (!current) return emptyPanel("Mission principale", "Le parcours n’est pas encore disponible.", "#/parcours", "Ouvrir le parcours");
    let currentMarked = false;
    const steps = (current.steps || []).map((step) => {
      let state = step.state;
      if (!currentMarked && state !== "fait" && current.status === "en_cours") { state = "en_cours"; currentMarked = true; }
      const mark = state === "fait" ? "✓" : state === "bloque" ? "!" : state === "en_cours" ? "◉" : "○";
      return `<li class="qg-step ${esc(state)}"><i>${mark}</i><span>${esc(step.title)}</span>${state === "en_cours" ? "<small>en cours</small>" : ""}</li>`;
    }).join("");
    const done = (current.steps || []).filter((step) => step.state === "fait").length;
    const total = (current.steps || []).length;
    const user = (p.progress || {}).user || {};
    const howto = window.UX && window.UX.howtoHtml ? window.UX.howtoHtml(current.howto, { open: true }) : "";
    return `<section class="qg-panel qg-mission"><div class="qg-panel-head"><h2>Mission principale</h2><span class="qg-mission-kicker">Votre parcours · ${esc(user.chapters_done ?? done)}/${esc(user.chapters_total ?? chapters.length)} chapitres</span></div>
      <div class="qg-mission-grid"><div><div class="qg-mission-title">Étape ${esc(current.number || 1)} : ${esc(current.title)}</div><p>${esc(current.objective || "")}</p><div class="qg-mission-progress"><div class="qg-progress"><i style="width:${pct(done, total)}%"></i></div><span>${esc(done)} / ${esc(total)}</span></div><a class="ux-link" href="#/parcours">Voir les détails →</a></div><ol class="qg-steps">${steps}</ol></div>${howto}</section>`;
  }

  function questsPanel(p) {
    const rows = [];
    for (const quest of (p.quests || []).filter((q) => q.status !== "abandonnee").slice(0, 3)) {
      rows.push(`<a class="qg-quest" href="#/parcours"><i class="tone-${quest.status === "terminee" ? "ok" : "info"}"></i><span><b>${esc(quest.title)}</b><small>${esc(quest.domain_title)} · ${esc(quest.progress.done)}/${esc(quest.progress.target)} résultat(s)</small></span><em>${esc(quest.status_label)}</em></a>`);
    }
    for (const suggestion of (p.suggestions || []).slice(0, Math.max(0, 3 - rows.length))) {
      rows.push(`<a class="qg-quest" href="#/parcours"><i class="tone-warn"></i><span><b>${esc(suggestion.title)}</b><small>${esc(suggestion.why || "Suggestion de l’Usine")}</small></span><em>proposée</em></a>`);
    }
    const body = rows.length ? `<div class="qg-quests">${rows.join("")}</div>` : `<div class="qg-empty">Aucune mission secondaire pour l’instant. <a class="ux-link" href="#/parcours">Inventez votre première mission →</a></div>`;
    return `<section class="qg-panel"><div class="qg-panel-head"><h2>Missions secondaires</h2><a class="ux-link" href="#/parcours">Voir les missions →</a></div>${body}</section>`;
  }

  function html(payload) {
    const t = payload.team || { summary: {}, agents: [], relations: [], events: [], game_master: {} };
    const p = payload.parcours || {};
    return `<div class="qg-dashboard">
      ${summaryCards(p, t)}
      <div class="qg-layout">
        <div class="qg-left">${teamPanel(t)}${missionPanel(p)}${questsPanel(p)}</div>
        <div class="qg-right">${networkPanel(t)}${eventsPanel(t)}${advisorPanel(t)}</div>
      </div>
    </div>`;
  }

  // 26/12: the whole Mission principale card opens the full mission (Atelier). Links, buttons and the howto
  // summary keep their own action. Text selection does not navigate.
  document.addEventListener("click", (ev) => {
    if (ev.defaultPrevented) return;
    const card = ev.target.closest && ev.target.closest(".qg-mission");
    if (!card || (ev.target.closest && ev.target.closest("a, button, summary, input, select, textarea, label"))) return;
    if (window.getSelection && String(window.getSelection()).trim()) return;
    location.hash = "#/parcours";
  });

  window.UsineQuartier = { html };
})();
