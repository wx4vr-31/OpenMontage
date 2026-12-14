import { el, fmtAgo, getJSON, subscribe, thumbURL } from "/ui/lib.js";

const grid = document.getElementById("grid");
const params = new URLSearchParams(location.search);
const isStatic = params.has("static");
const search = document.getElementById("projectSearch");
const THEME_KEY = "backlot.theme";
let currentTheme = localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark";
let allProjects = [];

function setTheme(theme) {
  currentTheme = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = currentTheme;
  localStorage.setItem(THEME_KEY, currentTheme);
  const toggle = document.getElementById("themeToggle");
  toggle.setAttribute("aria-label", currentTheme === "light" ? "Koyu temaya geç" : "Açık temaya geç");
  toggle.setAttribute("aria-pressed", String(currentTheme === "light"));
  toggle.querySelector(".theme-toggle-icon").textContent = currentTheme === "light" ? "☾" : "☼";
}

setTheme(currentTheme);
document.getElementById("themeToggle").addEventListener("click", () => setTheme(currentTheme === "light" ? "dark" : "light"));

function statusOf(project) {
  const stages = project.stage_states || [];
  if (stages.some((stage) => stage.status === "failed")) return { key: "failed", label: "Hata oluştu" };
  if (project.awaiting_human) return { key: "waiting", label: "Onay bekliyor" };
  if (project.live || stages.some((stage) => stage.status === "in_progress")) return { key: "active", label: "Devam ediyor" };
  if (project.render_count > 0) return { key: "ready", label: "Video hazır" };
  if (project.has_pipeline_state) return { key: "draft", label: "Taslak" };
  return { key: "draft", label: "Yeni proje" };
}

function stageName(name) {
  return ({
    research: "Araştırma", proposal: "Plan", idea: "Fikir", script: "Senaryo",
    scene_plan: "Sahne planı", assets: "Varlıklar", edit: "Kurgu", compose: "Birleştirme", publish: "Yayın",
  })[name] || name;
}

function miniRail(states = []) {
  const rail = el("div", { class: "mini-rail", "aria-label": "Üretim aşamaları" });
  for (const stage of states) {
    const cls = stage.status === "completed" ? "d" : stage.status === "in_progress" ? "a" : stage.status === "failed" ? "f" : "";
    rail.append(el("i", { class: cls, title: `${stageName(stage.name)}: ${statusOf({ stage_states: [stage] }).label}` }));
  }
  return rail;
}

function formatDate(seconds) {
  if (!seconds) return "Tarih bilgisi yok";
  return new Intl.DateTimeFormat("tr-TR", { dateStyle: "medium" }).format(new Date(seconds * 1000));
}

async function requestProject(path, options) {
  const response = await fetch(path, { ...options, headers: { Accept: "application/json", ...(options?.body ? { "Content-Type": "application/json" } : {}), ...options?.headers } });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail?.message || body.detail || "İşlem tamamlanamadı.");
  return body;
}

async function renameProject(project) {
  const title = window.prompt("Yeni proje adını yaz", project.title || "");
  if (title == null || !title.trim() || title.trim() === project.title) return;
  try {
    await requestProject(`/api/project/${encodeURIComponent(project.project_id)}`, {
      method: "PATCH", body: JSON.stringify({ title: title.trim() }),
    });
    await render();
  } catch (error) {
    showError(error.message);
  }
}

async function archiveProject(project) {
  const accepted = window.confirm(`“${project.title}” projesi kitaplıktan kaldırılacak. Dosyaları silinmez; yerel arşive taşınır. Devam edilsin mi?`);
  if (!accepted) return;
  try {
    await requestProject(`/api/project/${encodeURIComponent(project.project_id)}`, { method: "DELETE" });
    await render();
  } catch (error) {
    showError(error.message);
  }
}

function projectCard(project) {
  const status = statusOf(project);
  const poster = el("div", { class: "lib-poster" });
  if (project.poster) {
    const image = el("img", { src: thumbURL(project.project_id, project.poster, 640), loading: "lazy", alt: `${project.title} proje önizlemesi` });
    image.addEventListener("error", () => poster.replaceChildren(placeholder()));
    poster.append(image);
  } else {
    poster.append(placeholder());
  }
  if (project.live || project.awaiting_human) {
    poster.append(el("span", { class: "lp-live" }, el("span", { class: "dot" }), status.label));
  }
  const meta = el("div", { class: "lb-meta" },
    el("span", { class: `project-state ${status.key}` }, status.label),
    el("span", { class: "project-kind" }, pipelineName(project.pipeline_type)),
  );
  const open = el("a", { class: "project-open", href: `/p/${encodeURIComponent(project.project_id)}${isStatic ? "?static=1" : ""}`, "aria-label": `${project.title} projesini aç` },
    poster,
    el("div", { class: "lib-body" },
      el("div", { class: "project-card-title-row" }, el("h3", {}, project.title || project.project_id), el("span", { class: "card-arrow", "aria-hidden": "true" }, "↗")),
      meta,
      el("div", { class: "project-card-bottom" },
        project.scene_count ? el("span", {}, `${project.scene_count} sahne`) : el("span", {}, "Ayrıntıları görüntüle"),
        el("span", { class: "when" }, fmtAgo(project.last_activity)),
      ),
      project.stage_states?.length ? miniRail(project.stage_states) : null,
    ),
  );
  const actions = el("div", { class: "project-actions", "aria-label": `${project.title} proje işlemleri` },
    el("button", { type: "button", class: "project-action", onclick: (event) => { event.preventDefault(); event.stopPropagation(); renameProject(project); } }, "Yeniden adlandır"),
    el("button", { type: "button", class: "project-action danger", onclick: (event) => { event.preventDefault(); event.stopPropagation(); archiveProject(project); } }, "Arşive taşı"),
  );
  return el("article", { class: `lib-card${project.live ? " live-card" : ""}` }, open, actions);
}

function placeholder() {
  return el("div", { class: "project-placeholder" },
    el("span", { class: "placeholder-orbit", "aria-hidden": "true" }, "✳"),
    el("span", {}, "Henüz önizleme yok"),
    el("small", {}, "Proje dosyaları korunuyor"),
  );
}

function pipelineName(value) {
  return ({ "animated-explainer": "Animasyonlu anlatım", animation: "Animasyon", cinematic: "Sinematik", "talking-head": "Konuşan sunucu" })[value] || "Video projesi";
}

function seriesCard(name, members) {
  const cover = members.find((item) => item.poster);
  const poster = el("div", { class: "lib-poster" }, cover
    ? el("img", { src: thumbURL(cover.project_id, cover.poster, 640), loading: "lazy", alt: `${name} seri önizlemesi` })
    : placeholder());
  const open = el("a", { class: "project-open", href: libURL({ series: name }), "aria-label": `${name} serisini aç` }, poster,
    el("div", { class: "lib-body" }, el("span", { class: "series-label" }, "SERİ"), el("h3", {}, name),
      el("div", { class: "project-card-bottom" }, el("span", {}, `${members.length} proje`), el("span", { class: "card-arrow" }, "↗"))));
  return el("article", { class: "lib-card series-card" }, open);
}

function group(projects) {
  const bySeries = new Map();
  const items = [];
  for (const project of projects) {
    if (!project.series) { items.push({ project }); continue; }
    if (!bySeries.has(project.series)) { bySeries.set(project.series, []); items.push({ series: project.series }); }
    bySeries.get(project.series).push(project);
  }
  return { items, bySeries };
}

function libURL(query = {}) {
  const values = new URLSearchParams(query);
  if (isStatic) values.set("static", "1");
  const text = values.toString();
  return text ? `/?${text}` : "/";
}

function renderNav(bySeries) {
  const nav = document.getElementById("nav");
  nav.replaceChildren();
  const current = params.get("series");
  if (!bySeries.size && !current) { nav.hidden = true; return; }
  nav.hidden = false;
  nav.append(el("a", { class: "nav-link", href: libURL() }, "Tüm projeler"));
  if (bySeries.size) {
    nav.append(el("a", { class: `nav-link${params.get("view") === "series" ? " on" : ""}`, href: libURL({ view: "series" }) }, `Seriler · ${bySeries.size}`));
    if (current) nav.append(el("span", { class: "nav-current" }, `Seri: ${current}`));
  }
}

function updateStats(projects) {
  document.getElementById("totalProjects").textContent = String(projects.length);
  document.getElementById("readyProjects").textContent = String(projects.filter((project) => project.render_count > 0).length);
  document.getElementById("activeProjects").textContent = String(projects.filter((project) => project.live || project.awaiting_human || project.stage_states?.some((stage) => stage.status === "in_progress")).length);
  const liveCount = projects.filter((project) => project.live).length;
  const badge = document.getElementById("liveBadge");
  badge.classList.toggle("idle", liveCount === 0);
  document.getElementById("liveText").textContent = liveCount ? `${liveCount} canlı üretim` : "Çalışma alanı hazır";
}

function showError(text) {
  const error = document.getElementById("libraryError");
  error.textContent = text;
  error.hidden = false;
}

async function render() {
  const projects = await getJSON("/api/projects");
  allProjects = Array.isArray(projects) ? projects : [];
  const { items, bySeries } = group(allProjects);
  const current = params.get("series");
  const query = search.value.trim().toLocaleLowerCase("tr-TR");
  const view = params.get("view");
  const currentMembers = current ? (bySeries.get(current) || []) : allProjects;
  const shown = currentMembers.filter((project) => !query || `${project.title} ${project.project_id}`.toLocaleLowerCase("tr-TR").includes(query));
  const shownItems = view === "series" && !current
    ? [...bySeries.keys()].filter((name) => !query || name.toLocaleLowerCase("tr-TR").includes(query)).map((series) => ({ series }))
    : current ? shown.map((project) => ({ project }))
      : items.filter((item) => item.project ? shown.includes(item.project) : !query || item.series.toLocaleLowerCase("tr-TR").includes(query));
  updateStats(allProjects);
  renderNav(bySeries);
  document.getElementById("projects-title").textContent = current ? current : view === "series" ? "Seriler" : "Projelerin";
  const readyCount = allProjects.filter((project) => project.render_count > 0).length;
  document.getElementById("page-title").innerHTML = current
    ? `Birlikte büyüyen<br><em>projelerin.</em>`
    : readyCount ? `Her fikir,<br><em>bir filme dönüşebilir.</em>` : `Her fikir,<br><em>bir filme dönüşebilir.</em>`;
  document.title = current ? `OpenMontage · ${current}` : "OpenMontage · Proje kitaplığı";
  grid.replaceChildren();
  for (const item of shownItems) {
    if (item.project) grid.append(projectCard(item.project));
    else if (item.series) grid.append(seriesCard(item.series, bySeries.get(item.series) || []));
  }
  const empty = document.getElementById("empty");
  empty.hidden = shownItems.length > 0;
  if (allProjects.length) {
    empty.querySelector("h3").textContent = query ? "Aramana uygun proje yok" : "Bu görünümde proje yok";
    empty.querySelector("p").textContent = query ? "Arama sözcüğünü değiştirip yeniden deneyebilirsin." : "Başka bir seri seç veya yeni bir video fikri oluştur.";
  }
  document.getElementById("libraryError").hidden = true;
}

search.addEventListener("input", () => render().catch((error) => showError(error.message)));
render().catch((error) => {
  showError(`Proje kitaplığı yüklenemedi: ${error.message}`);
  document.getElementById("empty").hidden = false;
});
if (!isStatic) subscribe("/api/library/events", () => render().catch((error) => showError(error.message)));
