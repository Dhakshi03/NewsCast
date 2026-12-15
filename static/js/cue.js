// Cue: the always-available voice agent ("Hey Cue").
// A floating orb on every signed-in page that opens a compact assistant panel.
import { apiRequest, escapeHtml } from "./api.js";
import { player } from "./audio_player.js";
import { icons } from "./icons.js";
import {
  executePlaybackCommand,
  isVoiceInputSupported,
  parsePlaybackCommandLocally,
  startVoiceRecognition,
  trackRecognizer,
  noteSpeechOutput,
  IS_PHONE,
} from "./voice_commands.js";

const SUGGESTIONS = [
  "Generate today's podcast with my defaults",
  "Make a 10 minute podcast on AI and sports",
  "What's the biggest story today?",
  "Open the news",
];

const WAKE_RE = /\b(?:hey|hi|ok|okay)[\s,]+(?:cue|queue|q|kyu|cu|cube|cute|kew)\b[\s,.!?]*/i;
const LS_WAKE = "cue_wake_word";
const LS_SPEAK = "cue_speak_replies";

const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;

class CueAgent {
  constructor() {
    this.hooks = null;
    this.open = false;
    this.state = "idle"; // idle | listening | transcribing | thinking | speaking
    this.messages = [];
    this.capture = null;
    this.lastInputWasVoice = false;
    this.speakReplies = localStorage.getItem(LS_SPEAK) !== "0";
    // Phones can't keep a web page listening for a wake word, so hands-free is a computer-only option.
    this.wakeEnabled = !IS_PHONE && localStorage.getItem(LS_WAKE) === "1";
    this.linkHandled = false;
    this.wakeRec = null;
    this.wakeRestartTimer = null;
    this.duckedVolume = null;
    this.actions = {};
    this.actionSeq = 0;
  }

  mount(hooks) {
    this.hooks = hooks;
    const root = document.createElement("div");
    root.id = "cue-root";
    root.className = "cue-root hidden";
    root.innerHTML = `
      <div id="cue-panel" class="cue-panel" role="dialog" aria-modal="false" aria-labelledby="cue-title" aria-hidden="true">
        <div class="cue-head">
          <div class="cue-avatar" aria-hidden="true"><span></span></div>
          <div class="cue-head-text">
            <div id="cue-title" class="cue-title">Cue</div>
            <div id="cue-status" class="cue-status">Your news assistant</div>
          </div>
          <button id="cue-close" class="cue-icon-btn" aria-label="Close Cue">${icons.close(18)}</button>
        </div>
        <div id="cue-feed" class="cue-feed" aria-live="polite"></div>
        <div id="cue-live" class="cue-live hidden"><span class="cue-meter" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></span><span class="cue-live-text"></span></div>
        <form id="cue-form" class="cue-form" autocomplete="off">
          <textarea id="cue-input" class="cue-input" rows="1" placeholder="Ask Cue anything…" aria-label="Message Cue" enterkeyhint="send"></textarea>
          <button id="cue-mic" type="button" class="cue-mic" aria-label="Speak to Cue">${icons.mic(20)}</button>
          <button id="cue-send" type="submit" class="cue-send" aria-label="Send">${icons.send(18)}</button>
        </form>
        <div class="cue-prefs">
          ${IS_PHONE ? "" : `<label class="cue-toggle"><input type="checkbox" id="cue-wake-toggle" ${this.wakeEnabled ? "checked" : ""} ${SpeechRec ? "" : "disabled"} /><span>Hands-free “Hey Cue”</span></label>`}
          <label class="cue-toggle"><input type="checkbox" id="cue-speak-toggle" ${this.speakReplies ? "checked" : ""} /><span>Speak replies</span></label>
        </div>
      </div>
      <button id="cue-orb" class="cue-orb" aria-label="Ask Cue (Hey Cue)" aria-expanded="false" title="Ask Cue">
        <span class="cue-orb-ring"></span>
        <span class="cue-orb-core">${icons.cue(26)}</span>
      </button>
    `;
    document.body.appendChild(root);
    this.root = root;
    this.panel = root.querySelector("#cue-panel");
    this.orb = root.querySelector("#cue-orb");
    this.feed = root.querySelector("#cue-feed");
    this.live = root.querySelector("#cue-live");
    this.liveText = root.querySelector(".cue-live-text");
    this.input = root.querySelector("#cue-input");
    this.statusEl = root.querySelector("#cue-status");

    // The Cue button only opens/closes the chat. Talking is always the mic button:
    // tap to start, tap again (or send) to finish. One button, one meaning.
    this.orb.addEventListener("click", () => {
      if (!this.open) this.show();
      else if (this.capture) this.finishDictation();
      else this.hide();
    });
    root.querySelector("#cue-close").addEventListener("click", () => this.hide());
    root.querySelector("#cue-mic").addEventListener("click", () => {
      if (this.capture && this.state !== "transcribing") this.finishDictation();
      else if (!this.capture) this.listen(true);
    });
    root.querySelector("#cue-form").addEventListener("submit", (e) => {
      e.preventDefault();
      if (this.capture) return this.finishDictation();
      const text = this.input.value.trim();
      if (!text) return;
      this.input.value = "";
      this.autosize();
      this.lastInputWasVoice = false;
      this.handle(text);
    });
    // Grow with the text (wraps onto new lines); Enter sends, Shift+Enter adds a line.
    this.input.addEventListener("input", () => this.autosize());
    this.input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        root.querySelector("#cue-form").requestSubmit();
      }
    });
    root.querySelector("#cue-wake-toggle")?.addEventListener("change", (e) => this.setWake(e.target.checked));
    root.querySelector("#cue-speak-toggle").addEventListener("change", (e) => {
      this.speakReplies = e.target.checked;
      localStorage.setItem(LS_SPEAK, this.speakReplies ? "1" : "0");
      if (!this.speakReplies) window.speechSynthesis?.cancel();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && this.open) this.hide();
    });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) this.stopWake();
      else this.ensureWake();
    });

    player.subscribe((event) => {
      if (event !== "playstate" || !IS_PHONE) return;
      if (player.getState().isPlaying) this.stopWake();
      else this.ensureWake();
    });

    this.renderFeed();
  }

  setSpeakReplies(on) {
    this.speakReplies = Boolean(on);
    localStorage.setItem(LS_SPEAK, this.speakReplies ? "1" : "0");
    const box = this.root?.querySelector("#cue-speak-toggle");
    if (box) box.checked = this.speakReplies;
    if (!this.speakReplies) window.speechSynthesis?.cancel();
  }

  autosize() {
    const el = this.input;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 132)}px`;
    el.style.overflowY = el.scrollHeight > 132 ? "auto" : "hidden";
  }

  setVisible(visible) {
    this.root?.classList.toggle("hidden", !visible);
    if (!visible) {
      this.hide();
      this.stopWake();
    } else {
      this.ensureWake();
      this.startFromLink();
    }
  }

  /**
   * Opened as .../?talk (e.g. from a Siri Shortcut: "Hey Siri, Newscast"): open Cue already listening.
   * Tap the mic or send when done, as usual.
   */
  startFromLink() {
    if (this.linkHandled) return;
    this.linkHandled = true;
    const url = new URL(location.href);
    if (!url.searchParams.has("talk")) return;
    url.searchParams.delete("talk");
    history.replaceState(history.state, "", url.pathname + url.search + url.hash);
    this.show();
    if (isVoiceInputSupported()) this.listen(true);
  }

  show() {
    this.open = true;
    this.root.classList.add("is-open");
    this.panel.setAttribute("aria-hidden", "false");
    this.orb.setAttribute("aria-expanded", "true");
    this.renderFeed();
    if (!matchMedia("(pointer: coarse)").matches) setTimeout(() => this.input.focus(), 60);
  }

  hide() {
    this.open = false;
    this.root?.classList.remove("is-open");
    this.panel?.setAttribute("aria-hidden", "true");
    this.orb?.setAttribute("aria-expanded", "false");
    if (this.capture) {
      this.capture.cancel();
      this.capture = null;
      this.endDictationUi();
      this.setState("idle");
    }
    this.silenceSpeech();
    this.ensureWake();
  }

  setState(state, note) {
    this.state = state;
    this.root?.setAttribute("data-state", state);
    const labels = {
      idle: this.wakeEnabled ? "Say “Hey Cue” or tap the mic" : "Tap the mic or type",
      listening: "Listening…",
      transcribing: "Catching that…",
      thinking: "Thinking…",
      speaking: "Speaking…",
    };
    if (this.statusEl) this.statusEl.textContent = note || labels[state] || "";
    const mic = this.root?.querySelector("#cue-mic");
    mic?.classList.toggle("is-live", state === "listening");
    mic?.setAttribute("aria-label", state === "listening" ? "Stop listening" : "Speak to Cue");
  }

  /* ---------- Voice ---------- */
  listen(fromTap = false) {
    if (this.state === "thinking") return;
    if (this.state === "transcribing" && !fromTap) return;
    if (this.capture) {
      // A previous capture is still around (stuck or slow): drop it and start clean.
      this.capture.cancel();
      this.capture = null;
    }
    // Detach the reply's callbacks but let startVoiceRecognition stop the speech, so it knows to
    // wait for the speaker to release the audio device before opening the mic.
    this.silenceSpeech({ cancel: false });
    this.setState("idle", "Getting the mic ready…");
    this.stopWake();
    this.duckVolume();
    this.lastInputWasVoice = true;
    this.liveText.textContent = "";
    this.live.style.setProperty("--lvl", "0");
    this.live.classList.remove("hidden");
    this.input.value = "";
    this.input.classList.add("is-dictating");
    this.autosize();
    // Dictation: words appear in the box; nothing is sent until the user taps the mic or send.
    const capture = startVoiceRecognition({
      autoStop: false,
      onStatus: (s) => {
        if (s === "listening") this.setState("listening", "Listening… tap the mic or send when you're done");
        else if (s === "transcribing") this.setState("transcribing");
        else if (this.state === "listening" || this.state === "transcribing") this.setState("idle");
      },
      onInterim: (t) => {
        this.input.value = t.replace(/…$/, "");
        this.autosize();
      },
      onLevel: (v) => {
        this.live.style.setProperty("--lvl", v.toFixed(2));
      },
      onResult: (t, { byUser } = {}) => {
        if (this.capture === capture) this.capture = null;
        this.endDictationUi({ resume: !byUser });
        if (byUser) {
          this.input.value = "";
          this.autosize();
          // Resume the podcast only once the request is dealt with (it may have been "pause").
          this.handle(t).finally(() => this.resumeAfterCue());
        } else {
          // Stopped on its own (time limit): keep the words in the box for the user to send or edit.
          this.input.value = t;
          this.autosize();
          this.setState("idle", "Tap send when you're ready");
        }
      },
      onError: (msg) => {
        if (this.capture === capture) this.capture = null;
        this.endDictationUi();
        this.setState("idle", /catch anything|didn't catch/i.test(msg) ? "I didn't hear anything. Tap the mic to try again." : undefined);
        if (!/catch anything|didn't catch/i.test(msg)) this.push({ role: "cue", text: msg, kind: "error" });
        this.ensureWake();
      },
    });
    this.capture = capture;
    if (!capture) this.endDictationUi();
  }

  /** User tapped mic/send while dictating: finish, transcribe the whole thing, then send it. */
  finishDictation() {
    if (!this.capture) return;
    this.setState("transcribing", "Catching that…");
    this.capture.stop();
  }

  endDictationUi({ resume = true } = {}) {
    this.live.classList.add("hidden");
    this.input.classList.remove("is-dictating");
    this.restoreVolume({ resume });
  }

  /** Stop any reply being read aloud without letting its end-callback restart listeners. */
  silenceSpeech({ cancel = true } = {}) {
    if (this.currentUtter) {
      this.currentUtter.onend = this.currentUtter.onerror = this.currentUtter.onstart = null;
      this.currentUtter = null;
      noteSpeechOutput();
      if (this.state === "speaking") this.setState("idle");
    }
    if (cancel) window.speechSynthesis?.cancel();
  }

  duckVolume() {
    const audio = player.audio;
    if (audio && !audio.paused && IS_PHONE) {
      // Phones can't play the podcast quietly under the mic (and the mic would hear it), and
      // switching the mic on can make the phone reset the audio. Pause it and resume afterwards.
      if (!this.pausedForCue) this.pausedForCue = { id: player.podcast?.id, at: performance.now() };
      audio.pause();
      return;
    }
    if (audio && !audio.paused && this.duckedVolume === null) {
      this.duckedVolume = audio.volume;
      audio.volume = Math.min(audio.volume, 0.15);
    }
  }

  restoreVolume({ resume = true } = {}) {
    if (this.duckedVolume !== null && player.audio) {
      player.audio.volume = this.duckedVolume;
    }
    this.duckedVolume = null;
    if (resume) this.resumeAfterCue();
  }

  /** Carry on with the podcast we paused for the mic or a spoken reply, unless the user paused it. */
  resumeAfterCue() {
    const paused = this.pausedForCue;
    if (!paused || this.capture || this.currentUtter) return; // still busy; called again when done
    this.pausedForCue = null;
    if (!player.podcast || Number(player.podcast.id) !== Number(paused.id) || !player.audio.paused) return;
    if ((player.userPausedAt || 0) > paused.at) return;
    player.audio.play().catch(() => {});
  }

  speak(text) {
    if (!this.speakReplies || !window.speechSynthesis || !text) return;
    this.silenceSpeech();
    const utter = new SpeechSynthesisUtterance(text.replace(/[*_#`]/g, "").slice(0, 600));
    const voices = window.speechSynthesis.getVoices();
    utter.voice =
      voices.find((v) => /en-(US|GB|IN)/i.test(v.lang) && /natural|neural|google|samantha|aria|jenny/i.test(v.name)) ||
      voices.find((v) => v.lang?.startsWith("en")) ||
      null;
    utter.rate = 1.03;
    const wasPlaying = player.getState().isPlaying || Boolean(this.pausedForCue);
    if (wasPlaying) this.duckVolume();
    utter.onstart = () => {
      noteSpeechOutput();
      this.setState("speaking");
    };
    this.currentUtter = utter;
    utter.onend = utter.onerror = () => {
      noteSpeechOutput();
      if (this.currentUtter === utter) this.currentUtter = null;
      this.restoreVolume();
      if (this.state === "speaking") this.setState("idle");
      this.ensureWake();
    };
    window.speechSynthesis.speak(utter);
  }

  /* ---------- Wake word ("Hey Cue") ---------- */
  setWake(on) {
    this.wakeEnabled = on && Boolean(SpeechRec);
    localStorage.setItem(LS_WAKE, this.wakeEnabled ? "1" : "0");
    if (this.wakeEnabled) {
      this.ensureWake();
      this.push({ role: "cue", text: "Hands-free is on. Just say “Hey Cue” followed by what you need. (Works while this tab is open.)" });
    } else {
      this.stopWake();
    }
    this.setState(this.state);
  }

  ensureWake() {
    if (!this.wakeEnabled || !SpeechRec || this.wakeRec || document.hidden) return;
    // On phones the always-on listener would hear the podcast itself, and each restart of it can
    // interrupt playback. It takes a break while a podcast plays; tap the orb to talk meanwhile.
    if (IS_PHONE && player.audio && !player.audio.paused) return;
    if (this.root?.classList.contains("hidden")) return;
    if (this.capture || this.state === "listening" || this.state === "transcribing" || this.state === "speaking") return;

    const rec = trackRecognizer(new SpeechRec());
    rec.lang = "en-US";
    rec.continuous = true;
    rec.interimResults = true;
    let triggered = false;
    rec.onresult = (event) => {
      if (triggered) return;
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const res = event.results[i];
        const text = res[0].transcript;
        const m = text.match(WAKE_RE);
        if (!m) continue;
        const after = text.slice(m.index + m[0].length).trim();
        if (!res.isFinal) {
          // Heard the wake phrase: give instant feedback, wait for the rest of the sentence.
          if (!this.open) {
            this.show();
            this.chime();
          }
          this.setState("idle", after ? `“${after}”` : "Listening…");
          continue;
        }
        triggered = true;
        this.stopWake();
        this.show();
        if (after.split(/\s+/).filter(Boolean).length >= 2) {
          this.lastInputWasVoice = true;
          this.handle(after);
        } else {
          this.listen();
        }
        return;
      }
    };
    rec.onerror = (e) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed" || e.error === "network") {
        this.wakeEnabled = false;
        localStorage.setItem(LS_WAKE, "0");
        const box = this.root?.querySelector("#cue-wake-toggle");
        if (box) box.checked = false;
        this.push({
          role: "cue",
          kind: "error",
          text: "Hands-free “Hey Cue” isn't available in this browser right now. Tap the orb to talk instead.",
        });
      }
    };
    rec.onend = () => {
      if (this.wakeRec === rec) this.wakeRec = null;
      clearTimeout(this.wakeRestartTimer);
      if (this.wakeEnabled && !triggered) this.wakeRestartTimer = setTimeout(() => this.ensureWake(), 400);
    };
    try {
      rec.start();
      this.wakeRec = rec;
      this.root?.classList.add("wake-on");
    } catch (_) {
      this.wakeRec = null;
    }
  }

  stopWake() {
    clearTimeout(this.wakeRestartTimer);
    const rec = this.wakeRec;
    this.wakeRec = null;
    this.root?.classList.remove("wake-on");
    if (rec) {
      rec.onend = null;
      try { rec.abort(); } catch (_) {}
    }
  }

  chime() {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const o = ctx.createOscillator();
      const g = ctx.createGain();
      o.frequency.setValueAtTime(660, ctx.currentTime);
      o.frequency.exponentialRampToValueAtTime(990, ctx.currentTime + 0.12);
      g.gain.setValueAtTime(0.0001, ctx.currentTime);
      g.gain.exponentialRampToValueAtTime(0.12, ctx.currentTime + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.22);
      o.connect(g).connect(ctx.destination);
      o.start();
      o.stop(ctx.currentTime + 0.25);
      setTimeout(() => ctx.close(), 400);
    } catch (_) {}
  }

  /* ---------- Conversation ---------- */
  push(msg) {
    this.messages.push(msg);
    if (this.messages.length > 30) this.messages.shift();
    this.renderFeed();
  }

  renderFeed() {
    if (!this.feed) return;
    const intro = `
      <div class="cue-msg cue">
        Hi${this.hooks?.getUserName?.() ? ` ${escapeHtml(this.hooks.getUserName().split(" ")[0])}` : ""}! I'm <strong>Cue</strong>.
        I can make your podcast, change topics, control playback, open pages, or answer any question you have.
      </div>`;
    const chips = this.messages.length
      ? ""
      : `<div class="cue-suggest">${SUGGESTIONS.map((s) => `<button type="button" class="cue-chip" data-q="${escapeHtml(s)}">${escapeHtml(s)}</button>`).join("")}</div>`;
    const msgs = this.messages
      .map((m) => {
        if (m.role === "user") return `<div class="cue-msg user">${escapeHtml(m.text)}</div>`;
        const sources = m.sources?.length
          ? `<div class="cue-sources">${m.sources
              .slice(0, 4)
              .map((s) => `<a href="${escapeHtml(s.original_url || "#")}" target="_blank" rel="noopener">${escapeHtml(s.source || "Source")}</a>`)
              .join("")}</div>`
          : "";
        const action = m.actionLabel
          ? `<button type="button" class="cue-action" data-act="${escapeHtml(m.actionId || "")}">${escapeHtml(m.actionLabel)}</button>`
          : "";
        const meta = m.meta ? `<div class="cue-meta">${escapeHtml(m.meta)}</div>` : "";
        return `<div class="cue-msg cue ${m.kind === "error" ? "is-error" : ""}">${escapeHtml(m.text).replace(/\n/g, "<br/>")}${meta}${sources}${action}</div>`;
      })
      .join("");
    const typing = this.state === "thinking" ? `<div class="cue-msg cue typing"><i></i><i></i><i></i></div>` : "";
    this.feed.innerHTML = intro + chips + msgs + typing;
    this.feed.querySelectorAll(".cue-chip").forEach((b) =>
      b.addEventListener("click", () => {
        this.lastInputWasVoice = false;
        this.handle(b.dataset.q);
      })
    );
    this.feed.querySelectorAll(".cue-action").forEach((b) =>
      b.addEventListener("click", () => this.actions[b.dataset.act]?.())
    );
    this.feed.scrollTop = this.feed.scrollHeight;
  }

  async handle(rawText) {
    const text = (rawText || "").trim();
    if (!text) return;
    this.push({ role: "user", text });

    // Instant local playback commands when something is loaded.
    const stripped = text.replace(WAKE_RE, "").trim() || text;
    const isShortCommand = stripped.split(/\s+/).length <= 6 && !/[?]|\b(can|could|would|if|after|when|don'?t)\b/i.test(stripped);
    const local = isShortCommand ? parsePlaybackCommandLocally(stripped) : null;
    const pState = player.getState();
    if (local && pState.podcast) {
      executePlaybackCommand(local, player);
      this.reply("Done.", { silent: true });
      return;
    }

    if (!navigator.onLine) {
      this.reply("You're offline. Saved episodes still play from your Library, but I need a connection for anything else.");
      return;
    }

    this.setState("thinking");
    this.renderFeed();
    const listening = pState.isPlaying || Boolean(this.pausedForCue);
    const inEpisode = Boolean(pState.podcast && (listening || this.hooks.getRoute() === "player"));
    let res;
    try {
      res = await apiRequest("/api/assistant/cue", {
        method: "POST",
        body: JSON.stringify({
          query: text,
          today: new Date().toLocaleDateString("en-US", { weekday: "long", year: "numeric", month: "long", day: "numeric" }),
          history: this.messages
            .slice(0, -1)
            .slice(-8)
            .map((m) => ({ role: m.role, text: m.text })),
          route: this.hooks.getRoute(),
          spoken: this.lastInputWasVoice,
          is_playing: listening,
          // Only ground answers in the episode when the user is actually listening to it.
          podcast_id: inEpisode ? pState.podcast.id : null,
          segment_id: inEpisode ? pState.activeSegment?.id || null : null,
          current_time: inEpisode ? pState.currentTime : null,
          story_context: inEpisode ? pState.activeSegment || null : null,
        }),
      });
    } catch (err) {
      this.setState("idle");
      this.reply(`Sorry, that didn't work: ${err.message}`, { kind: "error" });
      return;
    }
    this.setState("idle");
    await this.execute(res);
  }

  async execute(res) {
    const h = this.hooks;
    switch (res.action) {
      case "generate_podcast": {
        try {
          const started = h.startBriefing(res.params || {});
          const actionId = `a${++this.actionSeq}`;
          this.reply(res.reply || "Generating your briefing.", {
            meta: res.summary,
            actionLabel: "Watch progress",
            actionId,
          });
          this.actions[actionId] = () => {
            h.navigate("generate");
            if (matchMedia("(max-width: 760px)").matches) this.hide();
          };
          await started;
        } catch (err) {
          this.reply(`I couldn't start that briefing: ${err.message}`, { kind: "error" });
        }
        return;
      }
      case "navigate":
        this.reply(res.reply || "Opening.", { silent: true });
        await h.navigate(res.route);
        if (matchMedia("(max-width: 760px)").matches) setTimeout(() => this.hide(), 500);
        return;
      case "deep_dive":
        this.reply(res.reply || "Opening Deep Dive Studio.", { silent: true });
        await h.navigate("deep-dive", { title: res.topic });
        if (matchMedia("(max-width: 760px)").matches) setTimeout(() => this.hide(), 500);
        return;
      case "play_latest": {
        const ok = await h.playLatest();
        this.reply(ok ? res.reply || "Playing your latest briefing." : "You don't have a finished episode yet. Want me to make one? Say “generate today's podcast”.");
        return;
      }
      case "playback": {
        if (!player.getState().podcast) {
          this.reply("Nothing's playing right now. Say “play my latest briefing” to start one.");
          return;
        }
        executePlaybackCommand(res.command, player);
        this.reply(res.reply || "Done.", { silent: true });
        return;
      }
      case "answer":
      default: {
        let actionLabel;
        let actionId;
        const focus = res.offer?.focus;
        if (focus) {
          actionId = `a${++this.actionSeq}`;
          actionLabel = "🎙 Make a podcast on this";
          this.actions[actionId] = () => {
            this.lastInputWasVoice = false;
            this.handle(`Yes, make a podcast about ${focus}`);
          };
        }
        this.reply(res.reply || "I don't have an answer for that yet.", { sources: res.sources, actionLabel, actionId });
      }
    }
  }

  reply(text, { sources, kind, silent, actionLabel, actionId, meta } = {}) {
    this.push({ role: "cue", text, sources, kind, actionLabel, actionId, meta });
    if (this.lastInputWasVoice && !silent) this.speak(text);
    else this.ensureWake();
  }
}

export const cue = new CueAgent();
