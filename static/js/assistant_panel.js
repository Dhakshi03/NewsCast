import { apiRequest, escapeHtml, showToast } from "./api.js";
import { executePlaybackCommand, parsePlaybackCommandLocally, startVoiceRecognition } from "./voice_commands.js";

const SUGGESTED_QUESTIONS = [
  "Tell me more about this",
  "Explain this in simpler terms",
  "What happened before this?",
  "Why is this important?",
  "Who was involved?",
  "What are other sources reporting?",
];

export class AssistantPanelController {
  constructor(containerEl, { player, onOpenDeepDive }) {
    this.container = containerEl;
    this.player = player;
    this.onOpenDeepDive = onOpenDeepDive;
    this.messages = [];
    this.readAloud = false;
    this.pausedPosition = null;
    this.isListening = false;
    this.recognition = null;
  }

  render() {
    const chipsHtml = SUGGESTED_QUESTIONS.map(
      (q) => `<button class="chip assistant-chip" data-q="${escapeHtml(q)}">${escapeHtml(q)}</button>`
    ).join("");

    const msgsHtml = this.messages.length
      ? this.messages
          .map(
            (m) => `
          <div class="chat-msg ${m.role}">
            <div style="font-size:0.74rem; color:var(--text-secondary); margin-bottom:0.25rem;">
              ${m.role === "user" ? "You" : `Newscast AI ${m.story ? `· ${escapeHtml(m.story)}` : ""}`}
            </div>
            <div>${escapeHtml(m.content).replace(/\n/g, "<br/>")}</div>
            ${
              m.sources?.length
                ? `<div style="margin-top:0.5rem; font-size:0.76rem; color:var(--text-secondary);">
                     Sources: ${m.sources.map((s) => `<a href="${escapeHtml(s.original_url || "#")}" target="_blank" rel="noopener">${escapeHtml(s.source)}</a>`).join(", ")}
                   </div>`
                : ""
            }
          </div>
        `
          )
          .join("")
      : `<p style="color:var(--text-secondary); font-size:0.88rem; margin:0.4rem 0;">
           Tap the microphone to say a playback command ("Pause", "Play at 1.5x", "Skip this story") or ask anything about the currently narrated story.
         </p>`;

    this.container.innerHTML = `
      <div class="card assistant-box">
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.65rem; margin-bottom:0.75rem;">
          <div>
            <h3 style="margin:0;">Voice Commands & AI News Companion</h3>
            <span style="font-size:0.8rem; color:var(--text-secondary);">Context-aware Q&A paused at your exact timestamp</span>
          </div>
          <div style="display:flex; align-items:center; gap:0.6rem;">
            <label style="display:flex; align-items:center; gap:0.35rem; font-size:0.82rem; color:var(--text-secondary); cursor:pointer;">
              <input type="checkbox" id="assistant-read-aloud" ${this.readAloud ? "checked" : ""} />
              Read answer aloud
            </label>
            <button id="assistant-mic-btn" class="btn btn-secondary btn-sm mic-btn ${this.isListening ? "listening" : ""}">
              🎙 ${this.isListening ? "Listening..." : "Voice Command"}
            </button>
          </div>
        </div>

        <div class="chip-grid" style="margin-bottom:0.8rem;">
          ${chipsHtml}
        </div>

        <div id="assistant-chat-feed" class="chat-feed">
          ${msgsHtml}
        </div>

        ${
          this.pausedPosition !== null
            ? `<div style="margin-bottom:0.75rem; display:flex; align-items:center; gap:0.6rem;">
                 <button id="assistant-resume-btn" class="btn btn-teal btn-sm">▶ Resume Podcast from Paused Position</button>
                 <button id="assistant-deepdive-btn" class="btn btn-secondary btn-sm">❖ Deep Dive This Story</button>
               </div>`
            : ""
        }

        <form id="assistant-form" style="display:flex; gap:0.55rem;">
          <input id="assistant-input" class="input" type="text" placeholder="Ask about this story or type a command (e.g. 'play at 1.5x')..." />
          <button type="submit" class="btn btn-primary btn-sm">Ask</button>
        </form>
      </div>
    `;

    this.container.querySelector("#assistant-read-aloud")?.addEventListener("change", (e) => {
      this.readAloud = e.target.checked;
      if (!this.readAloud && window.speechSynthesis) window.speechSynthesis.cancel();
    });

    this.container.querySelector("#assistant-mic-btn")?.addEventListener("click", () => this._toggleMic());

    this.container.querySelectorAll(".assistant-chip").forEach((chip) => {
      chip.addEventListener("click", () => this.handleInput(chip.dataset.q));
    });

    this.container.querySelector("#assistant-form")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = this.container.querySelector("#assistant-input");
      const val = input.value.trim();
      if (!val) return;
      input.value = "";
      this.handleInput(val);
    });

    this.container.querySelector("#assistant-resume-btn")?.addEventListener("click", () => {
      if (window.speechSynthesis) window.speechSynthesis.cancel();
      if (this.pausedPosition !== null) {
        this.player.seek(this.pausedPosition);
      }
      this.pausedPosition = null;
      this.player.play();
      this.render();
    });

    this.container.querySelector("#assistant-deepdive-btn")?.addEventListener("click", () => {
      const seg = this.player.getState().activeSegment;
      if (seg) this.onOpenDeepDive(seg);
    });

    const feed = this.container.querySelector("#assistant-chat-feed");
    if (feed) feed.scrollTop = feed.scrollHeight;
  }

  _toggleMic() {
    if (this.isListening && this.recognition) {
      this.recognition.stop();
      this.isListening = false;
      this.render();
      return;
    }

    this.recognition = startVoiceRecognition({
      onStatus: (status) => {
        this.isListening = status === "listening";
        this.render();
      },
      onResult: (transcript) => {
        this.isListening = false;
        showToast(`Heard: "${transcript}"`);
        this.handleInput(transcript);
      },
      onError: (msg) => {
        this.isListening = false;
        showToast(msg, 4500);
        this.render();
      },
    });
  }

  async handleInput(text) {
    // 1. Check local playback command first (zero LLM latency)
    const localCmd = parsePlaybackCommandLocally(text);
    if (localCmd) {
      executePlaybackCommand(localCmd, this.player);
      return;
    }

    // 2. Contextual exploration: pause podcast at exact position
    const state = this.player.getState();
    if (state.isPlaying) {
      this.pausedPosition = state.currentTime;
      this.player.pause();
    } else if (this.pausedPosition === null && state.podcast) {
      this.pausedPosition = state.currentTime;
    }

    this.messages.push({ role: "user", content: text });
    this.render();

    if (!navigator.onLine) {
      this.messages.push({
        role: "assistant",
        content: "You are offline. Saved episodes continue playing offline, while new AI questions require an internet connection.",
      });
      this.render();
      return;
    }

    try {
      const res = await apiRequest("/api/assistant/ask", {
        method: "POST",
        body: JSON.stringify({
          question: text,
          podcast_id: state.podcast?.id || null,
          segment_id: state.activeSegment?.id || null,
          current_time: state.currentTime,
          story_context: state.activeSegment || null,
        }),
      });
      this.messages.push({
        role: "assistant",
        story: res.story_headline,
        content: res.answer,
        sources: res.sources || [],
      });
      this.render();

      if (this.readAloud && window.speechSynthesis) {
        window.speechSynthesis.cancel();
        const utter = new SpeechSynthesisUtterance(res.answer);
        window.speechSynthesis.speak(utter);
      }
    } catch (err) {
      this.messages.push({
        role: "assistant",
        content: `Could not retrieve an answer: ${err.message}`,
      });
      this.render();
    }
  }
}

