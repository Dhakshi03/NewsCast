import { escapeHtml, formatTime } from "./api.js";

export class TranscriptController {
  constructor(containerEl, { onSeekToTime }) {
    this.container = containerEl;
    this.onSeekToTime = onSeekToTime;
    this.sentences = [];
    this.activeSentenceIndex = -1;
    this.userScrolled = false;
    this.ignoreNextScroll = false;
    this.scrollContainer = null;
  }

  setSentences(sentences, activeIndex = -1) {
    this.sentences = sentences || [];
    this.activeSentenceIndex = activeIndex;
    this.userScrolled = false;
    this.render();
  }

  render() {
    if (!this.sentences.length) {
      this.container.innerHTML = `
        <div class="card transcript-card">
          <div class="transcript-header">
            <h3 style="margin:0;">Synchronised Transcript</h3>
          </div>
          <p style="color:var(--text-secondary);">No timestamped transcript available for this episode.</p>
        </div>
      `;
      return;
    }

    const rowsHtml = this.sentences
      .map((s, idx) => {
        const activeCls = idx === this.activeSentenceIndex ? "active" : "";
        return `
          <div class="transcript-sentence ${activeCls}" data-sent-idx="${idx}" data-start="${s.start_time}">
            <span style="font-size:0.72rem; opacity:0.6; margin-right:0.5rem;">${formatTime(s.start_time)}</span>
            <span>${escapeHtml(s.text)}</span>
          </div>
        `;
      })
      .join("");

    this.container.innerHTML = `
      <div class="card transcript-card">
        <div class="transcript-header">
          <div>
            <h3 style="margin:0; font-size:1.05rem;">Synchronised Transcript</h3>
            <span style="font-size:0.78rem; color:var(--text-secondary);">Click any line to jump to that moment</span>
          </div>
          <span class="badge badge-accent">${this.sentences.length} lines</span>
        </div>
        <div id="transcript-scroll-box" class="transcript-scroll">
          ${rowsHtml}
        </div>
        <button id="transcript-follow-btn" class="btn btn-primary btn-sm transcript-resume-pill hidden">
          ↓ Follow Playback
        </button>
      </div>
    `;

    this.scrollContainer = this.container.querySelector("#transcript-scroll-box");
    const followBtn = this.container.querySelector("#transcript-follow-btn");

    this.scrollContainer.addEventListener("scroll", () => {
      if (this.ignoreNextScroll) {
        this.ignoreNextScroll = false;
        return;
      }
      this.userScrolled = true;
      followBtn?.classList.remove("hidden");
    });

    followBtn?.addEventListener("click", () => {
      this.userScrolled = false;
      followBtn.classList.add("hidden");
      this._scrollActiveIntoView();
    });

    this.scrollContainer.querySelectorAll(".transcript-sentence").forEach((el) => {
      el.addEventListener("click", () => {
        const t = Number(el.dataset.start || 0);
        this.userScrolled = false;
        followBtn?.classList.add("hidden");
        this.onSeekToTime(t);
      });
    });

    this._scrollActiveIntoView();
  }

  updateActiveSentence(newIdx) {
    if (newIdx === this.activeSentenceIndex) return;
    const prevEl = this.scrollContainer?.querySelector(`.transcript-sentence[data-sent-idx="${this.activeSentenceIndex}"]`);
    if (prevEl) prevEl.classList.remove("active");

    this.activeSentenceIndex = newIdx;
    const nextEl = this.scrollContainer?.querySelector(`.transcript-sentence[data-sent-idx="${newIdx}"]`);
    if (nextEl) {
      nextEl.classList.add("active");
      if (!this.userScrolled) {
        this._scrollActiveIntoView();
      }
    }
  }

  _scrollActiveIntoView() {
    if (!this.scrollContainer) return;
    const el = this.scrollContainer.querySelector(`.transcript-sentence[data-sent-idx="${this.activeSentenceIndex}"]`);
    if (!el) return;
    this.ignoreNextScroll = true;
    const top = el.offsetTop - this.scrollContainer.clientHeight * 0.35;
    this.scrollContainer.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
  }
}

