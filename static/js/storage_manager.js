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
  const freeText =
    stats.quota && stats.usage !== null ? `${formatBytes(stats.quota - stats.usage)} free` : "";

  const rowsHtml = stats.episodes.length
    ? stats.episodes
        .map(
          (ep) => `
          <div class="dl-row">
            <div class="dl-info">
              <div class="dl-title">${escapeHtml(ep.title)}</div>
              <div class="dl-meta">${formatBytes(ep.audio_size_bytes || 0)}</div>
            </div>
            <div class="dl-actions">
              <button class="btn btn-secondary btn-sm st-export-btn" data-id="${ep.id}" data-title="${escapeHtml(ep.title)}" aria-label="Save ${escapeHtml(ep.title)} as an MP3 file">Save MP3</button>
              <button class="btn btn-ghost btn-sm st-delete-btn" data-id="${ep.id}" data-title="${escapeHtml(ep.title)}" aria-label="Remove ${escapeHtml(ep.title)} from this device">Remove</button>
            </div>
          </div>
        `
        )
        .join("")
    : `<p class="dl-empty">Nothing downloaded yet. Episodes you play are saved here automatically so they work offline.</p>`;

  container.innerHTML = `
    <p class="dl-intro">
      Episodes you play are kept on this device so they work without internet.
      ${stats.episodeCount ? `<strong>${stats.episodeCount}</strong> saved · ${formatBytes(stats.audioBytes)}${freeText ? ` · ${escapeHtml(freeText)}` : ""}` : ""}
    </p>
    ${
      stats.persisted
        ? `<p class="dl-note">✓ Your browser will keep these downloads.</p>`
        : `<div class="dl-note">Your browser may clear downloads when space runs low.
             <button id="st-persist-btn" class="btn btn-secondary btn-sm">Keep my downloads</button></div>`
    }
    <div class="dl-list">${rowsHtml}</div>
    ${stats.episodeCount > 0 ? `<button id="st-clear-all-btn" class="btn btn-ghost btn-sm dl-clear">Remove all downloads</button>` : ""}
  `;

  container.querySelector("#st-persist-btn")?.addEventListener("click", async () => {
    const res = await requestPersistentStorage();
    if (!res.supported) {
      showToast("This browser decides on its own when to clear downloads");
    } else if (res.granted) {
      showToast("Done. Your browser will keep your downloads.");
      onRefresh?.();
    } else {
      showToast("Your browser said no. Use Save MP3 to keep an episode for good.");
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
        "Remove download?",
        `Remove "${btn.dataset.title}" from this device? It stays in your Library and downloads again when you play it.`,
        "Remove"
      );
      if (!ok) return;
      await deleteLocalPodcast(Number(btn.dataset.id));
      showToast("Removed from this device");
      onRefresh?.();
    });
  });

  container.querySelector("#st-clear-all-btn")?.addEventListener("click", async () => {
    const ok = await showConfirmModal(
      "Remove all downloads?",
      `Remove all ${stats.episodeCount} downloaded episode(s) from this device? They stay in your Library and download again when played.`,
      "Remove all"
    );
    if (!ok) return;
    await clearAllLocalPodcasts();
    showToast("All downloads removed from this device");
    onRefresh?.();
  });
}

