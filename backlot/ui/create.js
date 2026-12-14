const form = document.querySelector("#topic-form");
const topic = document.querySelector("#topic");
const counter = document.querySelector("#topic-count");
const message = document.querySelector("#form-message");
const createButton = document.querySelector("#create-button");
const historyGrid = document.querySelector("#history-grid");
const historyCount = document.querySelector("#history-count");
const emptyHistory = document.querySelector("#empty-history");
const video = document.querySelector("#video-player");
const emptyPlayer = document.querySelector("#empty-player");
const downloadRow = document.querySelector("#download-row");
const mp4Download = document.querySelector("#mp4-download");
const srtDownload = document.querySelector("#srt-download");
const selectedTitle = document.querySelector("#selected-title");
const stageList = document.querySelector("#stage-list");
const durationSelect = document.querySelector("#duration");
const aspectInputs = [...document.querySelectorAll('input[name="aspect_ratio"]')];

topic.addEventListener("input", () => {
  counter.textContent = `${topic.value.length} / 400`;
});

function showMessage(text) {
  message.textContent = text;
  message.hidden = false;
}

function errorText(detail, fallback) {
  if (typeof detail === "string") return detail;
  if (detail && typeof detail.message === "string") return detail.message;
  if (Array.isArray(detail)) return detail.map((item) => item.msg || "Geçersiz bilgi").join(" ");
  return fallback;
}

function selectedAspect() {
  return aspectInputs.find((input) => input.checked)?.value || "16:9";
}

function updateFormatConstraints() {
  const square = selectedAspect() === "1:1";
  const ninety = durationSelect.querySelector('option[value="90"]');
  ninety.disabled = square;
  if (square && durationSelect.value === "90") durationSelect.value = "60";
}
aspectInputs.forEach((input) => input.addEventListener("change", updateFormatConstraints));
updateFormatConstraints();

const stageLabels = {
  research: "Kaynaklar araştırılıyor…", proposal: "Üretim planı hazırlanıyor…",
  script: "Türkçe senaryo yazılıyor…", scene_plan: "Sahne planı hazırlanıyor…",
  assets: "Ses, görseller ve müzik üretiliyor…", edit: "Altyazı ve ses karıştırılıyor…",
  compose: "MP4 oluşturulup doğrulanıyor…",
};
const visibleStages = ["research", "proposal", "script", "scene_plan", "assets", "edit", "compose"];

function updateStageProgress(stage) {
  const currentIndex = stage === "complete" ? visibleStages.length : visibleStages.indexOf(stage);
  for (const item of stageList.querySelectorAll("li[data-stage]")) {
    const index = visibleStages.indexOf(item.dataset.stage);
    const state = item.querySelector(".stage-state");
    const done = currentIndex > index;
    const active = currentIndex === index;
    item.classList.toggle("is-done", done);
    item.classList.toggle("is-active", active);
    state.textContent = done ? "Tamamlandı" : active ? "İşleniyor" : "Bekliyor";
  }
}

async function waitForGeneration(jobId) {
  let lastStage = null;
  while (true) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const response = await fetch(`/api/generations/${encodeURIComponent(jobId)}`, { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error("Üretim durumu alınamadı. Bağlantıyı kontrol edip yeniden deneyebilirsin.");
    const job = await response.json();
    updateStageProgress(job.stage);
    createButton.querySelector("span").textContent = stageLabels[job.stage] || job.message || "Üretiliyor…";
    if (job.stage !== lastStage) {
      showMessage(stageLabels[job.stage] || job.message || "Üretim sürüyor…");
      lastStage = job.stage;
    }
    if (job.status === "failed") throw new Error(job.error || "Video üretimi tamamlanamadı. Yerel araç durumunu kontrol et.");
    if (job.status === "completed") return job;
  }
}

function chooseVideo(item, card) {
  video.src = item.video_url;
  video.load();
  video.hidden = false;
  emptyPlayer.hidden = true;
  downloadRow.hidden = false;
  mp4Download.href = item.video_url;
  mp4Download.download = `${item.project_id}.mp4`;
  selectedTitle.textContent = item.title;
  if (item.subtitle_url) {
    srtDownload.href = item.subtitle_url;
    srtDownload.download = `${item.project_id}.srt`;
    srtDownload.hidden = false;
  } else {
    srtDownload.hidden = true;
  }
  for (const button of historyGrid.querySelectorAll(".history-card")) {
    button.setAttribute("aria-current", String(button === card));
  }
}

function dateLabel(timestamp) {
  return new Intl.DateTimeFormat(navigator.languages, { dateStyle: "medium" }).format(new Date(timestamp * 1000));
}

function renderHistory(items) {
  historyGrid.replaceChildren();
  historyCount.textContent = `${items.length} video`;
  emptyHistory.hidden = items.length > 0;
  for (const item of items) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "history-card";
    card.dataset.projectId = item.project_id;
    card.setAttribute("aria-current", "false");
    card.setAttribute("aria-label", `${item.title} videosunu oynat`);
    const thumb = document.createElement("span");
    thumb.className = "history-thumb";
    thumb.setAttribute("aria-hidden", "true");
    const play = document.createElement("span");
    play.className = "history-play";
    play.textContent = "▶";
    thumb.append(play);
    const title = document.createElement("span");
    title.className = "history-name";
    title.textContent = item.title;
    const meta = document.createElement("span");
    meta.className = "history-meta";
    const date = document.createElement("span");
    date.textContent = dateLabel(item.updated_at);
    const size = document.createElement("span");
    size.textContent = `${(item.size_bytes / 1024 / 1024).toFixed(1)} MB`;
    meta.append(date, size);
    card.append(thumb, title, meta);
    card.addEventListener("click", () => chooseVideo(item, card));
    historyGrid.append(card);
  }
  if (items.length) chooseVideo(items[0], historyGrid.firstElementChild);
}

async function loadHistory() {
  try {
    const response = await fetch("/api/videos", { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error("Video arşivi yüklenemedi.");
    renderHistory(await response.json());
  } catch {
    historyGrid.replaceChildren();
    showMessage("Önceki videolara şu anda ulaşılamıyor. Sayfayı yenileyip tekrar deneyebilirsin.");
  }
}

async function loadCapability() {
  const note = document.querySelector("#runtime-note");
  try {
    const response = await fetch("/api/generation-capability", { headers: { Accept: "application/json" } });
    const capability = await response.json();
    if (capability.available) {
      note.textContent = `Hazır: ${capability.script_model} · Türkçe çevrimdışı ses · özgün ücretsiz müzik · FFmpeg`;
    } else {
      note.textContent = `Üretim için yerel hazırlık eksik: ${capability.reason || "gerekli bir araç hazır değil"}`;
      createButton.disabled = true;
      showMessage(note.textContent);
    }
  } catch {
    note.textContent = "Üretim durumu şu anda alınamıyor.";
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!form.reportValidity()) return;
  createButton.disabled = true;
  createButton.querySelector("span").textContent = "Kontrol ediliyor…";
  message.hidden = true;
  updateStageProgress("research");
  try {
    const response = await fetch("/api/generations", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({
        topic: topic.value.trim(),
        title: document.querySelector("#video-title").value.trim() || null,
        instructions: document.querySelector("#instructions").value.trim(),
        duration_seconds: Number(durationSelect.value),
        aspect_ratio: selectedAspect(),
        visual_style: document.querySelector("#visual-style").value,
        voice: document.querySelector("#voice").value,
        subtitles: form.elements.subtitles.checked,
        background_music: form.elements.background_music.checked,
      }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(errorText(body.detail, "Üretim başlatılamadı. Yerel API durumunu kontrol edip yeniden deneyebilirsin."));
    showMessage("Araştırma ve üretim başladı. Sayfayı açık tutabilirsin.");
    const completed = await waitForGeneration(body.job_id);
    video.src = completed.video_url;
    video.load();
    video.hidden = false;
    emptyPlayer.hidden = true;
    downloadRow.hidden = false;
    mp4Download.href = completed.video_url;
    mp4Download.download = `${completed.project_id}.mp4`;
    selectedTitle.textContent = completed.title;
    if (completed.subtitle_url) {
      srtDownload.href = completed.subtitle_url;
      srtDownload.download = `${completed.project_id}.srt`;
      srtDownload.hidden = false;
    } else {
      srtDownload.hidden = true;
    }
    updateStageProgress("complete");
    showMessage(`Video hazır: ${completed.duration_seconds.toFixed(1)} saniye, ${(completed.size_bytes / 1048576).toFixed(1)} MB.`);
    await loadHistory();
  } catch (error) {
    showMessage(error.message || "İstek gönderilemedi. Bağlantıyı kontrol edip yeniden deneyebilirsin.");
  } finally {
    createButton.disabled = false;
    createButton.querySelector("span").textContent = "Video Oluştur";
  }
});

loadHistory();
loadCapability();
