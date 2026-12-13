import { apiRequest, escapeHtml, fetchAudioBlob, formatTime, showConfirmModal, showToast } from "./api.js";
import {
  deleteLocalDeepDive,
  deleteLocalPodcast,
  exportPodcastAudio,
  listLocalDeepDives,
  listLocalPodcasts,
  saveDeepDiveLocally,
  savePodcastLocally,
} from "./local_storage.js";

function libraryHeader(active, actionHtml) {
  return `
    <div class="page-header">
      <div>
        <h1>Library</h1>
        <p class="page-subtitle">Saved on this device, so episodes play even offline.</p>
      </div>
      ${actionHtml}
    </div>
    <div class="seg-tabs" role="tablist" aria-label="Library sections">
      <button type="button" role="tab" class="seg-tab ${active === "my-podcasts" ? "active" : ""}" aria-selected="${active === "my-podcasts"}" data-lib-tab="my-podcasts">Podcasts</button>
      <button type="button" role="tab" class="seg-tab ${active === "my-deep-dives" ? "active" : ""}" aria-selected="${active === "my-deep-dives"}" data-lib-tab="my-deep-dives">Deep Dives</button>
    </div>`;
}

function bindLibraryTabs(container, navigate) {
  container.querySelectorAll("[data-lib-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      if (!tab.classList.contains("active")) navigate(tab.dataset.libTab);
    });
  });
}

export async function renderMyPodcastsView(container, { navigate, playEpisode }) {
  const localEpisodes = await listLocalPodcasts();
  let serverEpisodes = [];

  if (navigator.onLine) {
    try {
      const res = await apiRequest("/api/podcasts");
      serverEpisodes = res.podcasts || [];
    } catch (_) {}
  }

  // Merge local-first records with server records
  const byId = new Map();
  for (const ep of serverEpisodes) {
    byId.set(Number(ep.id), { ...ep, offline_available: false });
  }
  for (const loc of localEpisodes) {
    const existing = byId.get(Number(loc.id)) || {};
    byId.set(Number(loc.id), { ...existing, ...loc });
  }

  const merged = Array.from(byId.values()).sort(
    (a, b) => new Date(b.created_at || b.saved_at) - new Date(a.created_at || a.saved_at)
  );

  const cardsHtml = merged.length
    ? merged
        .map((ep) => {
          const dur = ep.actual_duration_seconds || (ep.requested_duration_minutes || 5) * 60;
          const pos = ep.playback_position || ep.listening_history?.position_seconds || 0;
          const pct = dur > 0 ? Math.min(100, Math.round((pos / dur) * 100)) : 0;
          const dateLabel = ep.created_at ? new Date(ep.created_at).toLocaleDateString() : "Recent";
          const topicsHtml = (ep.topics || [])
            .slice(0, 3)
            .map((t) => `<span class="badge badge-muted">${escapeHtml(t)}</span>`)
            .join("");

          return `
            <div class="card">
              <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:0.75rem; margin-bottom:0.5rem;">
                <div style="display:flex; gap:0.45rem; flex-wrap:wrap;">
                  <span class="badge badge-accent">${ep.podcast_type === "deep_dive" ? "Deep Dive" : "Daily Briefing"}</span>
                  ${
                    ep.offline_available
                      ? `<span class="badge badge-teal">✓ Available Offline (${(ep.audio_storage_backend || "local").toUpperCase()})</span>`
                      : `<span class="badge badge-warn">Online Only</span>`
                  }
                </div>
                <span style="font-size:0.78rem; color:var(--text-secondary);">${escapeHtml(dateLabel)}</span>
              </div>

              <h3 style="font-size:1.08rem;">${escapeHtml(ep.title)}</h3>
              <p style="color:var(--text-secondary); font-size:0.86rem; margin:0 0 0.75rem;">${escapeHtml(ep.description || "")}</p>

              <div style="display:flex; gap:0.4rem; flex-wrap:wrap; margin-bottom:0.8rem;">${topicsHtml}</div>

              <div style="margin-bottom:0.85rem;">
                <div style="display:flex; justify-content:space-between; font-size:0.78rem; color:var(--text-secondary); margin-bottom:0.25rem;">
                  <span>Progress: ${pct}%</span>
                  <span>${formatTime(dur)} · ${escapeHtml(ep.voice || "")}</span>
                </div>
                <div class="progress-bar"><div class="progress-bar-fill" style="width:${pct}%"></div></div>
              </div>

              <div style="display:flex; gap:0.5rem; flex-wrap:wrap;">
                <button class="btn btn-primary btn-sm ep-play-btn" data-id="${ep.id}" ${ep.status !== "completed" && !ep.offline_available ? "disabled" : ""}>
                  ▶ Play
                </button>
                ${
                  !ep.offline_available && ep.status === "completed" && navigator.onLine
                    ? `<button class="btn btn-secondary btn-sm ep-save-btn" data-id="${ep.id}">↓ Save Offline</button>`
                    : ""
                }
                ${
                  ep.offline_available
                    ? `<button class="btn btn-secondary btn-sm ep-export-btn" data-id="${ep.id}" data-title="${escapeHtml(ep.title)}">Export MP3</button>
                       <button class="btn btn-danger btn-sm ep-del-local-btn" data-id="${ep.id}" data-title="${escapeHtml(ep.title)}">Delete Local</button>`
                    : ""
                }
              </div>
            </div>
          `;
        })
        .join("")
    : `<div class="card">
         <h3>No saved podcasts yet</h3>
         <p style="color:var(--text-secondary);">Generate your first personalised daily news briefing and it will automatically save locally for offline playback.</p>
         <button id="lib-gen-btn" class="btn btn-primary btn-sm">✦ Generate Briefing</button>
       </div>`;

  container.innerHTML = `
    ${libraryHeader("my-podcasts", `<button id="lib-new-podcast-btn" class="btn btn-primary btn-sm">✦ New briefing</button>`)}
    <div class="grid-2">${cardsHtml}</div>
  `;
  bindLibraryTabs(container, navigate);

  container.querySelector("#lib-new-podcast-btn")?.addEventListener("click", () => navigate("generate"));
  container.querySelector("#lib-gen-btn")?.addEventListener("click", () => navigate("generate"));

  container.querySelectorAll(".ep-play-btn").forEach((btn) => {
    btn.addEventListener("click", () => playEpisode(Number(btn.dataset.id)));
  });

  container.querySelectorAll(".ep-save-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = Number(btn.dataset.id);
      btn.disabled = true;
      btn.textContent = "Saving...";
      try {
        const res = await apiRequest(`/api/podcasts/${id}`);
        const blob = await fetchAudioBlob(res.podcast.audio_url);
        await savePodcastLocally(res.podcast, blob);
        showToast("Saved locally for offline listening");
        await renderMyPodcastsView(container, { navigate, playEpisode });
      } catch (err) {
        showToast(err.message);
        btn.disabled = false;
        btn.textContent = "↓ Save Offline";
      }
    });
  });

  container.querySelectorAll(".ep-export-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ok = await exportPodcastAudio(Number(btn.dataset.id), btn.dataset.title);
      if (!ok) showToast("Audio file not found locally");
    });
  });

  container.querySelectorAll(".ep-del-local-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const confirmed = await showConfirmModal(
        "Delete Local Episode",
        `Remove "${btn.dataset.title}" from this device's local offline storage?`,
        "Delete"
      );
      if (!confirmed) return;
      await deleteLocalPodcast(Number(btn.dataset.id));
      showToast("Removed episode from local storage");
      await renderMyPodcastsView(container, { navigate, playEpisode });
    });
  });
}

export async function renderMyDeepDivesView(container, { navigate }) {
  let items = await listLocalDeepDives();

  if (navigator.onLine) {
    try {
      const res = await apiRequest("/api/deep-dives");
      const serverItems = res.deep_dives || [];
      const map = new Map();
      for (const l of items) map.set(Number(l.id), l);
      for (const s of serverItems) {
        map.set(Number(s.id), { ...(map.get(Number(s.id)) || {}), ...s });
        saveDeepDiveLocally(s).catch(() => {});
      }
      items = Array.from(map.values()).sort(
        (a, b) => new Date(b.updated_at || b.created_at) - new Date(a.updated_at || a.created_at)
      );
    } catch (_) {}
  }

  const cardsHtml = items.length
    ? items
        .map(
          (d) => `
        <div class="card">
          <div style="display:flex; justify-content:space-between; gap:0.5rem; margin-bottom:0.5rem; flex-wrap:wrap;">
            <div style="display:flex; gap:0.4rem;">
              <span class="badge badge-accent">${escapeHtml(d.depth_level || "enthusiast")}</span>
              ${d.has_article ? `<span class="badge badge-teal">Article</span>` : ""}
              ${d.has_podcast ? `<span class="badge badge-teal">Podcast</span>` : ""}
            </div>
            <span style="font-size:0.78rem; color:var(--text-secondary);">${d.source_count || 0} sources</span>
          </div>
          <h3 style="font-size:1.06rem;">${escapeHtml(d.title)}</h3>
          <p style="color:var(--text-secondary); font-size:0.86rem; margin:0 0 1rem;">${escapeHtml(d.user_query || "")}</p>
          <div style="display:flex; gap:0.5rem;">
            <button class="btn btn-primary btn-sm dd-open-btn" data-id="${d.id}">Open Workspace</button>
            <button class="btn btn-danger btn-sm dd-del-btn" data-id="${d.id}" data-title="${escapeHtml(d.title)}">Delete</button>
          </div>
        </div>
      `
        )
        .join("")
    : `<div class="card">
         <h3>No Deep Dives yet</h3>
         <p style="color:var(--text-secondary);">Click "Explore This Story / Deep Dive" on any news card or launch a custom exploration.</p>
         <button id="mdd-create-btn" class="btn btn-primary btn-sm">❖ Start a Deep Dive</button>
       </div>`;

  container.innerHTML = `
    ${libraryHeader("my-deep-dives", `<button id="mdd-new-btn" class="btn btn-primary btn-sm">❖ New deep dive</button>`)}
    <div class="grid-2">${cardsHtml}</div>
  `;
  bindLibraryTabs(container, navigate);

  container.querySelector("#mdd-new-btn")?.addEventListener("click", () => navigate("deep-dive", {}));
  container.querySelector("#mdd-create-btn")?.addEventListener("click", () => navigate("deep-dive", {}));

  container.querySelectorAll(".dd-open-btn").forEach((btn) => {
    btn.addEventListener("click", () => navigate("deep-dive", { sessionId: Number(btn.dataset.id) }));
  });

  container.querySelectorAll(".dd-del-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ok = await showConfirmModal(
        "Delete Deep Dive",
        `Permanently delete "${btn.dataset.title}"?`,
        "Delete"
      );
      if (!ok) return;
      const id = Number(btn.dataset.id);
      if (navigator.onLine) {
        try {
          await apiRequest(`/api/deep-dives/${id}`, { method: "DELETE" });
        } catch (_) {}
      }
      await deleteLocalDeepDive(id);
      showToast("Deep dive deleted");
      await renderMyDeepDivesView(container, { navigate });
    });
  });
}

