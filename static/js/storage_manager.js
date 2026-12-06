import { escapeHtml, showConfirmModal, showToast } from "./api.js";
import {
  clearAllLocalPodcasts,
  deleteLocalPodcast,
  exportPodcastAudio,
  getStorageStats,
  requestPersistentStorage,
} from "./local_storage.js";

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let i = 0;
  let val = Number(bytes);
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return `${val.toFixed(i === 0 ? 0 : 2)} ${units[i]}`;
}

export async function renderStorageManagementSection(container, onRefresh) {
  const stats = await getStorageStats();
  const availText =
    stats.quota && stats.usage !== null
      ? `${formatBytes(stats.quota - stats.usage)} available (of ${formatBytes(stats.quota)})`
      : "Browser estimate unavailable";

  const rowsHtml = stats.episodes.length
    ? stats.episodes
        .map(
          (ep) => `
          <div style="display:flex; justify-content:space-between; align-items:center; gap:0.75rem; padding:0.65rem 0; border-bottom:1px solid var(--border); flex-wrap:wrap;">
            <div>
              <div style="font-weight:600; font-size:0.9rem;">${escapeHtml(ep.title)}</div>
              <div style="font-size:0.78rem; color:var(--text-secondary);">
                ${formatBytes(ep.audio_size_bytes || 0)} · Backend: ${escapeHtml((ep.audio_storage_backend || "indexeddb").toUpperCase())}
              </div>
            </div>
            <div style="display:flex; gap:0.45rem;">
              <button class="btn btn-secondary btn-sm st-export-btn" data-id="${ep.id}" data-title="${escapeHtml(ep.title)}">Export MP3</button>
              <button class="btn btn-danger btn-sm st-delete-btn" data-id="${ep.id}" data-title="${escapeHtml(ep.title)}">Delete</button>
            </div>
          </div>
        `
        )
        .join("")
    : `<p style="color:var(--text-secondary); font-size:0.88rem;">No episodes stored locally on this device yet.</p>`;

  container.innerHTML = `
    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:0.75rem; margin-bottom:1rem;">
        <div>
          <h3>Local Storage & Offline Library</h3>
          <p style="color:var(--text-secondary); font-size:0.86rem; margin:0;">
            Episodes are stored locally on this device using IndexedDB${stats.opfsSupported ? " + OPFS" : ""}. Storage is device-specific; clearing browser site data removes local audio unless exported.
          </p>
        </div>
        <button id="st-persist-btn" class="btn btn-secondary btn-sm">
          ${stats.persisted ? "✓ Persistent Storage Enabled" : "Request Persistent Storage"}
        </button>
      </div>

      <div class="grid-3" style="margin-bottom:1.15rem;">
        <div class="card" style="background:#121620;">
          <div style="font-size:0.78rem; color:var(--text-secondary);">Saved Episodes</div>
          <div style="font-size:1.5rem; font-weight:700;">${stats.episodeCount}</div>
        </div>
        <div class="card" style="background:#121620;">
          <div style="font-size:0.78rem; color:var(--text-secondary);">Audio Storage Used</div>
          <div style="font-size:1.5rem; font-weight:700;">${formatBytes(stats.audioBytes)}</div>
        </div>
        <div class="card" style="background:#121620;">
          <div style="font-size:0.78rem; color:var(--text-secondary);">Device Quota</div>
          <div style="font-size:0.98rem; font-weight:600; margin-top:0.35rem;">${escapeHtml(availText)}</div>
        </div>
      </div>

      <div style="margin-bottom:1rem;">${rowsHtml}</div>

      ${
        stats.episodeCount > 0
          ? `<button id="st-clear-all-btn" class="btn btn-danger btn-sm">Clear All Downloaded Content</button>`
          : ""
      }
    </div>
  `;

  container.querySelector("#st-persist-btn")?.addEventListener("click", async () => {
    const res = await requestPersistentStorage();
    if (!res.supported) {
      showToast("Persistent storage API is not supported in this browser");
    } else if (res.granted) {
      showToast("Persistent storage granted by browser");
      onRefresh?.();
    } else {
      showToast("Browser declined automatic persistence; export important MP3s anytime");
    }
  });

  container.querySelectorAll(".st-export-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ok = await exportPodcastAudio(Number(btn.dataset.id), btn.dataset.title);
      if (!ok) showToast("Audio file missing locally");
    });
  });

  container.querySelectorAll(".st-delete-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ok = await showConfirmModal(
        "Confirm Delete Episode",
        `Delete "${btn.dataset.title}" from local device storage?`,
        "Delete Episode"
      );
      if (!ok) return;
      await deleteLocalPodcast(Number(btn.dataset.id));
      showToast("Episode deleted from local storage");
      onRefresh?.();
    });
  });

  container.querySelector("#st-clear-all-btn")?.addEventListener("click", async () => {
    const ok = await showConfirmModal(
      "Clear All Downloaded Podcasts",
      `This will delete all ${stats.episodeCount} locally saved episode(s) and audio files from this device. Continue?`,
      "Clear All"
    );
    if (!ok) return;
    await clearAllLocalPodcasts();
    showToast("Cleared all locally stored podcasts");
    onRefresh?.();
  });
}

