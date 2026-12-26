const TEAM = {
  data: null, filter: "tous", reltype: "tous", selected: [], relation: null,
  importAgent: "", importResult: null,
};
const TEAM_SKILL_STATES = [
  ["accessible", "Accessible"], ["en_apprentissage", "En apprentissage"], ["en_validation", "En validation"],
  ["maitrisee", "Maîtrisée"], ["verrouillee", "Verrouillée"],
];
const TEAM_REL_LABELS = {
  collaboration: "Collaboration observée", affinite: "Affinité opérationnelle",
  complementarite: "Complémentarité", recente: "Collaboration récente",
};
const TEAM_PROGRAM_KIND = {
  remettre_en_activite: "Relance", validation: "Validation", apprentissage: "Apprentissage",
  manque: "Manque identifié", decouverte: "Découverte", deblocage: "Prérequis", observer: "Observation",
};

function teamSeed(value) {
  let h = 2166136261;
  const text = String(value ?? "");
  for (let i = 0; i < text.length; i += 1) { h ^= text.charCodeAt(i); h = Math.imul(h, 16777619); }
  return h >>> 0;
}

function teamInitials(name) {
  return String(name || "?").split(/\s+/).filter(Boolean).slice(0, 2).map((word) => Array.from(word)[0] || "").join("").toUpperCase() || "?";
}

function teamShort(text, size = 28) {
  const value = String(text ?? "");
  return value.length > size ? value.slice(0, size - 1) + "…" : value;
}

function teamAgentName(agent) {
  return (agent && (agent.agent_name || agent.name || agent.agent_id)) || "";
}

function teamAgentRole(agent) {
  return (agent && (agent.agent_role || agent.role)) || "";
}

function teamAgentLabel(agent) {
  const name = teamAgentName(agent), role = teamAgentRole(agent);
  return name && role && name !== role ? `${name} — ${role}` : (name || role);
}

function teamPct(value) { return `${Math.round(Number(value || 0) * 100)} %`; }

function teamAgo(days) {
  if (days == null) return "jamais";
  if (days === 0) return "aujourd’hui";
  if (days === 1) return "hier";
  return `il y a ${days} j`;
}

function teamStatusPill(agent) {
  return `<span class="team-pill ts-${esc(agent.team_status)}" title="${esc(agent.status_reason)}">${esc(agent.team_status_label)}</span>`;
}

function crewRoleKind(agent) {
  const text = `${agent.role || ""} ${agent.profession_id || ""} ${(agent.specialties || []).join(" ")}`.toLowerCase();
  const byText = [
    ["audio", /audio|son\b|sonore|voix|musi/],
    ["video", /vidéo|video|montage|tournage/],
    ["3d", /3d|figurine|modeleur|modèle|modele/],
    ["image", /image|visuel|graphi|illustr|dessin|photo/],
    ["data", /données|donnees|data|analys|statisti/],
    ["text", /rédact|redact|texte|écriv|ecriv|document|copywrit/],
    ["delivery", /livr|logisti|packag|expédi|expedi/],
    ["software", /logiciel|développ|developp|codeur|développeur|developpeur|architect|technique/],
    ["planning", /plan|coordin|projet|chef/],
  ];
  for (const [kind, pattern] of byText) if (pattern.test(text)) return kind;
  const caps = [...(agent.top_skills || []), ...(agent.required_capabilities || []), ...(agent.skills || []).map((item) => item.capability)];
  if (caps.some((cap) => String(cap).startsWith("audio."))) return "audio";
  if (caps.some((cap) => String(cap).startsWith("media.video"))) return "video";
  if (caps.some((cap) => /^(3d\.|media\.3d|render\.)/.test(String(cap)))) return "3d";
  if (caps.some((cap) => ["media.image", "photo.scene", "review.visual_compare", "review.expert"].includes(String(cap)))) return "image";
  if (caps.some((cap) => /^(data\.|content\.)/.test(String(cap)))) return "data";
  if (caps.some((cap) => /^(text\.|document\.)/.test(String(cap)))) return "text";
  if (caps.some((cap) => /^(deliver\.|project\.)/.test(String(cap)))) return "delivery";
  if (caps.some((cap) => /^(software\.|code\.)/.test(String(cap)))) return "software";
  if (caps.some((cap) => /^(plan\.)/.test(String(cap)))) return "planning";
  return "";
}

function crewAccessoryLabel(kind) {
  return {
    audio: "casque d’écoute", software: "lunettes de précision", image: "monocle d’analyse",
    video: "viseur de tournage", "3d": "cale de modelage", data: "règle graduée",
    text: "plume de rédaction", delivery: "sceau de livraison", planning: "carnet de suivi",
  }[kind] || "";
}

function crewAvatarNote(agent) {
  const kind = crewRoleKind(agent);
  const level = Math.max(1, Number(agent.level?.number || 1));
  const mastered = Math.max(0, Number(agent.mastered_skills ?? (agent.skills || []).filter((item) => item.state === "maitrisee").length));
  const parts = [];
  if (crewAccessoryLabel(kind)) parts.push(`accessoire de rôle : ${crewAccessoryLabel(kind)}`);
  if (level > 1) parts.push(`${Math.min(3, level - 1)} chevron(s) — niveau ${level} mesuré`);
  parts.push(mastered ? `${Math.min(3, mastered)} pastille(s) — ${mastered} compétence(s) maîtrisée(s)` : "aucune compétence maîtrisée");
  return parts.join(" · ");
}

function crewAvatar(agent, size = 56) {
  const seed = teamSeed(agent.agent_id || agent.name);
  const tint = seed % 4;
  const head = Math.floor(seed / 4) % 3;
  const eyes = Math.floor(seed / 12) % 3;
  const antenna = Math.floor(seed / 36) % 2;
  const mouth = Math.floor(seed / 72) % 2;
  const level = Math.max(1, Number(agent.level?.number || 1));
  const mastered = Math.min(3, Math.max(0, Number(agent.mastered_skills ?? (agent.skills || []).filter((item) => item.state === "maitrisee").length)));
  const role = crewRoleKind(agent);
  const heads = [
    '<rect class="crew-head" x="16" y="15" width="32" height="30" rx="10"/>',
    '<path class="crew-head" d="M21 15 H43 Q48 15 48 21 V34 Q48 44 39 44 H25 Q16 44 16 34 V21 Q16 15 21 15 Z"/>',
    '<path class="crew-head" d="M18 20 Q18 12 32 12 Q46 12 46 20 L48 38 Q48 45 41 45 H23 Q16 45 16 38 Z"/>',
  ];
  const eyeShapes = [
    '<rect class="crew-visor" x="22" y="24" width="20" height="9" rx="4.5"/><circle class="crew-eye" cx="28" cy="28.5" r="2"/><circle class="crew-eye" cx="36" cy="28.5" r="2"/>',
    '<rect class="crew-visor" x="21" y="26" width="22" height="5" rx="2.5"/><circle class="crew-eye" cx="26" cy="28.5" r="1.5"/><circle class="crew-eye" cx="32" cy="28.5" r="1.5"/><circle class="crew-eye" cx="38" cy="28.5" r="1.5"/>',
    '<circle class="crew-visor-ring" cx="26" cy="28" r="4"/><circle class="crew-eye" cx="26" cy="28" r="1.8"/><circle class="crew-visor-ring" cx="38" cy="28" r="4"/><circle class="crew-eye" cx="38" cy="28" r="1.8"/>',
  ];
  const mouthShape = mouth
    ? '<path class="crew-line" d="M28 38 Q32 41 36 38"/>'
    : '<line class="crew-line" x1="28" y1="39" x2="36" y2="39"/>';
  const accessories = {
    audio: '<g class="crew-accessory"><path class="crew-acc-line" d="M15 30 Q15 14 32 14 Q49 14 49 30"/><rect class="crew-acc-fill" x="12.5" y="25" width="5" height="10" rx="2"/><rect class="crew-acc-fill" x="46.5" y="25" width="5" height="10" rx="2"/><path class="crew-acc-line" d="M47 35 Q43 41 36 40"/><circle class="crew-acc-dot" cx="35" cy="40" r="1.6"/></g>',
    software: '<g class="crew-accessory"><rect class="crew-acc-frame" x="20" y="24.5" width="11" height="7" rx="2"/><rect class="crew-acc-frame" x="33" y="24.5" width="11" height="7" rx="2"/><line class="crew-acc-line" x1="31" y1="27.5" x2="33" y2="27.5"/></g>',
    image: '<g class="crew-accessory"><circle class="crew-acc-line" cx="37" cy="28.5" r="5.4"/><line class="crew-acc-line" x1="41" y1="32.5" x2="45" y2="36.5"/></g>',
    video: '<g class="crew-accessory"><path class="crew-acc-line" d="M19 17 H13 V23 M45 17 H51 V23"/><rect class="crew-acc-fill" x="27" y="8.5" width="10" height="5" rx="1.5"/></g>',
    "3d": '<g class="crew-accessory"><path class="crew-acc-line" d="M46 50 l5 2.8 v5.7 l-5 2.8 l-5 -2.8 v-5.7 z M41 52.8 l5 2.8 l5 -2.8 M46 55.6 v5.7"/></g>',
    data: '<g class="crew-accessory"><rect class="crew-acc-dot" x="20" y="56" width="2.5" height="5"/><rect class="crew-acc-dot" x="24" y="53" width="2.5" height="8"/><rect class="crew-acc-dot" x="28" y="51" width="2.5" height="10"/></g>',
    planning: '<g class="crew-accessory"><rect class="crew-acc-frame" x="20" y="51" width="11" height="10" rx="1.5"/><path class="crew-acc-line" d="M22.5 54 H28.5 M22.5 57 H27"/></g>',
    text: '<g class="crew-accessory"><path class="crew-acc-line" d="M19 38 Q28 25 39 19 M21 37 l-3 4 M37 20 l2 -4"/><path class="crew-acc-line" d="M16 42 H29"/></g>',
    delivery: '<g class="crew-accessory"><circle class="crew-acc-line" cx="22" cy="54" r="4"/><path class="crew-acc-line" d="M22 51 v6 M19.5 54 H24.5"/></g>',
  };
  let chevrons = "";
  for (let index = 0; index < Math.min(3, Math.max(0, level - 1)); index += 1) {
    chevrons += `<path class="crew-chevron" d="M9 ${61 - index * 3.1} l3.5 -2.5 l3.5 2.5"/>`;
  }
  let mastery = "";
  for (let index = 0; index < mastered; index += 1) {
    mastery += `<circle class="crew-mastery-dot" cx="${49 - index * 4.2}" cy="58" r="1.5"/>`;
  }
  // Style sobre et steampunk discret : même robot à tous les niveaux ; seuls les petits repères
  // mesurés (chevrons du niveau, pastilles des compétences maîtrisées) évoluent, jamais le rôle.
  const rivets = '<circle class="crew-rivet" cx="7" cy="7" r="1"/><circle class="crew-rivet" cx="57" cy="7" r="1"/><circle class="crew-rivet" cx="7" cy="57" r="1"/><circle class="crew-rivet" cx="57" cy="57" r="1"/>';
  return `<svg class="crew-avatar tint-${tint}" data-role="${esc(role || "general")}" data-level="${esc(level)}" width="${size}" height="${size}" viewBox="0 0 64 64" role="img" aria-label="${esc("Avatar de " + teamAgentLabel(agent) + " — " + crewAvatarNote(agent))}">
    <title>${esc("Avatar de " + teamAgentLabel(agent) + " — " + crewAvatarNote(agent))}</title>
    <rect class="crew-frame" x="1" y="1" width="62" height="62" rx="13"/>
    ${rivets}
    <path class="crew-shoulder" d="M13 63 Q15 49 32 49 Q49 49 51 63 Z"/>
    <rect class="crew-neck" x="27" y="42" width="10" height="9" rx="2"/>
    <circle class="crew-ear" cx="13" cy="30" r="4"/><circle class="crew-ear" cx="51" cy="30" r="4"/>
    ${antenna ? '<line class="crew-line" x1="32" y1="12" x2="32" y2="7"/><circle class="crew-eye" cx="32" cy="6" r="2"/>' : ""}
    ${heads[head]}${eyeShapes[eyes]}${mouthShape}
    <path class="crew-mark" d="M43 17 H46 L44 21 H41 Z"/>
    ${accessories[role] || ""}${chevrons}${mastery}
    <circle class="crew-badge" cx="53" cy="11" r="8"/><text class="crew-badge-text" x="53" y="14.4" text-anchor="middle">${level}</text>
  </svg>`;
}

function teamTabs(active) {
  return tabBar([
    { key: "equipe", label: "Équipe", href: "#/agents?tab=equipe" },
    { key: "relations", label: "Relations", href: "#/agents?tab=relations" },
  ], active);
}

function teamKpi(label, value, note) {
  return `<div class="team-kpi"><span>${esc(label)}</span><b>${esc(value)}</b><small>${esc(note)}</small></div>`;
}

function teamLevelText(agent) {
  return `Niveau ${agent.level.number} · ${agent.level.label}`;
}

function teamAgentCard(agent) {
  const next = agent.level.next;
  const working = agent.team_status === "actif" && agent.current_mission;
  const focus = working
    ? `<span class="crew-live-dot" aria-hidden="true"></span><span><b>Au travail</b> · ${esc(agent.current_mission.task_title)} <span class="muted">— ${esc(agent.current_mission.title)}</span></span>`
    : agent.next_mission
      ? `<span class="crew-state-word">En attente</span><span>Prochaine mission : ${esc(agent.next_mission.title)} <span class="muted">(${esc(agent.next_mission.task_title)})</span></span>`
      : `<span class="crew-state-word">${esc(agent.state_label)}</span><span>${esc(agent.status_reason)}</span>`;
  const skills = (agent.top_skills || []).map((capability) => (agent.skills || []).find((item) => item.capability === capability)).filter(Boolean).slice(0, 3);
  const reliability = agent.mission_count ? teamPct(agent.reliability) : "—";
  return `<a class="crew-card${working ? " is-working" : ""}" data-team-status="${esc(agent.team_status)}" href="#/agents/${encodeURIComponent(agent.agent_id)}" aria-label="${esc(teamAgentLabel(agent) + ", " + agent.team_status_label + ", " + teamLevelText(agent))}">
    <div class="crew-head">
      ${crewAvatar(agent, 58)}
      <div class="crew-id">
        <div class="crew-kicker">${esc((agent.specialties || []).slice(0, 2).join(" · ") || "Agent")}</div>
        <div class="crew-name">${esc(teamAgentLabel(agent))}</div>
        <div class="crew-mandate">${esc(agent.mandate || "Mandat non renseigné.")}</div>
      </div>
      <div class="crew-level" title="${esc("Niveau " + agent.level.number + " : " + agent.level.label)}"><span>NIV.</span><b>${esc(agent.level.number)}</b><small>${esc(agent.level.label)}</small></div>
    </div>
    <div class="crew-status">${teamStatusPill(agent)} <span class="small muted">${esc(agent.team_status === "actif" ? "une tâche s’exécute maintenant" : agent.team_status === "en_attente" ? "rien ne s’exécute maintenant" : agent.team_status === "disponible" ? "rien d’assigné" : "à remettre au travail")}</span></div>
    <div class="crew-current${working ? " is-live" : ""}">${focus}</div>
    <div class="crew-xp">
      <div class="crew-xp-head"><span><b>${esc(agent.xp)}</b> XP</span><span class="small muted">${next ? `vers ${esc(next.label)}` : "palier maximal"}</span></div>
      <div class="bar" role="progressbar" aria-label="${esc("Progression vers le niveau suivant de " + teamAgentLabel(agent))}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${next ? next.percent : 100}"><i style="width:${next ? next.percent : 100}%"></i></div>
    </div>
    <div class="crew-skills">${skills.length ? skills.map((skill) => `<span class="crew-skill st-${esc(skill.state)}" title="${esc(skill.state_label + " — " + skill.reason)}">${esc(skill.title)}</span>`).join("") : '<span class="small off">Aucune compétence observée pour l’instant.</span>'}</div>
    <div class="crew-foot"><span>${esc((agent.participation_totals || {}).listed ?? agent.mission_count)} mission(s) · fiabilité ${esc(reliability)}${agent.reliability_sample ? "" : " · échantillon faible"}</span><span>${esc(teamAgo(agent.days_since_activity))}</span></div>
  </a>`;
}

function teamFilteredAgents() {
  const agents = TEAM.data?.agents || [];
  if (TEAM.filter === "tous") return agents;
  return agents.filter((agent) => agent.team_status === TEAM.filter);
}

function teamGridHtml() {
  const agents = teamFilteredAgents();
  if (!agents.length) return `<div class="card empty">Aucun agent dans cette catégorie. Les seuils d’activité sont expliqués dans les règles ci-dessous.</div>`;
  return agents.map(teamAgentCard).join("");
}

function paintTeamGrid() {
  const grid = document.getElementById("team-grid");
  if (!grid) return;
  grid.innerHTML = teamGridHtml();
  document.querySelectorAll("[data-team-filter]").forEach((button) => {
    const on = button.dataset.teamFilter === TEAM.filter;
    button.classList.toggle("on", on);
    button.setAttribute("aria-pressed", on ? "true" : "false");
  });
  const count = document.getElementById("team-grid-count");
  if (count) count.textContent = `${teamFilteredAgents().length} agent(s) affiché(s)`;
}

function teamFiltersHtml(summary) {
  const items = [
    ["tous", "Tous", summary.agent_count], ["actif", "Au travail", summary.active], ["en_attente", "En attente", summary.waiting || 0],
    ["disponible", "Disponibles", summary.available], ["sous_utilise", "Sous-utilisés", summary.underused],
  ];
  return items.map(([key, label, count]) => `<button type="button" class="team-filter${TEAM.filter === key ? " on" : ""}" data-team-filter="${key}" aria-pressed="${TEAM.filter === key ? "true" : "false"}">${esc(label)} <span>${esc(count)}</span></button>`).join("");
}

function teamEventHtml(event) {
  const ticket = event.ticket_id ? ` <a href="#/tickets/${encodeURIComponent(event.ticket_id)}">${esc(event.ticket_id)}</a>` : "";
  const at = event.at ? ` <span>${esc(when(event.at))}</span>` : "";
  return `<div class="team-event tone-${esc(event.tone || "info")}"><i aria-hidden="true"></i><div>
    <div class="team-event-title">${esc(event.title)}</div>
    <div class="team-event-detail">${esc(event.detail || "")}</div>
    <div class="team-event-meta">${ticket}${at}</div>
  </div></div>`;
}

function teamEventsHtml(events, limit = 9) {
  if (!events.length) return `<div class="empty">Aucun événement observé pour l’instant.</div>`;
  const head = events.slice(0, limit).map(teamEventHtml).join("");
  const rest = events.slice(limit, 60);
  return `<div class="team-event-list">${head}</div>${rest.length ? `<details class="team-events-more"><summary>Voir ${rest.length} autre(s) événement(s)</summary><div class="team-event-list">${rest.map(teamEventHtml).join("")}</div></details>` : ""}`;
}

function teamGmHtml(data) {
  const gm = data.game_master || {};
  const recs = (gm.recommendations || []).slice(0, 4);
  const underused = (gm.signals?.underused || []).map((item) => `<li>${esc(item.agent_name ? `${item.agent_name}${item.agent_role ? ` — ${item.agent_role}` : ""}` : item.name)} — ${esc(item.reason)}</li>`).join("");
  const recHtml = recs.length ? recs.map((item) => `<div class="gm-rec">
      <div class="gm-rec-head"><span class="gm-priority">${esc(TEAM_PROGRAM_KIND[item.kind] || item.kind)}</span><a href="#/agents/${encodeURIComponent(item.agent_id)}"><b>${esc(item.agent_role ? `${item.agent_name} — ${item.agent_role}` : item.agent_name)}</b></a></div>
      <div class="gm-rec-title">${esc(item.title)}</div>
      <div class="gm-rec-why">${esc(item.why)}</div>
      ${window.UX && window.UX.howtoHtml ? window.UX.howtoHtml(item.howto, { open: false }) : ""}
    </div>`).join("") : `<div class="empty">Aucune action prioritaire pour l’instant.</div>`;
  return `<section class="card team-gm-card">
    <div class="team-card-head"><div><span class="team-kicker">Game Master · règles locales</span><h2>Conseiller d’équipe</h2></div><span class="team-rule-tag">déterministe</span></div>
    <p class="small muted">${esc(gm.summary || "")}</p>
    ${underused ? `<div class="gm-signal"><b>Agents à remettre en mouvement</b><ul>${underused}</ul></div>` : ""}
    <div class="gm-recs">${recHtml}</div>
    <p class="small off gm-limit">Aucun modèle n’est appelé. Les recommandations relisent les preuves et les fournisseurs disponibles.</p>
  </section>`;
}

function teamRulesHtml(data) {
  const rules = data.rules || {};
  const xp = rules.xp || {};
  const validation = rules.validation || {};
  const activity = rules.activity || {};
  const levelLines = (rules.levels || []).slice(1).map((level) => {
    const bits = [];
    if (level.min_tasks != null) bits.push(`${level.min_tasks} tâche(s) validée(s)`);
    if (level.min_points != null) bits.push(`${level.min_points} point(s) d’XP`);
    if (level.min_missions != null) bits.push(`${level.min_missions} mission(s) réussie(s)`);
    return `<li><b>Niveau ${esc(level.level)} — ${esc(level.label)} :</b> ${esc(bits.join(" · "))}</li>`;
  }).join("");
  const overrides = Object.keys(validation.overrides || {});
  return `<details class="card team-rules">
    <summary><span><b>Comment l’équipe est-elle calculée ?</b> <span class="small muted">Règles, sources et limites</span></span><span class="team-rule-tag">lisible</span></summary>
    <div class="team-rules-body">
      <div class="team-rules-grid">
        <div><h3>XP — expérience accumulée</h3><p>${esc(rules.explanation?.xp || "")}</p><p class="small muted">Base ${esc(xp.base_min)} à ${esc(xp.base_max)} XP par tâche réussie selon la difficulté mesurée (jamais doublée) · qualité 0.50 à 1.00 · répétition plancher ${esc(xp.repeat_floor)} · nouveauté ${esc(xp.novelty_bonus)} XP · plafond ${esc(xp.max_task_xp_per_ticket)} XP par agent et par mission · bonus de mission réussie ${esc(xp.mission_bonus)} XP une fois par agent participant.</p></div>
        <div><h3>Niveau — maturité opérationnelle</h3><p>${esc(rules.explanation?.level || "")}</p><ul class="team-rules-list">${levelLines}</ul></div>
        <div><h3>Validation d’une compétence</h3><p>${esc(rules.explanation?.mastery || "")}</p><p class="small muted">Seuils par défaut : ${esc(validation.min_successes)} réussites sur ${esc(validation.min_distinct_requests)} demandes distinctes, fiabilité ≥ ${esc(teamPct(validation.min_reliability))}. ${overrides.length ? `${overrides.length} capacité(s) ont un seuil déclaré spécifique.` : "Aucun seuil spécifique déclaré."}</p></div>
        <div><h3>Activité et relations</h3><p class="small">Sous-utilisation : aucune activité depuis ${esc(activity.underused_after_days)} j, ou moins de deux missions après ${esc(activity.thin_activity_min_age_days)} j ; grâce de ${esc(activity.new_agent_grace_days)} j pour un nouvel agent. Affinité : au moins ${esc(activity.affinity_min_shared)} missions communes, ${esc(activity.affinity_min_successes)} réussies ensemble et ${esc(teamPct(activity.affinity_min_quality))} de qualité.</p><p class="small muted">${esc(rules.explanation?.relations || "")}</p></div>
      </div>
      <div class="team-evidence-key" aria-label="Nature des informations">
        <span class="team-evidence measured">Mesuré</span><span>missions, critères, méthodes, tâches, dates, résultats</span>
        <span class="team-evidence estimated">Estimé</span><span>complexité d’une mission</span>
        <span class="team-evidence recommended">Recommandé</span><span>programme et missions proposées</span>
        <span class="team-evidence validated">Validé</span><span>maîtrise calculée par les seuils de preuves</span>
      </div>
      <details class="team-rules-more"><summary>Sources et limites</summary><ul>${(data.sources || []).map((item) => `<li>${esc(item)}</li>`).join("")}</ul><ul>${(data.limits || []).map((item) => `<li>${esc(item)}</li>`).join("")}</ul><p class="small off">Règles lues dans : ${esc(rules.source || "valeurs par défaut")} · prérequis par défaut : ${esc(rules.prerequisites_defaults_source || "capacités présentes dans le registre")} (${esc(Object.keys(rules.default_prerequisites || {}).length)} relation(s)) · surcharges : ${esc(rules.prerequisites_source || "equipe/parcours.json")}.</p></details>
    </div>
  </details>`;
}

function teamSummaryHtml(data) {
  const s = data.summary;
  return `<div class="team-kpis">
    ${teamKpi("Agents", s.agent_count, `${s.active} au travail · ${s.waiting || 0} en attente · ${s.available} disponible(s) · ${s.underused} sous-utilisé(s)`)}
    ${teamKpi("Missions réussies", s.successful_missions, `${s.missions} mission(s) observée(s) · ${s.failures} non réussie(s)`)}
    ${teamKpi("Fiabilité d’équipe", s.missions ? teamPct(s.reliability) : "—", "réussites / missions observées")}
    ${teamKpi("Compétences maîtrisées", s.mastered_skills, `${s.transmissible_methods} méthode(s) réutilisable(s)`)}
    ${teamKpi("XP cumulée", s.xp_total, "expérience gagnée sur des résultats réels")}
  </div>`;
}

function teamEquipeBody(data) {
  if (!data.agents.length) {
    return `<div class="card team-empty">
      <span class="team-kicker">L’équipe commence ici</span><h2>Aucun agent dans le quartier général</h2>
      <p class="muted">Les agents de l’Usine sont les fiches professionnelles versionnées. Créez-en un pour commencer à observer son travail, ses compétences et sa progression. Aucun XP ni aucune maîtrise ne sont attribués d’office.</p>
      <button type="button" class="primary" data-team-new>＋ Créer un agent</button>
    </div>${teamRulesHtml(data)}`;
  }
  const s = data.summary;
  const side = `<aside class="team-side">
    ${teamGmHtml(data)}
    <section class="card team-feed"><div class="team-card-head"><div><span class="team-kicker">Journal d’équipe</span><h2>Ce qui vient de se passer</h2></div><span class="team-rule-tag">${(data.events || []).length}</span></div>${teamEventsHtml(data.events || [], 9)}</section>
  </aside>`;
  return `${teamSummaryHtml(data)}
    <div class="team-overview-note"><span><b>${esc(s.active)}</b> agent(s) au travail (une tâche s’exécute)</span><span><b>${esc(s.underused)}</b> à ne pas laisser stagner</span><span><b>${esc(s.quests_active || 0)}</b> mission(s) en cours</span><span class="muted">Lecture dérivée des preuves de l’Usine, actualisée avec la page.</span></div>
    <div class="team-layout">
      <div>
        <div class="team-toolbar"><div class="team-filters" role="group" aria-label="Filtrer les agents">${teamFiltersHtml(s)}</div><span class="small muted" id="team-grid-count">${teamFilteredAgents().length} agent(s) affiché(s)</span></div>
        <div class="crew-grid" id="team-grid">${teamGridHtml()}</div>
      </div>
      ${side}
    </div>
    ${teamRulesHtml(data)}`;
}

// --- réseau des relations -------------------------------------------------

function teamNodePositions(agents, width = 920, height = 500) {
  const count = agents.length, cx = width / 2, cy = height / 2 - 6;
  if (count === 1) return [[cx, cy]];
  if (count === 2) return [[cx - 250, cy], [cx + 250, cy]];
  const rx = Math.min(365, 165 + count * 27), ry = Math.min(180, 92 + count * 19);
  return agents.map((_, index) => {
    const angle = -Math.PI / 2 + (index * 2 * Math.PI) / count;
    return [Math.round(cx + Math.cos(angle) * rx), Math.round(cy + Math.sin(angle) * ry)];
  });
}

function teamEdgePrimary(relation) {
  if ((relation.types || []).includes("affinite")) return "affinite";
  if ((relation.types || []).includes("complementarite")) return "complementarite";
  return "collaboration";
}

function teamNetworkSvg(agents, relations) {
  if (!agents.length) return `<div class="empty">Aucun agent à représenter.</div>`;
  const width = 920, height = 520;
  const positions = teamNodePositions(agents, width, height);
  const index = new Map(agents.map((agent, i) => [agent.agent_id, i]));
  const edges = relations.map((relation) => {
    const ia = index.get(relation.a), ib = index.get(relation.b);
    if (ia == null || ib == null) return "";
    const [x1, y1] = positions[ia], [x2, y2] = positions[ib];
    const primary = teamEdgePrimary(relation);
    const recent = (relation.types || []).includes("recente") ? " is-recent" : "";
    const stroke = 1.4 + Math.min(relation.shared_count || 0, 4) * 0.85;
    return `<line class="team-edge edge-${primary}${recent}" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" style="stroke-width:${stroke}" data-team-rel-a="${esc(relation.a)}" data-team-rel-b="${esc(relation.b)}"><title>${esc(relation.a_name + " × " + relation.b_name + " : " + relation.types_labels.join(", "))}</title></line>`;
  }).join("");
  const nodes = agents.map((agent, i) => {
    const [x, y] = positions[i];
    const selected = TEAM.selected.includes(agent.agent_id) ? " sel" : "";
    return `<g class="team-node ts-${esc(agent.team_status)}${selected}" transform="translate(${x} ${y})" tabindex="0" role="button" data-team-agent="${esc(agent.agent_id)}" aria-label="${esc("Agent " + teamAgentLabel(agent) + " : " + agent.team_status_label + ", " + teamLevelText(agent))}">
      <title>${esc(teamAgentLabel(agent) + " — " + agent.state_label + " · " + teamLevelText(agent))}</title>
      <circle class="node-disc" r="30"/><text class="node-initials" y="5" text-anchor="middle">${esc(teamInitials(teamAgentName(agent)))}</text>
      <text class="node-name" y="49" text-anchor="middle">${esc(teamShort(teamAgentName(agent), 27))}</text>
      <text class="node-level" y="63" text-anchor="middle">Niv. ${esc(agent.level.number)} · ${esc(teamShort(agent.team_status_label, 14))}</text>
    </g>`;
  }).join("");
  return `<svg class="team-network" viewBox="0 0 ${width} ${height}" role="img" aria-label="Réseau des relations entre agents">${edges}${nodes}</svg>`;
}

function teamRelationLegendHtml() {
  return `<div class="team-legend" aria-label="Légende du réseau">
    <span><i class="lg-aff"></i> affinité confirmée</span><span><i class="lg-collab"></i> collaboration</span>
    <span><i class="lg-comp"></i> complémentarité</span><span><i class="lg-recent"></i> récente (plus opaque)</span>
    <span class="muted">épaisseur = nombre de missions communes</span>
  </div>`;
}

function teamRelationInspectorHtml(data) {
  const chosen = TEAM.selected.map((agentId) => (data.agents || []).find((agent) => agent.agent_id === agentId)).filter(Boolean);
  if (!chosen.length) {
    return `<div class="team-rel-empty"><span class="team-kicker">Inspecteur de relation</span><h2>Choisir deux agents</h2><p class="muted">Cliquez un premier agent dans le réseau, puis un second — ou choisissez directement un lien ci-contre. La fréquence des collaborations et leur qualité sont examinées séparément.</p></div>`;
  }
  if (chosen.length === 1) {
    return `<div class="team-rel-empty"><span class="team-kicker">Premier agent</span><h2>${esc(teamAgentLabel(chosen[0]))}</h2><p class="muted">Choisissez maintenant un second agent pour examiner leur relation réelle.</p><div class="row" style="margin-top:10px">${crewAvatar(chosen[0], 50)}${teamStatusPill(chosen[0])}</div></div>`;
  }
  if (!TEAM.relation) {
    return `<div class="team-rel-empty"><span class="team-kicker">Relation</span><h2>${esc(teamAgentLabel(chosen[0]))} × ${esc(teamAgentLabel(chosen[1]))}</h2><p class="muted"><span class="spin"></span> Lecture des missions communes…</p></div>`;
  }
  const relation = TEAM.relation;
  const badges = (relation.types || []).map((type) => `<span class="rel-badge rel-${esc(type)}">${esc(TEAM_REL_LABELS[type] || type)}</span>`).join("");
  const missions = (relation.missions || []).map((mission) => {
    const commonCaps = (mission.capabilities || []).map((capability) => `<span class="cap">${esc(capability)}</span>`).join(" ");
    const anyCaps = (mission.capabilities_any || []).map((capability) => `<span class="cap">${esc(capability)}</span>`).join(" ");
    return `<div class="team-rel-mission">
      <div class="spread"><a href="#/tickets/${encodeURIComponent(mission.ticket_id)}"><b>${esc(mission.title || mission.ticket_id)}</b></a>${mission.success ? '<span class="pill s-succeeded">réussie ensemble</span>' : '<span class="pill s-failed">non réussie ensemble</span>'}</div>
      <div class="small muted">${esc(mission.ticket_id)} · ${esc(when(mission.recorded_at))}</div>
      <div class="small">${commonCaps ? `Compétences communes : ${commonCaps}` : anyCaps ? `Compétences mobilisées : ${anyCaps}` : "Aucune capacité commune sur les tâches attribuées."}</div>
    </div>`;
  }).join("") || `<div class="empty">Aucune mission commune enregistrée. La complémentarité, si elle existe, ne repose que sur les compétences déjà maîtrisées.</div>`;
  return `<div class="team-relation-inspector">
    <div class="team-card-head"><div><span class="team-kicker">Relation réelle</span><h2>${esc(relation.a_name)} <span class="muted">×</span> ${esc(relation.b_name)}</h2></div><button type="button" class="ghost small" id="team-rel-clear">Effacer</button></div>
    <div class="team-rel-badges">${badges || '<span class="team-rule-tag">aucun lien qualifié</span>'}</div>
    <div class="team-rel-stats">
      <div class="team-rel-stat"><span>Missions communes</span><b>${esc(relation.shared_count)}</b></div>
      <div class="team-rel-stat"><span>Réussies ensemble</span><b>${esc(relation.success_count)}</b></div>
      <div class="team-rel-stat"><span>Qualité de l’association</span><b>${relation.shared_count ? teamPct(relation.quality) : "—"}</b></div>
    </div>
    <p class="team-rel-reading">${esc(relation.interpretation)}</p>
    <div class="team-rel-last"><b>Dernière mission commune :</b> ${esc(relation.last_shared_at ? when(relation.last_shared_at) : "aucune")} <span class="muted">· fréquence : ${esc(relation.frequency)}</span></div>
    ${(relation.types || []).includes("complementarite") ? `<div class="small"><b>Ce que chacun apporte déjà :</b> ${esc(relation.a_name)} — ${esc((relation.a_mastered_only || []).join(", ") || "—")} · ${esc(relation.b_name)} — ${esc((relation.b_mastered_only || []).join(", ") || "—")}</div>` : ""}
    <h3>Dernières missions partagées</h3>
    <div class="team-rel-missions">${missions}</div>
  </div>`;
}

function teamRelationListHtml(data, relations) {
  if (!relations.length) return `<div class="empty">Aucun lien de ce type. Les missions communes et les compétences déjà maîtrisées alimentent seules le réseau.</div>`;
  return relations.map((relation) => {
    const active = TEAM.selected.includes(relation.a) && TEAM.selected.includes(relation.b);
    return `<button type="button" class="team-rel-item${active ? " on" : ""}" data-team-rel-a="${esc(relation.a)}" data-team-rel-b="${esc(relation.b)}">
      <span class="team-rel-names">${esc(relation.a_name)} <span class="muted">×</span> ${esc(relation.b_name)}</span>
      <span class="small muted">${esc(relation.shared_count)} commune(s) · ${esc(relation.types_labels.join(" · "))}</span>
    </button>`;
  }).join("");
}

function teamRelationsInner(data) {
  if (!data.agents.length) return `<div class="card card empty"><h2>Pas encore de réseau</h2><p>Les relations sont calculées à partir des missions réellement observées et des compétences déjà maîtrisées. Ajoutez un agent puis confiez-lui des missions pour voir le réseau apparaître.</p><a href="#/agents?tab=equipe">← Retour à l’équipe</a></div>`;
  const types = [["tous", "Tous les liens"], ["collaboration", "Collaboration"], ["affinite", "Affinité"], ["complementarite", "Complémentarité"], ["recente", "Récente"]];
  const relations = (data.relations || []).filter((relation) => TEAM.reltype === "tous" || (relation.types || []).includes(TEAM.reltype));
  const filters = types.map(([key, label]) => `<button type="button" class="team-filter${TEAM.reltype === key ? " on" : ""}" data-team-reltype="${key}" aria-pressed="${TEAM.reltype === key ? "true" : "false"}">${esc(label)}</button>`).join("");
  return `<div class="team-relations-head"><div><span class="team-kicker">Une équipe, pas une collection</span><h2>Relations entre agents</h2><p class="muted">La fréquence indique combien de missions ont été partagées ; la qualité indique combien ont été réussies ensemble. La complémentarité compare seulement ce que chacun maîtrise déjà.</p></div><div class="team-relations-count"><b>${(data.relations || []).length}</b><span>relation(s) calculée(s)</span></div></div>
    <div class="team-toolbar"><div class="team-filters" role="group" aria-label="Filtrer les liens">${filters}</div><span class="small muted">${relations.length} lien(s) affiché(s)</span></div>
    <div class="team-relations-grid">
      <section class="card team-network-card">
        <div class="team-card-head"><div><span class="team-kicker">Réseau d’équipe</span><h2>Qui travaille avec qui ?</h2></div><span class="small muted">${data.agents.length} nœud(s) · ${relations.length} lien(s)</span></div>
        <div class="team-network-wrap">${teamNetworkSvg(data.agents, relations)}</div>
        ${teamRelationLegendHtml()}
        ${relations.length ? "" : `<div class="team-network-empty">Aucun lien ne correspond à ce filtre.</div>`}
        <h3>Liens à examiner</h3>
        <div class="team-rel-list">${teamRelationListHtml(data, relations)}</div>
      </section>
      <section class="card team-inspector" id="team-relation-inspector">${teamRelationInspectorHtml(data)}</section>
    </div>
    <div class="team-rel-note small muted">Le mentorat et la dépendance opérationnelle ne sont pas déduits sans déclaration explicite : une corrélation de missions ne prouve ni l’un ni l’autre.</div>`;
}

function paintTeamRelations() {
  const container = document.getElementById("team-relations-body");
  if (!container || !TEAM.data) return;
  container.innerHTML = teamRelationsInner(TEAM.data);
  wireTeamRelations();
}

async function loadTeamRelation(a, b) {
  TEAM.relation = null;
  paintTeamRelations();
  try {
    const relation = await api(`/api/equipe/relations/${encodeURIComponent(a)}/${encodeURIComponent(b)}`);
    if (TEAM.selected.length !== 2 || !TEAM.selected.includes(a) || !TEAM.selected.includes(b)) return;
    TEAM.relation = relation;
    paintTeamRelations();
  } catch (error) {
    if (!isStale(error)) toast(String(error.message || error));
  }
}

function teamPickAgent(agentId) {
  const selected = [...TEAM.selected];
  const position = selected.indexOf(agentId);
  if (position >= 0) selected.splice(position, 1);
  else { selected.push(agentId); while (selected.length > 2) selected.shift(); }
  TEAM.selected = selected;
  TEAM.relation = null;
  if (selected.length === 2) { void loadTeamRelation(selected[0], selected[1]); return; }
  paintTeamRelations();
}

function teamChooseRelation(a, b) {
  TEAM.selected = [a, b];
  void loadTeamRelation(a, b);
}

function wireTeamRelations() {
  document.querySelectorAll("[data-team-reltype]").forEach((button) => button.addEventListener("click", () => {
    TEAM.reltype = button.dataset.teamReltype;
    TEAM.relation = null;
    paintTeamRelations();
  }));
  document.querySelectorAll(".team-edge").forEach((edge) => edge.addEventListener("click", (event) => {
    event.stopPropagation();
    teamChooseRelation(edge.dataset.teamRelA, edge.dataset.teamRelB);
  }));
  document.querySelectorAll(".team-node").forEach((node) => {
    node.addEventListener("click", () => teamPickAgent(node.dataset.teamAgent));
    node.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); teamPickAgent(node.dataset.teamAgent); }
    });
  });
  document.querySelectorAll(".team-rel-item").forEach((button) => button.addEventListener("click", () => teamChooseRelation(button.dataset.teamRelA, button.dataset.teamRelB)));
  document.getElementById("team-rel-clear")?.addEventListener("click", () => { TEAM.selected = []; TEAM.relation = null; paintTeamRelations(); });
}

// --- fiche individuelle ---------------------------------------------------

function teamAgentPageHtml(d) {
  const agent = d.agent;
  const next = agent.level.next;
  const specialties = agent.specialties || [];
  return `<p class="team-back"><a href="#/agents?tab=equipe">← Retour au quartier général</a></p>
    <div class="team-agent-hero card">
      <div class="team-portrait">${crewAvatar(agent, 86)}</div>
      <div class="team-agent-id">
        <span class="team-kicker">Fiche agent · ${esc(specialties.join(" · ") || "sans spécialité déclarée")}</span>
        <h1>${esc(teamAgentLabel(agent))}</h1>
        <p class="team-mandate">${esc(agent.mandate || "Mandat non renseigné.")}</p>
        <div class="row">${teamStatusPill(agent)}<span class="team-pill">${esc(teamLevelText(agent))}</span><span class="team-rule-tag">profil v${esc(agent.revision)}</span></div>
        <div class="team-agent-meta small muted">Créé le ${esc(when(agent.created_at))} · ${esc(agent.status_reason)}${agent.current_mission ? ` <a href="#/tickets/${encodeURIComponent(agent.current_mission.ticket_id)}">voir la mission</a>` : agent.next_mission ? ` <a href="#/tickets/${encodeURIComponent(agent.next_mission.ticket_id)}">voir la mission</a>` : ""}</div>
        ${agent.last_mission_issue ? `<div class="team-agent-meta small muted">${esc(agent.last_mission_issue.text)} <a href="#/tickets/${encodeURIComponent(agent.last_mission_issue.ticket_id)}">voir la mission</a> · ce n’est pas un état d’activité.</div>` : ""}
        <div class="team-avatar-caption small muted">Avatar : ${esc(crewAvatarNote(agent))}.</div>
      </div>
      <div class="team-agent-actions">
        <button type="button" class="ghost small" id="team-specialize">Spécialiser</button>
        <button type="button" class="ghost small" data-team-copy>Copier pour une IA</button>
        <button type="button" class="ghost small" data-team-export>Télécharger la fiche</button>
        <button type="button" class="ghost small" data-team-refresh>Actualiser</button>
      </div>
    </div>
    
    <div class="team-agent-metrics">
      <div><span>Niveau global</span><b>${esc(agent.level.number)}</b><small>${esc(agent.level.label)}</small></div>
      <div><span>Expérience</span><b>${esc(agent.xp)}</b><small>XP cumulée</small></div>
      <div><span>Missions réussies</span><b>${esc((agent.participation_totals || {}).succeeded ?? agent.successful_missions)}</b><small>sur ${esc((agent.participation_totals || {}).listed ?? agent.mission_count)} mission(s) · ${esc((agent.participation_totals || {}).running || 0)} en cours</small></div>
      <div><span>Fiabilité</span><b>${agent.mission_count ? esc(teamPct(agent.reliability)) : "—"}</b><small>${agent.reliability_sample ? "échantillon suffisant" : "échantillon faible"}</small></div>
      <div><span>Dernière activité</span><b>${esc(teamAgo(agent.days_since_activity))}</b><small>${esc(agent.last_activity_at ? when(agent.last_activity_at) : "aucune preuve")}</small></div>
    </div>
    <div class="team-detail-grid">
      <div class="team-detail-main">
        <section class="card team-skills-card">
          <div class="team-card-head"><div><span class="team-kicker">Arbre de compétences</span><h2>Ce que l’agent sait faire — et comment il le prouve</h2></div><span class="team-rule-tag">${agent.skills_summary.total} compétence(s)</span></div>
          <p class="small muted">Une compétence n’est maîtrisée qu’après plusieurs réussites sur des demandes distinctes, avec une fiabilité suffisante. Les répétitions d’un même cas restent visibles, sans devenir une maîtrise.</p>
          <div class="team-skill-legend">${TEAM_SKILL_STATES.map(([key, label]) => `<span><i class="state-dot st-${key}"></i>${esc(label)}</span>`).join("")}</div>
          ${teamSkillsHtml(agent)}
        </section>
        ${teamMissionsHtml(agent)}
        ${teamProfileHtml(d)}
        ${teamImportHtml(agent, d)}
      </div>
      <aside class="team-detail-side">
        ${teamLevelHtml(agent, next)}
        ${teamAdvisorHtml(agent, d)}
        ${teamStrengthsHtml(agent)}
        ${teamAgentRelationsHtml(agent, d)}
      </aside>
    </div>
    ${teamRulesHtml(d)}`;
}

function teamSkillsHtml(agent) {
  const skills = agent.skills || [];
  if (!skills.length) return `<div class="empty">Aucune compétence déclarée ou observée dans les tâches de cet agent.</div>`;
  const byCapability = new Map(skills.map((skill) => [skill.capability, skill]));
  const branches = (agent.skill_tree?.branches || []).map((branch) => {
    const nodes = (branch.nodes || []).map((capability) => byCapability.get(capability)).filter(Boolean);
    const open = nodes.some((skill) => skill.state === "maitrisee" || skill.state === "en_validation" || skill.gap);
    return `<details class="team-branch"${open ? " open" : ""}>
      <summary><span class="team-branch-label">${esc(branch.label)}</span><span class="team-branch-count">${esc(branch.mastered)}/${esc(branch.total)} maîtrisée(s)</span></summary>
      <div class="branch-flow">${nodes.map(teamSkillNodeHtml).join("")}</div>
    </details>`;
  }).join("");
  return `<div class="team-forest">${branches}</div>`;
}

function teamSkillNodeHtml(skill) {
  const evidence = (skill.evidence?.successes || []).slice(-8).reverse().map((entry) => `<a href="#/tickets/${encodeURIComponent(entry.ticket_id)}" title="${esc(entry.title)}">${esc(entry.ticket_id)}</a>`).join(" · ");
  const prereq = (skill.prerequisites || []).length ? `<div class="skill-prereq"><b>Prérequis :</b> ${(skill.prerequisites || []).map((capability) => `<span class="cap">${esc(capability)}</span>`).join(" ")}</div>` : "";
  const missing = (skill.missing_prerequisites || []).length ? `<div class="skill-prereq skill-prereq-missing"><b>Manquant(s) :</b> ${(skill.missing_prerequisites || []).map((capability) => `<span class="cap">${esc(capability)}</span>`).join(" ")}</div>` : "";
  return `<details class="skill-node st-${esc(skill.state)}">
    <summary><i class="state-dot st-${esc(skill.state)}"></i><span class="skill-node-title">${esc(skill.title)}</span><span class="skill-state-badge">${esc(skill.state_label)}</span></summary>
    <div class="skill-body">
      <p>${esc(skill.reason)}</p>
      <div class="skill-stats">
        <span class="skill-stat"><b>${esc(skill.successes)}</b>/${esc(skill.thresholds.min_successes)} réussite(s)</span>
        <span class="skill-stat"><b>${esc(skill.distinct_requests)}</b>/${esc(skill.thresholds.min_distinct_requests)} demande(s) distincte(s)</span>
        <span class="skill-stat">fiabilité <b>${esc(teamPct(skill.reliability))}</b> · seuil ${esc(teamPct(skill.thresholds.min_reliability))}</span>
        <span class="skill-stat"><b>${esc(skill.attempts)}</b> essai(s) observé(s)</span>
      </div>
      ${prereq}${missing}
      ${evidence ? `<div class="skill-evidence"><b>Preuves réussies :</b> ${evidence}</div>` : ""}
      ${skill.state === "maitrisee" && !prereq ? `<div class="skill-note">Aucun prérequis déclaré : la maîtrise repose sur les seuils de preuves ci-dessus.</div>` : ""}
      <div class="skill-note">${esc(skill.declared ? "Capacité déclarée dans la fiche." : "Capacité observée dans des tâches attribuées.")} ${skill.gap ? "Manque déclaré." : ""}</div>
    </div>
  </details>`;
}

const TEAM_MIS = { sort: "last_at", dir: -1, status: "tous", wins: false, agent: null };
const TEAM_MIS_COLUMNS = [
  ["last_at", "Dernière activité"], ["title", "Mission"], ["status", "Statut"],
  ["tasks_succeeded_validated", "Tâches réussies / demandées"], ["xp", "XP gagnés"],
];

function teamMissionRows(agent) {
  let rows = (agent.participations || []).slice();
  if (TEAM_MIS.status !== "tous") rows = rows.filter((mission) => mission.status === TEAM_MIS.status);
  if (TEAM_MIS.wins) rows = rows.filter((mission) => Number(mission.tasks_succeeded_validated || 0) > 0);
  const key = TEAM_MIS.sort, dir = TEAM_MIS.dir;
  const value = (mission) => (key === "title" || key === "status" || key === "last_at") ? String(mission[key] || "") : Number(mission[key] || 0);
  // tri stable : à égalité on garde l'ordre d'origine (dernière activité décroissante)
  return rows.map((mission, index) => [mission, index]).sort((a, b) => {
    const x = value(a[0]), y = value(b[0]);
    if (x < y) return -dir;
    if (x > y) return dir;
    return a[1] - b[1];
  }).map((pair) => pair[0]);
}

function teamMissionBodyHtml(agent) {
  const rows = teamMissionRows(agent);
  if (!rows.length) return `<tr><td colspan="5" class="empty">Aucune mission ne correspond à ce filtre.</td></tr>`;
  return rows.map((mission) => {
    const unvalidated = Number(mission.tasks_unvalidated || 0);
    const tasksTip = unvalidated > 0
      ? `${unvalidated} tâche(s) réussie(s) mais non validée(s) : non comptée(s)`
      : `${mission.tasks_succeeded_validated || 0} tâche(s) réussie(s) et validée(s) sur ${mission.tasks_requested || 0} demandée(s)`;
    const pill = mission.status === "succeeded" ? '<span class="pill s-succeeded">réussie</span>'
      : mission.status === "failed" ? '<span class="pill s-failed">non réussie</span>'
      : `<span class="pill">${esc(mission.status_label)}</span>`;
    return `<tr>
      <td class="small muted">${esc(when(mission.last_at))}</td>
      <td><a href="#/tickets/${encodeURIComponent(mission.ticket_id)}"><b>${esc(mission.title)}</b></a><div class="small muted">${esc(mission.ticket_id)}</div></td>
      <td>${pill}</td>
      <td title="${esc(tasksTip)}"><b>${esc(mission.tasks_succeeded_validated || 0)}</b>/${esc(mission.tasks_requested || 0)}</td>
      <td><b>${esc(mission.xp)}</b> XP</td>
    </tr>`;
  }).join("");
}

function teamMissionControlsHtml(agent) {
  const labels = {};
  (agent.participations || []).forEach((mission) => { labels[mission.status] = mission.status === "succeeded" ? "réussie" : mission.status === "failed" ? "non réussie" : mission.status_label; });
  const options = [["tous", "Tous les statuts"]].concat(Object.entries(labels)).map(([key, label]) => `<option value="${esc(key)}"${TEAM_MIS.status === key ? " selected" : ""}>${esc(label)}</option>`).join("");
  return `<div class="team-mis-controls">
    <label class="small">Statut <select data-mis-status>${options}</select></label>
    <label class="small"><input type="checkbox" data-mis-wins${TEAM_MIS.wins ? " checked" : ""}> seulement les missions où il a réussi des tâches</label>
    <button type="button" class="ghost small" data-mis-best>Missions qui rapportent (XP ↓)</button>
    <button type="button" class="ghost small" data-mis-reset>Réinitialiser</button>
  </div>`;
}

function teamMissionHeadHtml() {
  return `<tr>${TEAM_MIS_COLUMNS.map(([key, label]) => {
    const active = TEAM_MIS.sort === key;
    const arrow = active ? (TEAM_MIS.dir > 0 ? " ▲" : " ▼") : "";
    return `<th data-mis-sort="${key}" tabindex="0" role="button" aria-sort="${active ? (TEAM_MIS.dir > 0 ? "ascending" : "descending") : "none"}" title="Trier par ${esc(label)}">${esc(label)}${arrow}</th>`;
  }).join("")}</tr>`;
}

function teamMissionsHtml(agent) {
  const rows = (agent.participations || []);
  const totals = agent.participation_totals || {};
  if (TEAM_MIS.agent !== agent.agent_id) Object.assign(TEAM_MIS, { sort: "last_at", dir: -1, status: "tous", wins: false, agent: agent.agent_id });
  TEAM_MIS.data = agent;
  if (!rows.length) return `<section class="card"><h2>Missions auxquelles l’agent a participé</h2><div class="empty">Aucune tâche de cet agent n’est rattachée à une mission pour l’instant.</div></section>`;
  const orphan = Number(totals.tasks_without_mission || 0);
  const note = `${esc(totals.tasks_validated_listed || 0)} tâche(s) validée(s) dans ces missions` + (orphan ? ` + ${esc(totals.tasks_validated_without_mission || 0)} sans mission rattachée (${orphan} tâche(s))` : "") + " = tâches validées du niveau.";
  return `<section class="card" id="team-missions-section"><div class="team-card-head"><div><span class="team-kicker">Histoire mesurée</span><h2>Missions auxquelles l’agent a participé</h2></div><span class="team-rule-tag" data-mis-count>${teamMissionRows(agent).length} / ${rows.length}</span></div>
    ${teamMissionControlsHtml(agent)}
    <div class="team-table-wrap"><table class="team-missions-table"><thead data-mis-head>${teamMissionHeadHtml()}</thead><tbody data-mis-body>${teamMissionBodyHtml(agent)}</tbody></table></div>
    <p class="small off">${note} Cliquez sur un en-tête pour trier.</p></section>`;
}

function teamMissionRefresh() {
  const agent = TEAM_MIS.data;
  const section = document.getElementById("team-missions-section");
  if (!agent || !section) return;
  section.querySelector("[data-mis-head]").innerHTML = teamMissionHeadHtml();
  section.querySelector("[data-mis-body]").innerHTML = teamMissionBodyHtml(agent);
  section.querySelector("[data-mis-count]").textContent = `${teamMissionRows(agent).length} / ${(agent.participations || []).length}`;
  const wins = section.querySelector("[data-mis-wins]"); if (wins) wins.checked = TEAM_MIS.wins;
  const status = section.querySelector("[data-mis-status]"); if (status) status.value = TEAM_MIS.status;
}

document.addEventListener("click", (event) => {
  const head = event.target.closest && event.target.closest("[data-mis-sort]");
  if (head) {
    const key = head.dataset.misSort;
    if (TEAM_MIS.sort === key) TEAM_MIS.dir = -TEAM_MIS.dir; else { TEAM_MIS.sort = key; TEAM_MIS.dir = (key === "title" || key === "status") ? 1 : -1; }
    teamMissionRefresh(); return;
  }
  if (event.target.closest && event.target.closest("[data-mis-best]")) { Object.assign(TEAM_MIS, { sort: "xp", dir: -1, wins: true, status: "tous" }); teamMissionRefresh(); return; }
  if (event.target.closest && event.target.closest("[data-mis-reset]")) { Object.assign(TEAM_MIS, { sort: "last_at", dir: -1, wins: false, status: "tous" }); teamMissionRefresh(); }
});
document.addEventListener("change", (event) => {
  if (event.target.matches && event.target.matches("[data-mis-wins]")) { TEAM_MIS.wins = event.target.checked; teamMissionRefresh(); }
  if (event.target.matches && event.target.matches("[data-mis-status]")) { TEAM_MIS.status = event.target.value; teamMissionRefresh(); }
});
document.addEventListener("keydown", (event) => {
  if ((event.key === "Enter" || event.key === " ") && event.target.matches && event.target.matches("[data-mis-sort]")) { event.preventDefault(); event.target.click(); }
});

function teamLevelHtml(agent, next) {
  const requirements = next ? (next.requirements || []).map((requirement) => {
    const value = requirement.value;
    const threshold = requirement.threshold;
    const missing = requirement.met ? "" : ` · manque ${esc(requirement.missing ?? "")}`;
    return `<div class="team-req${requirement.met ? " met" : ""}"><span>${esc(requirement.label)}</span><span>${esc(value)} / ${esc(threshold)}${missing}</span></div>`;
  }).join("") : "";
  const missing = next ? (next.requirements || []).filter((requirement) => !requirement.met).map((requirement) => `${requirement.label} (manque ${requirement.missing})`).join(" · ") : "";
  const basis = (agent.level.basis || []).map((item) => `<span>${esc(item.label)} : <b>${esc(item.kind === "ratio" ? teamPct(item.value) : item.value)}</b></span>`).join(" · ");
  const allEntries = agent.xp_ledger || [];
  const counted = allEntries.filter((entry) => entry.counted || Number(entry.xp) > 0).sort((x, y) => Number(y.xp) - Number(x.xp));
  const uncounted = allEntries.filter((entry) => !(entry.counted || Number(entry.xp) > 0));
  const entryHtml = (entry) => `<div class="team-xp-entry"><div class="spread"><span>${esc(entry.title)}</span><b>${esc(entry.xp)} XP</b></div><div class="small muted">${esc(when(entry.recorded_at))} · ${entry.success ? "réussie" : "non réussie"} · ${esc(entry.criteria_satisfied)}/${esc(entry.criteria_total)} critère(s) · complexité ${esc(entry.complexity)} (estimée)${entry.counted ? "" : ` · ${esc(entry.reason || "non comptée")}`}</div><ul>${(entry.terms || []).map((term) => `<li>${esc(term.label)} : ${esc(term.points)} XP — <span class="muted">${esc(term.fact)}</span></li>`).join("")}</ul></div>`;
  const ledger = counted.map(entryHtml).join("") || `<div class="empty">Aucune tâche validée : aucun XP pour l’instant.</div>`;
  const ledgerTitle = `Détail de l’XP — ${counted.length} tâche(s) validée(s) = ${esc(agent.xp)} XP, sur ${allEntries.length} examinée(s)`;
  const ledgerRest = uncounted.length ? `<details class="team-fold"><summary>${uncounted.length} tâche(s) examinée(s) mais non comptées (0 XP)</summary><div class="team-xp-ledger">${uncounted.slice().reverse().map(entryHtml).join("")}</div></details>` : "";
  return `<section class="card team-level-card">
    <div class="team-level-top"><div><span class="team-kicker">Progression</span><div class="team-level-title"><b>${esc(agent.level.number)}</b><span>${esc(agent.level.label)}</span></div></div><div class="team-xp"><b>${esc(agent.xp)}</b><span>XP cumulée</span></div></div>
    ${next ? `<div class="team-level-next"><div class="spread"><span class="small muted">Prochain palier : ${esc(next.label)}</span><b class="small">${esc(next.percent)} %</b></div><div class="bar" role="progressbar" aria-label="${esc("Progression vers " + next.label)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${esc(next.percent)}"><i style="width:${esc(next.percent)}%"></i></div><div class="team-reqs">${requirements}</div>${missing ? `<div class="small muted">Il manque : ${esc(missing)}</div>` : ""}</div>` : `<div class="team-level-next"><b>Palier maximal atteint.</b><p class="small muted">Le niveau reste justifié par les faits observés ci-dessous.</p></div>`}
    <details class="team-fold"><summary>Pourquoi ce niveau ?</summary><p class="small">${esc(agent.level.note)}</p><div class="small team-basis">${basis}</div></details>
    <details class="team-fold"><summary>${ledgerTitle}</summary><div class="team-xp-ledger">${ledger}</div>${ledgerRest}</details>
  </section>`;
}

function teamAdvisorHtml(agent, data) {
  const advisor = agent.advisor || { programs: [], summary: "" };
  const programs = (advisor.programs || []).map((program) => {
    const mission = program.mission;
    const quest = program.quest;
    const canOpen = Boolean(mission?.available && quest && quest.capability);
    const current = program.current ? `<div class="small muted">État : ${esc(program.current.state.replace(/_/g, " "))} · ${esc(program.current.successes)} réussite(s), ${esc(program.current.distinct_requests)} demande(s), fiabilité ${esc(teamPct(program.current.reliability))}</div>` : "";
    const mentor = mission?.mentor ? `<div class="small">Mentor possible : <a href="#/agents/${encodeURIComponent(mission.mentor.agent_id)}">${esc(mission.mentor.agent_name ? `${mission.mentor.agent_name}${mission.mentor.agent_role ? ` — ${mission.mentor.agent_role}` : ""}` : mission.mentor.name)}</a> — ${esc(mission.mentor.why)}</div>` : "";
    const questRule = program.validation ? `<div class="small muted">Validation : ${esc(program.validation.min_successes)} réussite(s) sur ${esc(program.validation.min_distinct_requests)} demande(s) distincte(s), fiabilité ≥ ${esc(teamPct(program.validation.min_reliability))}.</div>` : "";
    return `<div class="team-program">
      <div class="team-program-head"><span class="program-kind">${esc(TEAM_PROGRAM_KIND[program.kind] || program.kind)}</span>${program.priority === 0 ? '<span class="program-priority">priorité</span>' : ""}</div>
      <h3>${esc(program.title)}</h3>
      <p class="small">${esc(program.why)}</p>
      ${current}
      ${mission ? `<div class="team-program-mission"><div class="small">${esc(mission.text)}</div><div class="small off">${esc(mission.availability)}</div>${mentor}</div>` : ""}
      ${questRule}
      ${window.UX && window.UX.howtoHtml ? window.UX.howtoHtml(program.howto, { open: false }) : ""}
      ${quest ? `<div class="team-program-actions"><button type="button" class="ghost small" data-team-quest-open="${esc(quest.capability)}" data-team-quest-title="${esc(quest.title)}"${canOpen ? "" : " disabled"}>Ouvrir une mission</button>${mission && !mission.available ? '<span class="small off">À couvrir avant de lancer la mission</span>' : ""}</div>` : ""}
    </div>`;
  }).join("");
  return `<section class="card team-advisor">
    <div class="team-card-head"><div><span class="team-kicker">Conseiller de développement</span><h2>Programme de l’agent</h2></div><span class="team-rule-tag">déterministe</span></div>
    <p class="small muted">${esc(advisor.summary || "Aucune recommandation disponible.")}</p>
    ${programs || '<div class="empty">Aucune action prioritaire pour l’instant.</div>'}
    ${teamQuestsHtml(agent)}
  </section>`;
}

function teamQuestsHtml(agent) {
  const quests = agent.quests || [];
  if (!quests.length) return `<div class="team-quests-empty small off">Aucune mission ouverte pour cet agent. Une mission suit uniquement les nouvelles preuves enregistrées après son ouverture.</div>`;
  return `<div class="team-quests"><h3>Missions de progression</h3>${quests.map((quest) => {
    const progress = quest.progress || {};
    const action = quest.status === "en_cours" ? `<button type="button" class="ghost small" data-team-quest-action="abandon" data-team-quest-id="${esc(quest.id)}">Abandonner</button>` : quest.status === "abandonnee" ? `<button type="button" class="ghost small" data-team-quest-action="reopen" data-team-quest-id="${esc(quest.id)}">Rouvrir</button>` : "";
    return `<div class="team-quest status-${esc(quest.status)}">
      <div class="spread"><b>${esc(quest.title)}</b><span class="team-rule-tag">${esc(quest.status_label)}</span></div>
      <div class="small muted">${esc(quest.capability_title || "")} · ${esc(quest.progress?.reason || "")}</div>
      <div class="bar" role="progressbar" aria-label="${esc("Progression de la mission " + quest.title)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${esc(progress.percent || 0)}"><i style="width:${esc(progress.percent || 0)}%"></i></div>
      <div class="small">${esc(progress.successes || 0)}/${esc(progress.targets?.successes || 0)} réussite(s) · ${esc(progress.distinct_requests || 0)}/${esc(progress.targets?.distinct_requests || 0)} demande(s) distincte(s) · fiabilité ${esc(teamPct(progress.reliability || 0))}</div>
      ${window.UX && window.UX.howtoHtml ? window.UX.howtoHtml(quest.howto, { open: quest.status === "en_cours" }) : ""}
      ${action ? `<div class="team-program-actions">${action}</div>` : ""}
    </div>`;
  }).join("")}</div>`;
}

function teamStrengthsHtml(agent) {
  const strengths = (agent.strengths || []).map((item) => `<li><b>${esc(item.label)}</b><span>${esc(item.why)}</span></li>`).join("");
  const weaknesses = (agent.weaknesses || []).map((item) => `<li><b>${esc(item.label)}</b><span>${esc(item.why)}</span></li>`).join("");
  const gaps = (agent.gaps || []);
  return `<section class="card team-signals">
    <div class="team-card-head"><div><span class="team-kicker">Lecture de la fiche</span><h2>Forces et axes de progression</h2></div></div>
    <div class="team-signal-cols">
      <div><h3>Points forts prouvés</h3>${strengths ? `<ul class="team-signal-list">${strengths}</ul>` : '<div class="empty">Aucune maîtrise prouvée pour l’instant.</div>'}</div>
      <div><h3>À développer</h3>${weaknesses ? `<ul class="team-signal-list">${weaknesses}</ul>` : '<div class="empty">Aucun axe prioritaire détecté.</div>'}</div>
    </div>
    ${gaps.length ? `<details class="team-fold"><summary>Manques déclarés dans la fiche (${gaps.length})</summary><div class="team-gap-list">${gaps.slice(0, 40).map((gap) => `<span>${esc(gap)}</span>`).join("")}${gaps.length > 40 ? `<span class="muted">… et ${gaps.length - 40} autre(s)</span>` : ""}</div></details>` : ""}
  </section>`;
}

function teamAgentRelationsHtml(agent, data) {
  const relations = data.relations || [];
  if (!relations.length) return `<section class="card"><div class="team-card-head"><div><span class="team-kicker">Relations</span><h2>Collaborations</h2></div></div><div class="empty">Aucune mission commune ou complémentarité de maîtrise avec un autre agent pour l’instant.</div></section>`;
  return `<section class="card"><div class="team-card-head"><div><span class="team-kicker">Relations</span><h2>Collaborations</h2></div><span class="team-rule-tag">${relations.length}</span></div>
    ${relations.map((relation) => {
      const other = relation.a === agent.agent_id ? relation.b : relation.a;
      const otherName = relation.a === agent.agent_id ? relation.b_name : relation.a_name;
      return `<a class="team-agent-rel" href="${esc(hashOf("/agents", { onglet: "relations", a: agent.agent_id, b: other }))}"><span><b>${esc(otherName)}</b><small>${esc(relation.shared_count)} mission(s) commune(s) · ${esc(relation.types_labels.join(" · "))}</small></span><span class="muted">→</span></a>`;
    }).join("")}
    <p class="small off">Ouvrez l’onglet Relations du quartier général pour examiner les missions partagées.</p>
  </section>`;
}

const TEAM_KIND_LABELS = { lesson: "Précaution (échec observé)", observed: "Méthode observée (réussite)", method: "Méthode" };
const TEAM_PROFILE = { edit: false };

function teamMethodKind(method) {
  const id = String(method.method_id || "");
  return id.startsWith("lesson-") ? "lesson" : id.startsWith("observed-") ? "observed" : "method";
}

function teamStatusHelpHtml(help) {
  const entries = Object.entries(help || {});
  if (!entries.length) return "";
  return `<details class="team-fold"><summary>Que veut dire « hypothèse », « expérimentée »… ?</summary>${entries.map(([key, item]) => `<p class="small"><b>${esc(item.label)}</b> — ${esc(item.help)}</p>`).join("")}</details>`;
}

function teamMethodsTableHtml(d) {
  const help = d.method_status_help || {};
  const methods = (d.profile?.methods || []).slice().sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")));
  if (!methods.length) return `<div class="empty">Aucune entrée sur cette fiche.</div>`;
  const edit = TEAM_PROFILE.edit;
  const rows = methods.map((method) => {
    const kind = teamMethodKind(method);
    const status = String(method.status || "hypothesis");
    const origin = method.source_ticket_id ? `<a href="#/tickets/${encodeURIComponent(method.source_ticket_id)}">${esc(method.source_ticket_id)}</a>` : `<span class="muted">—</span>`;
    const withdrawn = method.withdrawn;
    const action = edit ? `<td>${withdrawn
      ? `<button type="button" class="ghost small" data-method-withdraw="${esc(method.method_id)}" data-withdrawn="0">Rétablir</button>`
      : `<button type="button" class="ghost small" data-method-withdraw="${esc(method.method_id)}" data-withdrawn="1">Retirer</button>`}</td>` : "";
    const state = withdrawn ? `<span class="pill s-failed" title="Retirée le ${esc(when(withdrawn.at))} par ${esc(withdrawn.by)} : plus injectée dans le contexte de l’agent ni créditée. Rétablissable.">retirée</span> ` : "";
    return `<tr class="${withdrawn ? "team-entry-withdrawn" : ""}">
      <td class="small">${esc(TEAM_KIND_LABELS[kind])}</td>
      <td><b>${esc(method.title || method.method_id)}</b><div class="small muted">${esc(String(method.summary || "").slice(0, 280))}</div></td>
      <td>${state}<span title="${esc((help[status] || {}).help || "")}">${agentStatusPill(status)}</span></td>
      <td class="small muted">${esc(when(method.created_at))}</td>
      <td class="small">${origin}</td>
      <td class="small muted">${(method.evidence || []).length}</td>
      ${action}
    </tr>`;
  }).join("");
  return `<div class="team-table-wrap"><table class="team-entries-table"><thead><tr><th>Type</th><th>Texte</th><th>Statut</th><th>Date</th><th>Origine (mission)</th><th>Preuves</th>${edit ? "<th>Action</th>" : ""}</tr></thead><tbody>${rows}</tbody></table></div>`;
}

function teamProfileHtml(d) {
  const profile = d.profile;
  const help = d.method_status_help || {};
  const history = (d.history || []).slice().reverse().map((revision) => `<tr><td>v${esc(revision.revision)}</td><td><span title="${esc((help[revision.status] || {}).help || "")}">${agentStatusPill(revision.status)}</span></td><td>${esc(revision.change?.kind || "")}</td><td>${esc(revision.change?.summary || "")}</td><td class="small muted">${agentDate(revision.updated_at)}</td></tr>`).join("");
  const progression = d.progression || {};
  const prog = progression.from_revision ? `<div class="card team-profile-progress"><h3>Progression depuis la fiche initiale</h3><div class="small">v${esc(progression.from_revision)} → v${esc(progression.to_revision)} · méthodes ${esc(progression.initial_method_count)} → ${esc(progression.current_method_count)} · missions ${esc(progression.initial_missions)} → ${esc(progression.current_missions)} (${esc(progression.successful_missions || 0)} réussie(s)) · manques ${esc(progression.gaps_initial)} → ${esc(progression.gaps_current)}</div><p class="small muted">Ce sont les entrées ajoutées depuis la première version (tableau ci-dessus), pas des points d’XP.</p></div>` : "";
  const methods = profile ? teamMethodsTableHtml(d) : `<div class="empty">Fiche de méthode indisponible.</div>`;
  const editNote = TEAM_PROFILE.edit ? `<p class="small muted">Mode édition : « Retirer » écarte l’entrée (elle n’est plus injectée dans le contexte de l’agent ni créditée) et crée une nouvelle révision « retirée » ; « Rétablir » l’annule. Rien n’est effacé de l’historique.</p>` : "";
  return `<section class="card team-profile-methods"><div class="team-card-head"><div><span class="team-kicker">Ce qui a été ajouté à la fiche</span><h2>Méthodes, précautions et leçons</h2></div><div class="row"><span class="team-rule-tag">${(d.profile?.methods || []).length}</span><button type="button" class="ghost small" data-profile-edit aria-pressed="${TEAM_PROFILE.edit}">${TEAM_PROFILE.edit ? "Terminer l’édition" : "Éditer"}</button></div></div>
      <p class="small muted">Une entrée n’est validée que par des missions réussies, attribuées et indépendantes. Une « hypothèse » est une entrée proposée mais pas encore confirmée par une réussite. Stockage : <code>agent_profiles/${esc(profile?.agent_id || "")}/vNNNN.json</code> (une révision par changement).</p>
      ${teamStatusHelpHtml(help)}
      ${editNote}
      ${methods}
      ${prog}
    </section>
    <section class="card team-profile-history"><div class="team-card-head"><div><span class="team-kicker">Traçabilité</span><h2>Historique des révisions</h2></div><span class="team-rule-tag">${(d.history || []).length}</span></div>
      <div class="team-table-wrap"><table><thead><tr><th>Révision</th><th>Statut</th><th>Type</th><th>Changement</th><th>Date</th></tr></thead><tbody>${history || '<tr><td colspan="5" class="empty">Aucune révision.</td></tr>'}</tbody></table></div>
    </section>`;
}

document.addEventListener("click", async (event) => {
  const toggle = event.target.closest && event.target.closest("[data-profile-edit]");
  if (toggle) { TEAM_PROFILE.edit = !TEAM_PROFILE.edit; await render(); return; }
  const button = event.target.closest && event.target.closest("[data-method-withdraw]");
  if (!button) return;
  const agentId = TEAM_MIS.agent;
  if (!agentId) return;
  button.disabled = true;
  try {
    const withdrawn = button.dataset.withdrawn === "1";
    await api(`/api/agent-profiles/${encodeURIComponent(agentId)}/methods/${encodeURIComponent(button.dataset.methodWithdraw)}/withdraw`, { withdrawn, by: "the owner" });
    toast(withdrawn ? "Entrée retirée (réversible : bouton Rétablir)." : "Entrée rétablie.");
    await render();
  } catch (error) { if (!isStale(error)) { toast(String(error.message || error)); button.disabled = false; } }
});

function teamImportHtml(agent, data) {
  const result = TEAM.importAgent === agent.agent_id ? TEAM.importResult : null;
  const skipped = result?.skipped?.length ? `<ul>${result.skipped.map((item) => `<li>${esc(item.title || "Sans titre")} — ${esc(item.reason)}</li>`).join("")}</ul>` : "";
  return `<details class="card team-import"${result ? " open" : ""}>
    <summary><span><span class="team-kicker">Consultation externe</span><b>Exporter la fiche ou réintégrer des missions proposées par une IA</b></span><span class="team-rule-tag">JSON structuré</span></summary>
    <div class="team-import-body">
      <p class="small muted">« Copier pour une IA » produit un dossier structuré avec l’identité, les compétences, les résultats, l’historique, les difficultés, les objectifs et les capacités disponibles. Collez la réponse JSON de l’IA ci-dessous : chaque mission est validée contre la fiche et les seuils avant d’être créée.</p>
      <p class="small">Le format attendu est <code>{"quetes":[{"title":"…","capability":"software.test","target_successes":2,"target_distinct_requests":2,"min_reliability":0.67}]}</code>. Une capacité inconnue ou verrouillée est refusée, une cible trop basse est relevée au seuil de validation.</p>
      <textarea id="team-import-json" rows="7" spellcheck="false" placeholder='{"quetes":[{"title":"Valider sur un nouveau cas","capability":"software.test"}]}' aria-label="Réponse JSON de l’IA externe"></textarea>
      <div class="row"><button type="button" class="primary small" id="team-import-btn">Importer les missions</button><span class="small off">Rien n’est créé sans votre clic.</span></div>
      ${result ? `<div class="team-import-result"><b>${esc(result.created?.length || 0)} mission(s) créée(s)</b>${skipped ? `<span>${esc(result.skipped?.length || 0)} proposition(s) ignorée(s) :</span>${skipped}` : ""}</div>` : ""}
    </div>
  </details>`;
}

function teamWireAgentEvents(d) {
  const agentId = d.agent.agent_id;
  bindTeamRefresh();
  document.getElementById("team-specialize")?.addEventListener("click", async () => {
    const agent = d.agent;
    const specialties = prompt("Spécialités séparées par des virgules", (agent.specialties || []).join(", "));
    if (specialties === null) return;
    const caps = prompt("Capacités requises séparées par des virgules", (agent.required_capabilities || []).join(", "));
    if (caps === null) return;
    try {
      await api(`/api/agent-profiles/${encodeURIComponent(agentId)}/specialize`, {
        specialties: specialties.split(",").map((x) => x.trim()).filter(Boolean),
        required_capabilities: caps.split(",").map((x) => x.trim()).filter(Boolean), by: "dashboard",
      });
      toast("Spécialisation enregistrée.");
      await render();
    } catch (error) { if (!isStale(error)) toast(String(error.message || error)); }
  });
  document.querySelectorAll("[data-team-export]").forEach((button) => button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const exported = await fetch(`/api/equipe/export/${encodeURIComponent(agentId)}`).then(async (response) => {
        const payload = await response.json(); if (!response.ok) throw new Error(payload.error || response.statusText); return payload;
      });
      const blob = new Blob([JSON.stringify(exported, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob), link = document.createElement("a");
      link.href = url; link.download = `usine-${agentId}-fiche.json`; document.body.appendChild(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast("Fiche exportée en JSON.");
    } catch (error) { toast(String(error.message || error)); } finally { button.disabled = false; }
  }));
  document.querySelectorAll("[data-team-copy]").forEach((button) => button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const exported = await fetch(`/api/equipe/export/${encodeURIComponent(agentId)}`).then(async (response) => {
        const payload = await response.json(); if (!response.ok) throw new Error(payload.error || response.statusText); return payload;
      });
      const text = [
        exported.external_ai_request.instruction,
        "",
        "RÈGLES DE VALIDATION : " + JSON.stringify(exported.external_ai_request.rules),
        "CAPACITÉS DISPONIBLES : " + JSON.stringify(exported.external_ai_request.available_capabilities),
        "",
        "FICHE DE L’AGENT :",
        JSON.stringify(exported.agent, null, 2),
      ].join("\n");
      let copied = false;
      try { await navigator.clipboard.writeText(text); copied = true; } catch (_) { /* fallback ci-dessous */ }
      if (!copied) {
        const area = document.createElement("textarea"); area.value = text; area.style.position = "fixed"; area.style.opacity = "0";
        document.body.appendChild(area); area.select(); copied = document.execCommand("copy"); area.remove();
      }
      toast(copied ? "Dossier copié : collez-le dans l’IA de votre choix." : "Copie impossible : utilisez le téléchargement JSON.");
    } catch (error) { toast(String(error.message || error)); } finally { button.disabled = false; }
  }));
  document.querySelectorAll("[data-team-quest-open]").forEach((button) => button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await api("/api/equipe/quetes", { agent_id: agentId, capability: button.dataset.teamQuestOpen, title: button.dataset.teamQuestTitle || "" });
      toast("Mission ouverte : seules les nouvelles preuves la feront progresser.");
      await render();
    } catch (error) { if (!isStale(error)) { toast(String(error.message || error)); button.disabled = false; } }
  }));
  document.querySelectorAll("[data-team-quest-action]").forEach((button) => button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await api(`/api/equipe/quetes/${encodeURIComponent(button.dataset.teamQuestId)}`, { action: button.dataset.teamQuestAction });
      toast(button.dataset.teamQuestAction === "abandon" ? "Mission abandonnée : son historique est conservé." : "Mission rouverte.");
      await render();
    } catch (error) { if (!isStale(error)) { toast(String(error.message || error)); button.disabled = false; } }
  }));
  document.getElementById("team-import-btn")?.addEventListener("click", async (event) => {
    const button = event.currentTarget, area = document.getElementById("team-import-json"), raw = area?.value?.trim() || "";
    if (!raw) { toast("Collez d’abord la réponse JSON de l’IA."); return; }
    let payload;
    try { payload = JSON.parse(raw); } catch (error) { toast("JSON invalide : " + error.message); return; }
    button.disabled = true;
    try {
      const result = await api("/api/equipe/quetes/import", { agent_id: agentId, payload });
      TEAM.importAgent = agentId;
      TEAM.importResult = result;
      toast(`${result.created?.length || 0} mission(s) importée(s).`);
      await render();
    } catch (error) { if (!isStale(error)) { toast(String(error.message || error)); button.disabled = false; } }
  });
}

async function teamAgentView(agentId) {
  const main = $("#main");
  let data;
  try { data = await api(`/api/equipe/agents/${encodeURIComponent(agentId)}`); } catch (error) {
    if (isStale(error)) throw error;
    main.innerHTML = `<p><a href="#/agents?tab=equipe">← Retour au quartier général</a></p><h1>Agent introuvable</h1><div class="card empty">Cette fiche n’existe pas ou n’est plus lisible.</div>`;
    return;
  }
  if (TEAM.importAgent !== agentId) { TEAM.importAgent = ""; TEAM.importResult = null; }
  TEAM.data = data;
  main.innerHTML = teamAgentPageHtml(data);
  teamWireAgentEvents(data);
}

async function teamCreateAgentFlow() {
  const agentId = prompt("Identifiant de l’agent (a-z0-9_-)"); if (!agentId) return;
  const title = prompt("Titre du métier"); if (!title) return;
  const mandate = prompt("Mandat de l’agent"); if (!mandate) return;
  const profession = prompt("Identifiant de profession", agentId) || agentId;
  const specialties = prompt("Spécialités séparées par des virgules", "") || "";
  const caps = prompt("Capacités requises séparées par des virgules", "") || "";
  try {
    await api("/api/agent-profiles", {
      agent_id: agentId.trim(), title: title.trim(), mandate: mandate.trim(), profession_id: profession.trim(),
      specialties: specialties.split(",").map((x) => x.trim()).filter(Boolean),
      required_capabilities: caps.split(",").map((x) => x.trim()).filter(Boolean),
    });
    toast("Agent recruté : sa progression commencera avec ses premières preuves.");
    await render();
  } catch (error) { if (!isStale(error)) toast(String(error.message || error)); }
}

function wireTeamOverview(data, tab) {
  bindTeamRefresh();
  document.querySelectorAll("[data-team-filter]").forEach((button) => button.addEventListener("click", () => {
    TEAM.filter = button.dataset.teamFilter;
    paintTeamGrid();
  }));
  document.querySelectorAll("[data-team-new]").forEach((button) => button.addEventListener("click", () => { void teamCreateAgentFlow(); }));
  if (tab === "relations") wireTeamRelations();
}

async function teamOverview(tab) {
  tab = tab === "relations" ? "relations" : "equipe";
  const data = await api("/api/equipe");
  TEAM.data = data; TEAM.selected = []; TEAM.relation = null; TEAM.reltype = "tous";
  const main = $("#main");
  main.innerHTML = `<div class="team-page-head"><div><span class="team-kicker">Agents de l’Usine</span><h1>Quartier général</h1></div><button type="button" class="ghost small" data-team-refresh>Actualiser</button></div>${teamTabs(tab)}
    <p class="team-lede">L’équipe reste un outil de production : chaque niveau, chaque compétence et chaque relation est relu depuis les fiches, les missions et les résultats réels de l’Usine. Aucune activité n’est simulée.</p>
    ${tab === "relations" ? `<div id="team-relations-body">${teamRelationsInner(data)}</div>` : teamEquipeBody(data)}`;
  wireTeamOverview(data, tab);
  if (tab === "relations" && state.params.a && state.params.b && state.params.a !== state.params.b
      && data.agents.some((agent) => agent.agent_id === state.params.a) && data.agents.some((agent) => agent.agent_id === state.params.b)) {
    teamChooseRelation(state.params.a, state.params.b);
  }
}

function bindTeamRefresh() {
  document.querySelectorAll("[data-team-refresh]").forEach((button) => button.addEventListener("click", () => { void render(); }));
}

// --- intégration dans l'espace Agents de la coque studio -----------------
// L'onglet Équipe et l'onglet Relations sont rendus par ux.js ; ce module ne possède
// que leur contenu et la fiche individuelle. Aucun état de production n'est recopié ici.
let teamLastPanel = "";
function teamHqHtml(data) {
  teamLastPanel = "equipe";
  TEAM.data = data;
  return `<div id="team-hq-body">${teamEquipeBody(data)}</div>`;
}
function teamRelationsHtml(data) {
  if (teamLastPanel !== "relations") {
    teamLastPanel = "relations";
    TEAM.selected = [];
    TEAM.relation = null;
    TEAM.reltype = "tous";
  }
  TEAM.data = data;
  return `<div id="team-relations-body">${teamRelationsInner(data)}</div>`;
}
function wireTeamHq(data) {
  const root = document.getElementById("team-hq-body");
  if (!root || root.dataset.wired === "1") return;
  root.dataset.wired = "1";
  TEAM.data = data;
  wireTeamOverview(data, "equipe");
}
function wireTeamRelationsPanel(data) {
  const root = document.getElementById("team-relations-body");
  if (!root || root.dataset.wired === "1") return;
  root.dataset.wired = "1";
  TEAM.data = data;
  wireTeamRelations();
}
function resetTeamRelations() {
  teamLastPanel = "";
}
window.UsineEquipe = {
  hqHtml: teamHqHtml,
  relationsHtml: teamRelationsHtml,
  wireHq: wireTeamHq,
  wireRelations: wireTeamRelationsPanel,
  resetRelations: resetTeamRelations,
  agentDetail: teamAgentView,
  createAgent: teamCreateAgentFlow,
};
