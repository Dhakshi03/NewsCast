import { escapeHtml } from "./api.js";

export class CardDeckController {
  constructor(containerEl, { onOpenStory, onExploreDeepDive, onSyncAudioToCard }) {
    this.container = containerEl;
    this.onOpenStory = onOpenStory;
    this.onExploreDeepDive = onExploreDeepDive;
    this.onSyncAudioToCard = onSyncAudioToCard;
    this.segments = [];
    this.activeSegmentIndex = 0;
    this.viewIndex = 0;
    this.manualBrowse = false;
    this.autoSyncAudio = false;
  }

  setPodcast(podcast, activeIndex = 0) {
    this.segments = podcast?.segments || [];
    this.activeSegmentIndex = activeIndex;
    if (!this.manualBrowse) {
      this.viewIndex = activeIndex;
    }
    this.render();
  }

  syncActiveIndex(newIndex) {
    this.activeSegmentIndex = newIndex;
    if (!this.manualBrowse) {
      this.viewIndex = newIndex;
      this.render();
    } else {
      this._updateSyncControls();
    }
  }

  _updateSyncControls() {
    const mismatch = this.manualBrowse && this.viewIndex !== this.activeSegmentIndex;
    this.container.querySelector("#deck-return-active")?.classList.toggle("hidden", !mismatch);
    this.container.querySelector("#deck-sync-audio")?.classList.toggle("hidden", !mismatch);
  }

  render() {
    if (!this.segments.length) {
      this.container.innerHTML = `<div class="card"><p style="color:var(--text-secondary)">No story cards available for this episode.</p></div>`;
      return;
    }

    const idx = Math.max(0, Math.min(this.segments.length - 1, this.viewIndex));
    this.viewIndex = idx;
    const seg = this.segments[idx];
    const isPlayingCard = idx === this.activeSegmentIndex;
    const mismatch = this.manualBrowse && !isPlayingCard;
    const storyLabel =
      seg.segment_type === "story"
        ? `Story ${this.segments.slice(0, idx + 1).filter((s) => s.segment_type === "story").length}`
        : seg.segment_type.toUpperCase();

    const dateText = seg.published_at ? String(seg.published_at).slice(0, 10) : "Today";
    const fallbackBanner = `
      <div class="card-deck-placeholder">
        <span class="badge badge-accent">${escapeHtml(seg.category || "News")}</span>
        <span class="deck-open-pill">Open Full Story ↗</span>
      </div>`;

    const imageBlock = seg.image_url
      ? `<div class="card-deck-media-wrap">
           <img src="${escapeHtml(seg.image_url)}" alt="${escapeHtml(seg.headline)}" class="card-deck-image" />
           <span class="deck-open-pill">Open Full Story ↗</span>
         </div>`
      : fallbackBanner;

    this.container.innerHTML = `
      <div class="news-card-deck">
        <div id="deck-card-clickable" class="deck-card-clickable" role="button" tabindex="0" title="Click card or image to open full story details">
          ${imageBlock}
          <div class="card-deck-body">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.65rem; flex-wrap:wrap;">
              <div style="display:flex; gap:0.45rem; align-items:center; flex-wrap:wrap;">
                <span class="badge badge-accent">${escapeHtml(storyLabel)}</span>
                <span class="badge badge-muted">${escapeHtml(seg.category || "Briefing")}</span>
                ${isPlayingCard ? `<span class="badge badge-teal">● Narrating Now</span>` : `<span class="badge badge-warn">Browsing Card</span>`}
              </div>
              <span style="font-size:0.78rem; color:var(--text-secondary);">${escapeHtml(seg.source || "Newscast")} · ${escapeHtml(dateText)}</span>
            </div>
            <h3 style="font-size:1.22rem; margin-bottom:0.55rem;">${escapeHtml(seg.headline)}</h3>
            <p style="color:var(--text-secondary); font-size:0.93rem; margin:0 0 0.75rem;">${escapeHtml(seg.short_summary || "")}</p>
            <div style="font-size:0.8rem; color:var(--accent-2); font-weight:600;">Tap image or card to read full story details →</div>
          </div>
        </div>

        <div style="padding: 0 1.25rem 1.05rem; display:flex; gap:0.55rem; flex-wrap:wrap;">
          <button id="deck-explore-btn" class="btn btn-teal btn-sm">❖ Explore This Story / Deep Dive</button>
          <button id="deck-details-btn" class="btn btn-secondary btn-sm">View Story Details</button>
          <button id="deck-sync-audio" class="btn btn-primary btn-sm ${mismatch ? "" : "hidden"}">▶ Sync Audio to This Card</button>
          <button id="deck-return-active" class="btn btn-ghost btn-sm ${mismatch ? "" : "hidden"}">↺ Sync Card to Audio</button>
        </div>

        <div class="deck-nav-bar">
          <button id="deck-prev-btn" class="btn btn-ghost btn-sm" ${idx === 0 ? "disabled" : ""}>← Prev Card</button>
          <div style="display:flex; flex-direction:column; align-items:center; gap:0.25rem;">
            <span style="font-size:0.8rem; color:var(--text-secondary);">Card ${idx + 1} of ${this.segments.length}</span>
            <label style="display:flex; align-items:center; gap:0.35rem; font-size:0.75rem; color:var(--text-secondary); cursor:pointer;">
              <input type="checkbox" id="deck-autosync-toggle" ${this.autoSyncAudio ? "checked" : ""} />
              <span>Auto-sync audio to cards</span>
            </label>
          </div>
          <button id="deck-next-btn" class="btn btn-ghost btn-sm" ${idx >= this.segments.length - 1 ? "disabled" : ""}>Next Card →</button>
        </div>
      </div>
    `;

    // Replace broken remote images cleanly with fallback banner while keeping clickability
    const imgEl = this.container.querySelector(".card-deck-image");
    if (imgEl) {
      imgEl.addEventListener("error", () => {
        const wrap = imgEl.closest(".card-deck-media-wrap");
        if (wrap) wrap.outerHTML = fallbackBanner;
      });
    }

    const browseTo = (nextIdx) => {
      this.viewIndex = nextIdx;
      if (this.autoSyncAudio) {
        this.manualBrowse = false;
        this.activeSegmentIndex = nextIdx;
        this.onSyncAudioToCard?.(this.segments[nextIdx], nextIdx);
      } else {
        this.manualBrowse = true;
      }
      this.render();
    };

    this.container.querySelector("#deck-prev-btn")?.addEventListener("click", () => {
      if (this.viewIndex > 0) browseTo(this.viewIndex - 1);
    });
    this.container.querySelector("#deck-next-btn")?.addEventListener("click", () => {
      if (this.viewIndex < this.segments.length - 1) browseTo(this.viewIndex + 1);
    });

    this.container.querySelector("#deck-autosync-toggle")?.addEventListener("change", (e) => {
      this.autoSyncAudio = e.target.checked;
      if (this.autoSyncAudio && this.viewIndex !== this.activeSegmentIndex) {
        this.manualBrowse = false;
        this.activeSegmentIndex = this.viewIndex;
        this.onSyncAudioToCard?.(this.segments[this.viewIndex], this.viewIndex);
        this.render();
      }
    });

    this.container.querySelector("#deck-sync-audio")?.addEventListener("click", () => {
      this.manualBrowse = false;
      this.activeSegmentIndex = this.viewIndex;
      this.onSyncAudioToCard?.(seg, idx);
      this.render();
    });

    this.container.querySelector("#deck-return-active")?.addEventListener("click", () => {
      this.manualBrowse = false;
      this.viewIndex = this.activeSegmentIndex;
      this.render();
    });

    const openCardEl = this.container.querySelector("#deck-card-clickable");
    openCardEl?.addEventListener("click", () => this.onOpenStory(seg));
    openCardEl?.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        this.onOpenStory(seg);
      }
    });

    this.container.querySelector("#deck-details-btn")?.addEventListener("click", () => {
      this.onOpenStory(seg);
    });
    this.container.querySelector("#deck-explore-btn")?.addEventListener("click", () => {
      this.onExploreDeepDive(seg);
    });
  }
}
