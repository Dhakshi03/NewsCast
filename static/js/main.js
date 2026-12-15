import { apiRequest, clearAuthToken, escapeHtml, fetchAudioBlob, formatTime, setAuthToken, showToast } from "./api.js";
import { bindMiniPlayerEvents, player } from "./audio_player.js";
import { AssistantPanelController } from "./assistant_panel.js";
import { CardDeckController } from "./card_deck.js";
import { renderDeepDiveView } from "./deep_dive.js";
import { listLocalDeepDives, listLocalPodcasts, savePodcastLocally } from "./local_storage.js";
import { renderMyDeepDivesView, renderMyPodcastsView } from "./podcast_library.js";
import { renderStorageManagementSection } from "./storage_manager.js";
import { TranscriptController } from "./transcript.js";
import { cue } from "./cue.js";
import { icons } from "./icons.js";

const appState = {
  user: null,
  preferences: null,
  options: null,
  route: "landing",
  routeCtx: {},
  playerUnsub: null,
  previewAudio: new Audio(),
};
let googleIdentityScriptPromise = null;

/* ==================== GLOBAL BACKGROUND GENERATION MANAGER ==================== */
const generationManager = {
  job: null,
  pollTimer: null,
  listeners: new Set(),

  subscribe(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  },

  _notify() {
    this._renderBanner();
    for (const fn of this.listeners) {
      try {
        fn(this.job);
      } catch (_) {}
    }
  },

  _renderBanner() {
    const banner = document.getElementById("generation-banner");
    if (!banner) return;
    if (!this.job || !appState.user) {
      banner.classList.add("hidden");
      document.body.classList.remove("has-gen-banner");
      return;
    }
    banner.classList.remove("hidden");
    document.body.classList.add("has-gen-banner");
    const j = this.job;
    const isWorking = j.status === "pending" || j.status === "processing" || j.savingLocal;
    const isDone = j.status === "completed" && !j.savingLocal;
    const isFail = j.status === "failed";

    const badge = document.getElementById("gen-banner-badge");
    const title = document.getElementById("gen-banner-title");
    const stage = document.getElementById("gen-banner-stage");
    const pct = document.getElementById("gen-banner-pct");
    const fill = document.getElementById("gen-banner-fill");
    const listenBtn = document.getElementById("gen-banner-listen-btn");
    const openBtn = document.getElementById("gen-banner-open-btn");
    const dismissBtn = document.getElementById("gen-banner-dismiss-btn");

    title.textContent = j.title || "Personalised Briefing";
    const pctVal = j.savingLocal ? 96 : isDone ? 100 : j.progress_percent || 8;
    pct.textContent = `${pctVal}%`;
    fill.style.width = `${pctVal}%`;

    if (isWorking) {
      badge.textContent = "GENERATING";
      badge.style.background = "var(--accent-soft)";
      badge.style.color = "var(--accent)";
      stage.textContent = j.savingLocal
        ? "Saving audio & transcript locally on your device..."
        : j.progress_stage || "Working...";
      listenBtn.classList.add("hidden");
      openBtn.classList.remove("hidden");
      dismissBtn.classList.add("hidden");
    } else if (isDone) {
      badge.textContent = "READY";
      badge.style.background = "var(--accent-2-soft)";
      badge.style.color = "var(--accent-2)";
      stage.textContent = "Episode saved locally & ready to play";
      listenBtn.classList.remove("hidden");
      openBtn.classList.add("hidden");
      dismissBtn.classList.remove("hidden");
    } else if (isFail) {
      badge.textContent = "FAILED";
      badge.style.background = "rgba(255, 107, 122, 0.16)";
      badge.style.color = "var(--danger)";
      stage.textContent = j.error_message || "Generation failed";
      listenBtn.classList.add("hidden");
      openBtn.classList.remove("hidden");
      dismissBtn.classList.remove("hidden");
    }
  },

  async start(payload) {
    if (this.pollTimer) {
      clearTimeout(this.pollTimer);
      this.pollTimer = null;
    }
    this.job = {
      id: null,
      title: "Personalised Briefing",
      status: "processing",
      progress_stage: "Collecting news, writing script & synthesizing audio...",
      progress_percent: 25,
      savingLocal: false,
    };
    this._notify();

    // On the hosted server the episode is made while this request waits, which can take minutes.
    // Meanwhile, show the real progress the server records.
    const startedAt = Date.now();
    let requestDone = false;
    const watchProgress = async () => {
      while (!requestDone) {
        await new Promise((r) => setTimeout(r, 2500));
        if (requestDone) break;
        try {
          const { podcast } = await apiRequest("/api/podcasts/active");
          if (podcast && !requestDone && this.job && !this.job.id) {
            this.job = { ...this.job, title: podcast.title, progress_stage: podcast.progress_stage, progress_percent: podcast.progress_percent, activeId: podcast.id };
            this._notify();
          }
        } catch (_) {}
      }
    };
    watchProgress();

    let startRes;
    try {
      startRes = await apiRequest("/api/podcasts/generate", {
        method: "POST",
        body: JSON.stringify(payload),
      });
    } catch (err) {
      requestDone = true;
      // The connection dropped or timed out, but the server may still be working (or done).
      if (!err.status || err.status >= 500) {
        const recovered = await this._recoverAfterDisconnect(startedAt, this.job?.activeId);
        if (recovered) return this.job;
      }
      this.job = {
        id: null,
        title: "Personalised Briefing",
        status: "failed",
        progress_stage: "Failed",
        progress_percent: 0,
        error_message: err.message || "Generation failed",
        savingLocal: false,
      };
      this._notify();
      throw err;
    }
    requestDone = true;
    const pod = startRes.podcast;
    this.job = { ...pod, savingLocal: false };
    if (startRes.reused && pod.status === "completed") {
      showToast("Loaded your recent matching briefing");
    }
    this._notify();
    if (pod.status === "completed") {
      await this._finalizeCompleted(pod);
    } else if (pod.status === "pending" || pod.status === "processing") {
      this._schedulePoll();
    }
    return this.job;
  },

  /** After a dropped request: find the episode on the server and carry on following it. */
  async _recoverAfterDisconnect(startedAt, knownId) {
    try {
      const res = await apiRequest("/api/podcasts");
      const pods = res.podcasts || [];
      const pod =
        pods.find((p) => p.id === knownId) ||
        pods.find((p) => {
          // Server times are UTC without a zone marker.
          const t = String(p.created_at || "");
          return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(t) ? t : `${t}Z`).getTime() >= startedAt - 60000;
        });
      if (!pod || pod.status === "failed") return false;
      this.job = { ...pod, savingLocal: false };
      this._notify();
      if (pod.status === "completed") await this._finalizeCompleted(pod);
      else this._schedulePoll();
      return true;
    } catch (_) {
      return false;
    }
  },

  async resumeIfPending() {
    if (!navigator.onLine || !appState.user) return;
    try {
      const res = await apiRequest("/api/podcasts");
      const active = (res.podcasts || []).find((p) => p.status === "pending" || p.status === "processing");
      if (active) {
        this.job = { ...active, savingLocal: false };
        this._notify();
        this._schedulePoll();
      }
    } catch (_) {}
  },

  _schedulePoll() {
    if (this.pollTimer) clearTimeout(this.pollTimer);
    this.pollTimer = setTimeout(() => this._pollOnce(), 1200);
  },

  async _pollOnce() {
    if (!this.job) return;
    try {
      const res = await apiRequest(`/api/podcasts/${this.job.id}`);
      const pod = res.podcast;
      this.job = { ...pod, savingLocal: false };
      this._notify();

      if (pod.status === "pending" || pod.status === "processing") {
        this._schedulePoll();
      } else if (pod.status === "completed") {
        await this._finalizeCompleted(pod);
      } else if (pod.status === "failed") {
        showToast(pod.error_message || "Podcast generation failed", 5000);
      }
    } catch (err) {
      this._schedulePoll();
    }
  },

  async _finalizeCompleted(pod) {
    this.job = { ...pod, savingLocal: true };
    this._notify();
    try {
      if (pod.audio_url) {
        const blob = await fetchAudioBlob(pod.audio_url);
        await savePodcastLocally(pod, blob);
      }
      this.job = { ...pod, savingLocal: false };
      this._notify();
      // Never start playing on its own: the banner and Today card offer "Listen" when the user is ready.
      showToast(`“${pod.title}” is ready. Tap Listen to play.`);
    } catch (err) {
      this.job = { ...pod, savingLocal: false };
      this._notify();
      showToast(`Ready on server (local cache skipped: ${err.message})`);
    }
  },

  dismiss() {
    if (this.pollTimer) {
      clearTimeout(this.pollTimer);
      this.pollTimer = null;
    }
    this.job = null;
    this._notify();
  },
};

function updateOnlineBadges() {
  const online = navigator.onLine;
  const pill = document.getElementById("offline-indicator");
  const txt = document.getElementById("offline-indicator-text");
  const mob = document.getElementById("mobile-net-badge");
  if (pill && txt) {
    pill.className = `status-pill ${online ? "online" : "offline"}`;
    txt.textContent = online ? "Online" : "Offline Mode";
  }
  if (mob) mob.classList.toggle("hidden", online);
}

window.addEventListener("online", updateOnlineBadges);
window.addEventListener("offline", updateOnlineBadges);

function setShellVisibility(authenticated) {
  document.getElementById("app-sidebar")?.classList.toggle("hidden", !authenticated);
  document.getElementById("mobile-header")?.classList.toggle("hidden", !authenticated);
  document.getElementById("mobile-bottom-nav")?.classList.toggle("hidden", !authenticated);
  if (!authenticated) {
    document.getElementById("mobile-backdrop")?.classList.add("hidden");
    document.getElementById("app-sidebar")?.classList.remove("open");
  }
  if (authenticated && appState.user) {
    const initial = (appState.user.name || "U")[0].toUpperCase();
    document.getElementById("sidebar-user-name").textContent = appState.user.name;
    document.getElementById("sidebar-user-avatar").textContent = initial;
    const mobAvatar = document.getElementById("mobile-user-avatar");
    if (mobAvatar) mobAvatar.textContent = initial;
  }
  document.body.classList.toggle("is-authed", authenticated);
  cue.setVisible(authenticated);
}

const NAV_GROUP = {
  dashboard: "dashboard",
  generate: "dashboard",
  player: "dashboard",
  discover: "discover",
  story: "discover",
  "my-podcasts": "my-podcasts",
  "my-deep-dives": "my-podcasts",
  "deep-dive": "my-podcasts",
  settings: "settings",
  onboarding: "settings",
};

function updateActiveNav(route) {
  const group = NAV_GROUP[route] || route;
  document.querySelectorAll(".nav-item, .mob-nav-btn").forEach((el) => {
    const on = el.dataset.nav === group;
    el.classList.toggle("active", on);
    if (on) el.setAttribute("aria-current", "page");
    else el.removeAttribute("aria-current");
  });
  document.getElementById("app-sidebar")?.classList.remove("open");
  document.getElementById("mobile-backdrop")?.classList.add("hidden");
}

export async function navigate(route, ctx = {}) {
  appState.route = route;
  appState.routeCtx = ctx;

  if (appState.playerUnsub) {
    appState.playerUnsub();
    appState.playerUnsub = null;
  }
  if (appState.genUnsub) {
    appState.genUnsub();
    appState.genUnsub = null;
  }

  const authenticated = Boolean(appState.user);
  setShellVisibility(authenticated && route !== "landing");
  updateActiveNav(route);

  const container = document.getElementById("view-container");
  window.scrollTo({ top: 0 });
  if (!authenticated && route !== "landing") {
    route = "landing";
  }
  container.innerHTML = `<div class="view-loading" role="status" aria-label="Loading"><span></span><span></span><span></span></div>`;

  switch (route) {
    case "landing":
      renderLanding(container);
      break;
    case "onboarding":
      renderPreferencesFormView(container, { isOnboarding: true });
      break;
    case "dashboard":
      await renderDashboard(container);
      break;
    case "generate":
      renderGeneratePodcastView(container);
      break;
    case "player":
      await renderPlayerView(container);
      break;
    case "story":
      await renderStoryDetailView(container, ctx);
      break;
    case "deep-dive":
      await renderDeepDiveView(container, ctx, {
        navigate,
        playEpisode,
        voices: appState.options?.voices || [],
      });
      break;
    case "my-podcasts":
      await renderMyPodcastsView(container, { navigate, playEpisode });
      break;
    case "my-deep-dives":
      await renderMyDeepDivesView(container, { navigate });
      break;
    case "discover":
      await renderDiscoverNewsView(container);
      break;
    case "settings":
      await renderSettingsView(container);
      break;
    default:
      await renderDashboard(container);
  }
}

async function playEpisode(podcastOrId) {
  try {
    await player.loadPodcast(podcastOrId, true);
    await navigate("player");
  } catch (err) {
    showToast(err.message);
  }
}

function playVoicePreview(voiceId) {
  if (!voiceId) return;
  appState.previewAudio.pause();
  appState.previewAudio.src = `/api/voices/preview?voice=${encodeURIComponent(voiceId)}`;
  appState.previewAudio.play().catch(() => showToast("Voice preview unavailable offline"));
}

/* ==================== 1. LANDING PAGE ==================== */
function renderLanding(container) {
  setShellVisibility(false);
  container.innerHTML = `
    <div class="landing-wrap">
      <div>
        <div class="badge badge-teal" style="margin-bottom:0.85rem;">AI-POWERED PERSONALISED NEWS AUDIO</div>
        <h1 class="landing-hero-title">
          Listen when you want.<br/>
          <span class="gradient-text">Explore when you're curious.</span><br/>
          Go deeper when it matters.
        </h1>
        <p style="color:var(--text-secondary); font-size:1.05rem; max-width:560px;">
          Newscast collects multi-source reporting, removes repetitive noise, generates a tailored daily podcast with real voices, synchronises live news cards & transcripts, and builds on-demand deep dives stored locally on your device.
        </p>
        <div class="landing-features">
          <div class="landing-feature-item"><strong>Synchronised Cards & Transcript</strong><br/><span style="color:var(--text-secondary);">Follow narration line by line or click to jump.</span></div>
          <div class="landing-feature-item"><strong>Voice Commands & AI Q&A</strong><br/><span style="color:var(--text-secondary);">Pause & ask questions grounded in cited sources.</span></div>
          <div class="landing-feature-item"><strong>On-Demand Deep Dives</strong><br/><span style="color:var(--text-secondary);">Turn any story into a full article or 15-min podcast.</span></div>
          <div class="landing-feature-item"><strong>Offline Local-First Library</strong><br/><span style="color:var(--text-secondary);">Saved in IndexedDB & OPFS on your device.</span></div>
        </div>
      </div>

      <div class="hero-card">
        <div class="auth-tabs">
          <button id="tab-login" class="auth-tab active">Sign In</button>
          <button id="tab-register" class="auth-tab">Create Account</button>
        </div>

        <form id="auth-form">
          <div id="auth-name-group" class="form-group hidden">
            <label class="form-label">Your Name</label>
            <input id="auth-name" class="input" type="text" placeholder="Alex Rivera" />
          </div>
          <div class="form-group">
            <label class="form-label">Email Address</label>
            <input id="auth-email" class="input" type="email" required placeholder="you@example.com" />
          </div>
          <div class="form-group">
            <label class="form-label">Password</label>
            <input id="auth-password" class="input" type="password" required minlength="6" placeholder="At least 6 characters" />
          </div>
          <div id="auth-error" style="color:var(--danger); font-size:0.85rem; margin-bottom:0.75rem;"></div>
          <button id="auth-submit-btn" type="submit" class="btn btn-primary" style="width:100%;">Sign In to Newscast</button>
        </form>
        <div id="google-auth-section" class="google-auth-section hidden">
          <div class="auth-divider"><span>OR</span></div>
          <div id="google-signin-button"></div>
          <div id="google-auth-error" class="google-auth-error" role="alert"></div>
        </div>
      </div>
    </div>
  `;

  let mode = "login";
  const tabLogin = container.querySelector("#tab-login");
  const tabReg = container.querySelector("#tab-register");
  const nameGroup = container.querySelector("#auth-name-group");
  const submitBtn = container.querySelector("#auth-submit-btn");
  const errEl = container.querySelector("#auth-error");

  const setMode = (next) => {
    mode = next;
    errEl.textContent = "";
    tabLogin.classList.toggle("active", mode === "login");
    tabReg.classList.toggle("active", mode === "register");
    nameGroup.classList.toggle("hidden", mode === "login");
    submitBtn.textContent = mode === "login" ? "Sign In to Newscast" : "Create Account & Personalise";
  };

  tabLogin.onclick = () => setMode("login");
  tabReg.onclick = () => setMode("register");

  container.querySelector("#auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    errEl.textContent = "";
    const email = container.querySelector("#auth-email").value.trim();
    const password = container.querySelector("#auth-password").value;
    const name = container.querySelector("#auth-name").value.trim();

    submitBtn.disabled = true;
    try {
      const endpoint = mode === "login" ? "/api/auth/login" : "/api/auth/register";
      const body = mode === "login" ? { email, password } : { name, email, password };
      const res = await apiRequest(endpoint, { method: "POST", body: JSON.stringify(body) });
      await completeAuthentication(res.user, res.token);
    } catch (err) {
      errEl.textContent = err.message;
      submitBtn.disabled = false;
    }
  });

  setupGoogleSignIn(container);
}

async function completeAuthentication(user, token) {
  setAuthToken(token);
  appState.user = user;
  await loadPreferences();
  if (!appState.user.onboarding_completed) {
    await navigate("onboarding");
  } else {
    await navigate("dashboard");
  }
}

function loadGoogleIdentityServices() {
  if (window.google?.accounts?.id) return Promise.resolve();
  if (!googleIdentityScriptPromise) {
    googleIdentityScriptPromise = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "https://accounts.google.com/gsi/client";
      script.async = true;
      script.defer = true;
      script.onload = resolve;
      script.onerror = () => {
        googleIdentityScriptPromise = null;
        reject(new Error("Google sign-in could not be loaded. Please use email and password."));
      };
      document.head.appendChild(script);
    });
  }
  return googleIdentityScriptPromise;
}

async function setupGoogleSignIn(container) {
  const section = container.querySelector("#google-auth-section");
  const button = container.querySelector("#google-signin-button");
  const error = container.querySelector("#google-auth-error");
  try {
    const config = await apiRequest("/api/auth/google/config");
    if (!config.client_id) return;

    await loadGoogleIdentityServices();
    if (!container.contains(section) || !window.google?.accounts?.id) return;

    section.classList.remove("hidden");
    window.google.accounts.id.initialize({
      client_id: config.client_id,
      callback: async (response) => {
        error.textContent = "";
        if (!response?.credential) {
          error.textContent = "Google sign-in could not be verified. Please try again.";
          return;
        }
        try {
          const result = await apiRequest("/api/auth/google", {
            method: "POST",
            body: JSON.stringify({ credential: response.credential }),
          });
          await completeAuthentication(result.user, result.token);
        } catch (err) {
          error.textContent = err.message || "Google sign-in failed. Please try again.";
        }
      },
    });
    window.google.accounts.id.renderButton(button, {
      theme: "outline",
      size: "large",
      text: "continue_with",
      shape: "rectangular",
      width: Math.min(360, Math.max(220, Math.floor(section.clientWidth))),
    });
  } catch (err) {
    if (err.message?.includes("Google sign-in could not be loaded")) {
      section.classList.remove("hidden");
      error.textContent = err.message;
    }
  }
}

async function loadPreferences() {
  if (!navigator.onLine) return;
  try {
    const res = await apiRequest("/api/preferences");
    appState.preferences = res.preferences;
    appState.options = res.options;
  } catch (_) {}
}

/* ==================== 2. ONBOARDING & 11. PREFERENCES FORM ==================== */
function renderPreferencesFormView(container, { isOnboarding = false, layout = "page" } = {}) {
  const prefs = appState.preferences || {
    topics: ["Technology", "Artificial Intelligence", "World Affairs"],
    geo_coverage: { cities: [], states: [], countries: ["Worldwide"], worldwide: true },
    podcast_duration_minutes: 5,
    preferred_voice: "en-US-AndrewNeural",
    preferred_language: "English",
    narration_style: "Conversational",
    news_freshness_hours: 48,
    excluded_topics: [],
  };
  const opts = appState.options || {
    topics: [
      "Technology", "Artificial Intelligence", "Cybersecurity", "Science",
      "Business and Finance", "Politics", "World Affairs", "India News",
      "Sports", "Entertainment", "Health", "Environment", "Startups",
    ],
    voices: [{ id: "en-US-AndrewNeural", name: "Andrew", accent: "US English", gender: "Male", description: "Warm news anchor" }],
    narration_styles: ["Conversational", "Executive Briefing", "Investigative", "Accessible & Simple"],
    languages: ["English", "English (UK)", "English (India)"],
    duration_presets: [3, 5, 10, 15],
  };

  const selectedTopics = new Set(prefs.topics || []);
  const presets = opts.duration_presets || [3, 5, 10, 15];
  const isCustomDur = !presets.includes(Number(prefs.podcast_duration_minutes));

  const topicsBlock = `
      <div class="chip-grid" id="pref-topics-grid">
        ${Array.from(new Set([...opts.topics, ...(prefs.topics || [])]))
          .map(
            (t) => `<button type="button" class="chip pref-topic-chip ${selectedTopics.has(t) ? "selected" : ""}" data-topic="${escapeHtml(t)}">${escapeHtml(t)}</button>`
          )
          .join("")}
      </div>
      <div style="display:flex; gap:0.5rem; margin-top:0.85rem; max-width:440px;">
        <input id="pref-custom-topic-input" class="input" type="text" placeholder="Add your own (e.g. F1, Quantum Computing)" />
        <button type="button" id="pref-add-topic-btn" class="btn btn-secondary btn-sm">+ Add</button>
      </div>`;
  const geoBlock = `
        <div class="form-group">
          <label style="display:flex; align-items:center; gap:0.5rem; cursor:pointer;">
            <input type="checkbox" id="pref-geo-worldwide" ${prefs.geo_coverage?.worldwide ? "checked" : ""} />
            <span>Worldwide coverage</span>
          </label>
        </div>
        <div class="form-group">
          <label class="form-label">Countries (comma-separated)</label>
          <input id="pref-geo-countries" class="input" type="text" value="${escapeHtml((prefs.geo_coverage?.countries || []).join(", "))}" placeholder="India, United States, UK" />
        </div>
        <div class="form-group">
          <label class="form-label">States / Regions (comma-separated)</label>
          <input id="pref-geo-states" class="input" type="text" value="${escapeHtml((prefs.geo_coverage?.states || []).join(", "))}" placeholder="California, Karnataka" />
        </div>
        <div class="form-group" style="margin-bottom:0;">
          <label class="form-label">Cities (comma-separated)</label>
          <input id="pref-geo-cities" class="input" type="text" value="${escapeHtml((prefs.geo_coverage?.cities || []).join(", "))}" placeholder="Bengaluru, London, New York" />
        </div>`;
  const durationBlock = `
        <div class="form-group">
          <label class="form-label">Default length</label>
          <div class="chip-grid" id="pref-dur-chips">
            ${presets
              .map(
                (d) => `<button type="button" class="chip pref-dur-chip ${Number(prefs.podcast_duration_minutes) === d ? "selected" : ""}" data-dur="${d}">${d} min</button>`
              )
              .join("")}
            <button type="button" class="chip pref-dur-chip ${isCustomDur ? "selected" : ""}" data-dur="custom">Custom</button>
          </div>
          <div id="pref-custom-dur-wrap" class="${isCustomDur ? "" : "hidden"}" style="margin-top:0.65rem; max-width:200px;">
            <input id="pref-custom-dur" class="input" type="number" min="1" max="45" value="${Number(prefs.podcast_duration_minutes) || 8}" />
          </div>
        </div>
        <div class="form-group" style="margin-bottom:0;">
          <label class="form-label">Narration style</label>
          <select id="pref-style" class="select">
            ${opts.narration_styles
              .map((s) => `<option value="${escapeHtml(s)}" ${prefs.narration_style === s ? "selected" : ""}>${escapeHtml(s)}</option>`)
              .join("")}
          </select>
        </div>`;
  const langFreshBlock = `
        <div class="grid-2">
          <div class="form-group" style="margin-bottom:0;">
            <label class="form-label">Language</label>
            <select id="pref-lang" class="select">
              ${opts.languages
                .map((l) => `<option value="${escapeHtml(l)}" ${prefs.preferred_language === l ? "selected" : ""}>${escapeHtml(l)}</option>`)
                .join("")}
            </select>
          </div>
          <div class="form-group" style="margin-bottom:0;">
            <label class="form-label">How recent</label>
            <select id="pref-freshness" class="select">
              <option value="24" ${Number(prefs.news_freshness_hours) === 24 ? "selected" : ""}>Last 24 hours</option>
              <option value="48" ${Number(prefs.news_freshness_hours) === 48 ? "selected" : ""}>Last 48 hours</option>
              <option value="72" ${Number(prefs.news_freshness_hours) === 72 ? "selected" : ""}>Last 3 days</option>
              <option value="168" ${Number(prefs.news_freshness_hours) === 168 ? "selected" : ""}>Last 7 days</option>
            </select>
          </div>
        </div>`;
  const voiceBlock = `
      <div class="grid-3" id="pref-voice-grid">
        ${opts.voices
          .map(
            (v) => `
            <div class="card pref-voice-card ${prefs.preferred_voice === v.id ? "selected" : ""}" data-voice="${escapeHtml(v.id)}" style="cursor:pointer; border-color:${prefs.preferred_voice === v.id ? "var(--accent)" : "var(--border)"}; background:${prefs.preferred_voice === v.id ? "var(--accent-soft)" : "#121620"};">
              <div style="display:flex; justify-content:space-between; align-items:center;">
                <strong>${escapeHtml(v.name)}</strong>
                <span class="badge badge-muted">${escapeHtml(v.accent)}</span>
              </div>
              <p style="font-size:0.82rem; color:var(--text-secondary); margin:0.4rem 0 0.75rem;">${escapeHtml(v.description)}</p>
              <button type="button" class="btn btn-secondary btn-sm pref-preview-voice" data-voice="${escapeHtml(v.id)}">▶ Preview</button>
            </div>
          `
          )
          .join("")}
      </div>`;
  const excludeBlock = `
      <div class="form-group" style="margin-top:1.15rem; margin-bottom:0;">
        <label class="form-label">Topics or keywords to skip (comma-separated, optional)</label>
        <input id="pref-excluded" class="input" type="text" value="${escapeHtml((prefs.excluded_topics || []).join(", "))}" placeholder="e.g., celebrity gossip, crypto hype" />
      </div>`;

  const shortTopic = (t) => ({ "Artificial Intelligence": "AI", "Business and Finance": "Business", "World Affairs": "World", "India News": "India" })[t] || t;
  const topicList = prefs.topics || [];
  const voiceName = (opts.voices.find((v) => v.id === prefs.preferred_voice) || {}).name || "Andrew";
  const geo = prefs.geo_coverage || {};
  const places = [...(geo.cities || []), ...(geo.states || []), ...(geo.countries || []).filter((c) => c !== "Worldwide")];
  const freshLabel = { 24: "last 24 h", 48: "last 48 h", 72: "last 3 days", 168: "last 7 days" }[Number(prefs.news_freshness_hours)] || "recent";
  const section = (id, title, summary, body, open = false) => `
    <details class="pref-section" data-sec="${id}" ${open ? "open" : ""}>
      <summary><span class="pref-sec-title">${title}</span><span class="pref-sec-sum">${escapeHtml(summary)}</span></summary>
      <div class="pref-sec-body">${body}</div>
    </details>`;

  if (layout === "profile") {
    container.innerHTML = `
      ${section("topics", "Topics", topicList.slice(0, 3).map(shortTopic).join(", ") + (topicList.length > 3 ? ` +${topicList.length - 3}` : ""), topicsBlock)}
      ${section("length", "Length & style", `${prefs.podcast_duration_minutes || 5} min · ${prefs.narration_style || "Conversational"}`, durationBlock)}
      ${section("voice", "Voice", voiceName, voiceBlock)}
      ${section("coverage", "Coverage", `${geo.worldwide || !places.length ? "Worldwide" : places.slice(0, 2).join(", ")} · ${freshLabel}`, geoBlock + `<div style="margin-top:1rem">${langFreshBlock}</div>` + excludeBlock)}
      <div id="pref-savebar" class="pref-savebar hidden" role="region" aria-label="Unsaved changes">
        <span>You have unsaved changes</span>
        <button id="pref-save-btn" class="btn btn-primary btn-sm">Save</button>
      </div>`;
  } else {
    container.innerHTML = `
    <div class="page-header">
      <div>
        <h1>${isOnboarding ? "Personalise Your Newscast" : "News & Podcast Preferences"}</h1>
        <p class="page-subtitle">Choose topics, geographical coverage, duration, and narration voice. Editable anytime.</p>
      </div>
    </div>

    <div class="card" style="margin-bottom:1.25rem;">
      <h3>1. Default Topics of Interest</h3>
      <p style="color:var(--text-secondary); font-size:0.86rem; margin-top:0;">Set your default topics for daily briefings (you can still choose different topics before generating any episode).</p>
      ${topicsBlock}
    </div>

    <div class="grid-2" style="margin-bottom:1.25rem;">
      <div class="card">
        <h3>2. Geographical Coverage</h3>
        ${geoBlock}
      </div>
      <div class="card">
        <h3>3. Default Podcast Duration & Narration Style</h3>
        ${durationBlock}
        <div style="margin-top:1rem">${langFreshBlock}</div>
      </div>
    </div>

    <div class="card" style="margin-bottom:1.25rem;">
      <h3>4. Default Narration Voice & Preview</h3>
      ${voiceBlock}
      ${excludeBlock}
    </div>

    <div style="display:flex; gap:0.75rem;">
      <button id="pref-save-btn" class="btn btn-primary">${isOnboarding ? "Save & Enter Dashboard →" : "Save Preferences"}</button>
    </div>
  `;
  }

  // Profile layout: show the save bar once something changes.
  const markDirty = () => container.querySelector("#pref-savebar")?.classList.remove("hidden");
  if (layout === "profile") {
    container.addEventListener("input", markDirty);
    container.addEventListener("change", markDirty);
    container.addEventListener("click", (e) => {
      if (e.target.closest(".chip, .pref-voice-card, #pref-add-topic-btn") && !e.target.closest(".pref-preview-voice")) markDirty();
    });
  }

  let activeDuration = Number(prefs.podcast_duration_minutes) || 5;
  let activeVoice = prefs.preferred_voice || opts.voices[0]?.id;

  container.querySelectorAll(".pref-topic-chip").forEach((chip) => {
    chip.addEventListener("click", () => chip.classList.toggle("selected"));
  });

  const addPrefCustomTopic = () => {
    const input = container.querySelector("#pref-custom-topic-input");
    const val = (input?.value || "").trim();
    if (!val) return;
    const grid = container.querySelector("#pref-topics-grid");
    const existing = Array.from(grid.querySelectorAll(".pref-topic-chip")).find(
      (c) => c.dataset.topic.toLowerCase() === val.toLowerCase()
    );
    if (existing) {
      existing.classList.add("selected");
    } else {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip pref-topic-chip selected";
      btn.dataset.topic = val;
      btn.textContent = val;
      btn.addEventListener("click", () => btn.classList.toggle("selected"));
      grid.appendChild(btn);
    }
    input.value = "";
  };

  container.querySelector("#pref-add-topic-btn")?.addEventListener("click", addPrefCustomTopic);
  container.querySelector("#pref-custom-topic-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      addPrefCustomTopic();
    }
  });

  container.querySelectorAll(".pref-dur-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      container.querySelectorAll(".pref-dur-chip").forEach((c) => c.classList.remove("selected"));
      chip.classList.add("selected");
      const val = chip.dataset.dur;
      const customWrap = container.querySelector("#pref-custom-dur-wrap");
      if (val === "custom") {
        customWrap.classList.remove("hidden");
        activeDuration = Number(container.querySelector("#pref-custom-dur").value || 8);
      } else {
        customWrap.classList.add("hidden");
        activeDuration = Number(val);
      }
    });
  });

  container.querySelector("#pref-custom-dur")?.addEventListener("input", (e) => {
    activeDuration = Number(e.target.value || 8);
  });

  container.querySelectorAll(".pref-voice-card").forEach((card) => {
    card.addEventListener("click", (e) => {
      if (e.target.closest(".pref-preview-voice")) return;
      activeVoice = card.dataset.voice;
      container.querySelectorAll(".pref-voice-card").forEach((c) => {
        const sel = c.dataset.voice === activeVoice;
        c.style.borderColor = sel ? "var(--accent)" : "var(--border)";
        c.style.background = sel ? "var(--accent-soft)" : "#121620";
      });
    });
  });

  container.querySelectorAll(".pref-preview-voice").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      playVoicePreview(btn.dataset.voice);
    });
  });

  container.querySelector("#pref-save-btn").addEventListener("click", async () => {
    const topics = Array.from(container.querySelectorAll(".pref-topic-chip.selected")).map((el) => el.dataset.topic);
    if (!topics.length) {
      showToast("Please select at least one topic");
      return;
    }
    const splitList = (val) =>
      String(val || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);

    const payload = {
      topics,
      geo_coverage: {
        worldwide: container.querySelector("#pref-geo-worldwide").checked,
        countries: splitList(container.querySelector("#pref-geo-countries").value),
        states: splitList(container.querySelector("#pref-geo-states").value),
        cities: splitList(container.querySelector("#pref-geo-cities").value),
      },
      podcast_duration_minutes: activeDuration,
      preferred_voice: activeVoice,
      narration_style: container.querySelector("#pref-style").value,
      preferred_language: container.querySelector("#pref-lang").value,
      news_freshness_hours: Number(container.querySelector("#pref-freshness").value),
      excluded_topics: splitList(container.querySelector("#pref-excluded").value),
      complete_onboarding: isOnboarding,
    };

    try {
      const res = await apiRequest("/api/preferences", { method: "PUT", body: JSON.stringify(payload) });
      appState.preferences = res.preferences;
      appState.user = res.user;
      showToast("Preferences saved");
      if (isOnboarding) {
        await navigate("dashboard");
      } else if (layout === "profile") {
        renderPreferencesFormView(container, { layout });
      }
    } catch (err) {
      showToast(err.message);
    }
  });
}

/* ==================== 3. DASHBOARD ==================== */
async function renderDashboard(container) {
  const hour = new Date().getHours();
  const greeting = hour < 5 ? "Good evening" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const firstName = (appState.user?.name || "Listener").split(" ")[0];
  const dateLabel = new Date().toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
  const localPods = await listLocalPodcasts();
  const localDDs = await listLocalDeepDives();

  let podcasts = localPods;
  let deepDives = localDDs;
  // News can take seconds (live feed collection), so it loads after the page is shown.
  const newsPromise = navigator.onLine ? apiRequest("/api/news").catch(() => null) : Promise.resolve(null);

  if (navigator.onLine) {
    try {
      const [podRes, ddRes] = await Promise.all([apiRequest("/api/podcasts"), apiRequest("/api/deep-dives")]);
      const srvPods = podRes.podcasts || [];
      const map = new Map(srvPods.map((p) => [Number(p.id), p]));
      for (const l of localPods) map.set(Number(l.id), { ...(map.get(Number(l.id)) || {}), ...l });
      podcasts = Array.from(map.values()).sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
      deepDives = ddRes.deep_dives?.length ? ddRes.deep_dives : localDDs;
    } catch (_) {}
  }
  if (appState.route !== "dashboard") return;

  const prefs = appState.preferences || {};
  const topics = prefs.topics?.length ? prefs.topics : ["Technology", "Artificial Intelligence", "World Affairs"];
  const durMin = prefs.podcast_duration_minutes || 5;
  const voiceName = (appState.options?.voices || []).find((v) => v.id === prefs.preferred_voice)?.name || "Andrew";
  const playable = podcasts.filter((p) => p.status === "completed" || p.offline_available);
  const isToday = (p) => p?.created_at && new Date(p.created_at).toDateString() === new Date().toDateString();
  const todays = playable.find(isToday) || null;
  const recent = playable.filter((p) => p !== todays).slice(0, 4);
  const epLength = (p) => formatTime(p.actual_duration_seconds || (p.requested_duration_minutes || 5) * 60);

  container.innerHTML = `
    <section class="today-head">
      <div class="today-eyebrow">${escapeHtml(dateLabel)}</div>
      <h1>${greeting}, ${escapeHtml(firstName)}</h1>
    </section>

    <section id="today-card" class="today-card" aria-live="polite"></section>

    <button id="dash-cue-hint" class="cue-hint-card" type="button">
      <span class="cue-hint-orb" aria-hidden="true"></span>
      <span class="cue-hint-text">
        <strong>Try asking Cue: “Make a 10-minute podcast on AI and sports”</strong>
        <small>Cue can generate episodes, switch topics, make episodes about any story, control playback and answer any question.</small>
      </span>
      <span class="cue-hint-go">${icons.chevron(18)}</span>
    </button>

    ${
      recent.length
        ? `<section class="dash-section">
            <div class="section-head"><h2>Recent episodes</h2><button id="dash-all-pods" class="link-btn">Library ${icons.chevron(14)}</button></div>
            <div class="episode-list">
              ${recent
                .map(
                  (p) => `
                <button class="episode-row dash-play-pod" data-id="${p.id}">
                  <span class="episode-play">${icons.play(14)}</span>
                  <span class="episode-text">
                    <span class="episode-title">${escapeHtml(p.title)}</span>
                    <span class="episode-meta">${new Date(p.created_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })} · ${epLength(p)}${p.offline_available ? " · Offline" : ""}</span>
                  </span>
                </button>`
                )
                .join("")}
            </div>
          </section>`
        : ""
    }

    <section class="dash-section">
      <div class="section-head"><h2>Top stories</h2><button id="dash-more-news" class="link-btn">All news ${icons.chevron(14)}</button></div>
      <div id="dash-stories">
        <div class="story-rail">${'<div class="story-card skeleton"><div class="story-img"></div><div class="story-body"><i></i><i></i><i></i></div></div>'.repeat(3)}</div>
      </div>
    </section>

    ${
      deepDives.length
        ? `<section class="dash-section">
            <div class="section-head"><h2>Your deep dives</h2><button id="dash-all-dds" class="link-btn">See all ${icons.chevron(14)}</button></div>
            <div class="episode-list">
              ${deepDives
                .slice(0, 3)
                .map(
                  (d) => `
                <button class="episode-row dash-open-dd" data-id="${d.id}">
                  <span class="episode-play alt">❖</span>
                  <span class="episode-text">
                    <span class="episode-title">${escapeHtml(d.title)}</span>
                    <span class="episode-meta">${escapeHtml(d.depth_level || "")} · ${d.source_count || 0} sources</span>
                  </span>
                </button>`
                )
                .join("")}
            </div>
          </section>`
        : ""
    }
  `;

  const card = container.querySelector("#today-card");
  const renderTodayCard = (job) => {
    if (!card.isConnected) return;
    const working = job && (job.status === "pending" || job.status === "processing" || job.savingLocal);
    if (working) {
      const pct = job.savingLocal ? 96 : job.progress_percent || 8;
      card.innerHTML = `
        <div class="today-badge working">Making your briefing</div>
        <h2>${escapeHtml(job.title || "Today's briefing")}</h2>
        <p class="today-meta">${escapeHtml(job.savingLocal ? "Saving to your device…" : job.progress_stage || "Collecting the news…")}</p>
        <div class="progress-bar"><div class="progress-bar-fill" style="width:${pct}%"></div></div>
        <p class="today-foot">You can keep browsing. I'll let you know when it's ready.</p>`;
      return;
    }
    if (job && job.status === "completed" && !job.savingLocal && isToday(job) && (!todays || Number(todays.id) !== Number(job.id))) {
      navigate("dashboard");
      return;
    }
    if (todays) {
      card.innerHTML = `
        <div class="today-badge ready">Today's briefing is ready</div>
        <h2>${escapeHtml(todays.title)}</h2>
        <p class="today-meta">${epLength(todays)} · ${escapeHtml(todays.description || "Story cards, live transcript and voice Q&A")}</p>
        <div class="today-actions">
          <button id="dash-play-today" class="btn btn-primary btn-lg">${icons.play(16)} Play briefing</button>
          <button id="dash-custom-gen" class="btn btn-secondary btn-lg">Make another</button>
        </div>`;
    } else {
      card.innerHTML = `
        <div class="today-badge">Today's briefing</div>
        <h2>Your ${durMin}-minute news briefing</h2>
        <div class="today-topics">${topics.slice(0, 5).map((t) => `<span class="badge badge-accent">${escapeHtml(t)}</span>`).join("")}${topics.length > 5 ? `<span class="badge badge-muted">+${topics.length - 5}</span>` : ""}</div>
        <p class="today-meta">Read by ${escapeHtml(voiceName)} · from your saved settings</p>
        ${job && job.status === "failed" ? `<p class="today-error">Last attempt failed: ${escapeHtml(job.error_message || "unknown error")}</p>` : ""}
        <div class="today-actions">
          <button id="dash-generate-now" class="btn btn-primary btn-lg">${icons.sparkle(16)} Generate now</button>
          <button id="dash-custom-gen" class="btn btn-secondary btn-lg">Customise</button>
        </div>`;
    }
    card.querySelector("#dash-play-today")?.addEventListener("click", () => playEpisode(todays.id));
    card.querySelector("#dash-custom-gen")?.addEventListener("click", () => navigate("generate"));
    card.querySelector("#dash-generate-now")?.addEventListener("click", async (e) => {
      e.currentTarget.disabled = true;
      try {
        await startBriefing({});
      } catch (err) {
        showToast(err.message, 5000);
      }
    });
  };
  renderTodayCard(generationManager.job);
  appState.genUnsub = generationManager.subscribe(renderTodayCard);

  container.querySelector("#dash-cue-hint")?.addEventListener("click", () => {
    cue.show();
    cue.listen();
  });
  container.querySelector("#dash-more-news")?.addEventListener("click", () => navigate("discover"));
  container.querySelector("#dash-all-pods")?.addEventListener("click", () => navigate("my-podcasts"));
  container.querySelector("#dash-all-dds")?.addEventListener("click", () => navigate("my-deep-dives"));
  container.querySelectorAll(".dash-play-pod").forEach((b) => (b.onclick = () => playEpisode(Number(b.dataset.id))));
  container.querySelectorAll(".dash-open-dd").forEach((b) => (b.onclick = () => navigate("deep-dive", { sessionId: Number(b.dataset.id) })));

  const storiesEl = container.querySelector("#dash-stories");
  newsPromise.then((newsRes) => {
    if (!storiesEl.isConnected) return;
    const stories = (newsRes?.stories || []).slice(0, 6);
    if (!stories.length) {
      storiesEl.innerHTML = `<div class="card empty-card"><p>${navigator.onLine ? "No stories yet." : "You're offline."} Open News to fetch the latest reporting.</p></div>`;
      return;
    }
    storiesEl.innerHTML = `<div class="story-rail">
      ${stories
        .map(
          (s) => `
        <article class="story-card dash-story-card" data-id="${s.id}" tabindex="0">
          ${storyImage(s.image_url, s.category)}
          <div class="story-body">
            <div class="story-meta"><span class="badge badge-accent">${escapeHtml(s.category)}</span><span>${s.source_count} source${s.source_count === 1 ? "" : "s"}</span></div>
            <h3>${escapeHtml(s.title)}</h3>
            <p>${escapeHtml((s.summary || "").slice(0, 120))}${(s.summary || "").length > 120 ? "…" : ""}</p>
            <button class="btn btn-ghost btn-sm dash-dd-story" data-id="${s.id}" data-title="${escapeHtml(s.title)}">❖ Deep dive</button>
          </div>
        </article>`
        )
        .join("")}
    </div>`;

    storiesEl.querySelectorAll(".dash-story-card").forEach((el) => {
      const open = () => navigate("story", { clusterId: Number(el.dataset.id) });
      el.addEventListener("click", (e) => {
        if (e.target.closest(".dash-dd-story")) return;
        open();
      });
      el.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && e.target === el) open();
      });
    });
    storiesEl.querySelectorAll(".dash-dd-story").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        navigate("deep-dive", { clusterId: Number(btn.dataset.id), title: btn.dataset.title });
      });
    });
  });
}

/* Picture for a story card, or a category-coloured placeholder when the story has none (or it fails to load). */
const FALLBACK_HUES = { Technology: 228, "Artificial Intelligence": 262, Sports: 145, Politics: 0, "World Affairs": 200, "Business and Finance": 40, Science: 175, Health: 330, Environment: 120, Entertainment: 300, Cybersecurity: 190 };
function storyFallback(category) {
  const cat = category || "News";
  const hue = FALLBACK_HUES[cat] ?? [...cat].reduce((h, ch) => (h * 31 + ch.charCodeAt(0)) % 360, 7);
  return `<div class="story-img img-fallback" style="--h:${hue}"><span>${escapeHtml(cat)}</span></div>`;
}
function storyImage(url, category) {
  if (!url) return storyFallback(category);
  return `<img class="story-img" src="${escapeHtml(url)}" alt="" loading="lazy" referrerpolicy="no-referrer" data-cat="${escapeHtml(category || "")}" onerror="window.__storyImgFallback(this)" />`;
}
window.__storyImgFallback = (img) => {
  img.outerHTML = storyFallback(img.dataset.cat);
};

/* Start a briefing from anywhere (dashboard one-tap, Cue). Unset fields use saved defaults on the server. */
async function startBriefing({ topics, focus, duration_minutes, voice, force } = {}) {
  const payload = {};
  if (focus) payload.focus = focus;
  else if (Array.isArray(topics) && topics.length) payload.topics = topics;
  if (duration_minutes) payload.duration_minutes = duration_minutes;
  if (voice) payload.voice = voice;
  if (force) payload.force = true;
  return generationManager.start(payload);
}

async function playLatestEpisode() {
  const st = player.getState();
  if (st.podcast) {
    player.play();
    return true;
  }
  let pods = await listLocalPodcasts();
  if (!pods.length && navigator.onLine) {
    try {
      const res = await apiRequest("/api/podcasts");
      pods = (res.podcasts || []).filter((p) => p.status === "completed");
    } catch (_) {}
  }
  pods.sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
  if (!pods.length) return false;
  await player.loadPodcast(pods[0].id, true);
  await navigate("player");
  return true;
}

/* ==================== 4. PODCAST GENERATION ==================== */
function renderGeneratePodcastView(container) {
  const prefs = appState.preferences || {};
  const allTopics = appState.options?.topics || [
    "Technology", "Artificial Intelligence", "Cybersecurity", "Science",
    "Business and Finance", "Politics", "World Affairs", "India News",
    "Sports", "Entertainment", "Health", "Environment", "Startups",
  ];
  const defaultTopics = prefs.topics?.length ? prefs.topics : ["Technology", "Artificial Intelligence", "World Affairs"];
  const voices = appState.options?.voices || [{ id: "en-US-AndrewNeural", name: "Andrew", accent: "US English" }];
  const presets = [3, 5, 10, 15];
  const defaultDur = Number(prefs.podcast_duration_minutes || 5);
  const defaultVoiceId = prefs.preferred_voice || voices[0]?.id || "en-US-AndrewNeural";
  const defaultVoiceMeta = voices.find((v) => v.id === defaultVoiceId) || voices[0];

  container.innerHTML = `
    <div class="page-header">
      <div>
        <h1>Generate Personalised Podcast</h1>
        <p class="page-subtitle">Use your saved Settings defaults or customise topics, duration, and voice just for this episode.</p>
      </div>
    </div>

    <div class="hero-card" style="max-width:820px;">
      <!-- 1. Topics Mode -->
      <div class="form-group">
        <label class="form-label">1. Topics for This Episode</label>
        <div class="chip-grid" style="margin-bottom:0.65rem;">
          <button type="button" class="chip selected gen-mode-btn" data-group="topics" data-mode="default">
            ✓ Use Default Topics (${defaultTopics.length})
          </button>
          <button type="button" class="chip gen-mode-btn" data-group="topics" data-mode="custom">
            ✎ Choose Different Topics
          </button>
        </div>
        <div id="gen-topics-default-box" class="chip-grid" style="padding:0.65rem 0.85rem; background:#121620; border:1px solid var(--border); border-radius:10px;">
          ${defaultTopics.map((t) => `<span class="badge badge-accent">${escapeHtml(t)}</span>`).join("")}
        </div>
        <div id="gen-topics-custom-box" class="hidden" style="padding:0.75rem; background:#121620; border:1px solid var(--border-strong); border-radius:10px;">
          <div id="gen-topics-custom-grid" class="chip-grid">
            ${Array.from(new Set([...allTopics, ...defaultTopics]))
              .map(
                (t) => `<button type="button" class="chip gen-topic-chip ${defaultTopics.includes(t) ? "selected" : ""}" data-topic="${escapeHtml(t)}">${escapeHtml(t)}</button>`
              )
              .join("")}
          </div>
          <div style="display:flex; gap:0.5rem; margin-top:0.75rem; max-width:440px;">
            <input id="gen-custom-topic-input" class="input" type="text" placeholder="Add custom topic for this episode..." />
            <button type="button" id="gen-add-topic-btn" class="btn btn-secondary btn-sm">+ Add</button>
          </div>
        </div>
      </div>

      <!-- 2. Duration Mode -->
      <div class="form-group">
        <label class="form-label">2. Episode Duration</label>
        <div class="chip-grid" style="margin-bottom:0.65rem;">
          <button type="button" class="chip selected gen-mode-btn" data-group="duration" data-mode="default">
            ✓ Use Default Duration (${defaultDur} min)
          </button>
          <button type="button" class="chip gen-mode-btn" data-group="duration" data-mode="custom">
            ✎ Choose Different Duration
          </button>
        </div>
        <div id="gen-dur-custom-box" class="hidden" style="padding:0.75rem; background:#121620; border:1px solid var(--border-strong); border-radius:10px;">
          <div class="chip-grid" id="gen-dur-chips">
            ${presets.map((d) => `<button type="button" class="chip gen-dur-chip ${defaultDur === d ? "selected" : ""}" data-dur="${d}">${d} minutes</button>`).join("")}
            <button type="button" class="chip gen-dur-chip ${!presets.includes(defaultDur) ? "selected" : ""}" data-dur="custom">Custom</button>
          </div>
          <div id="gen-custom-wrap" class="${!presets.includes(defaultDur) ? "" : "hidden"}" style="margin-top:0.6rem; max-width:200px;">
            <input id="gen-custom-dur" class="input" type="number" min="1" max="45" value="${defaultDur}" />
          </div>
        </div>
      </div>

      <!-- 3. Voice Mode -->
      <div class="form-group">
        <label class="form-label">3. Narration Voice</label>
        <div class="chip-grid" style="margin-bottom:0.65rem;">
          <button type="button" class="chip selected gen-mode-btn" data-group="voice" data-mode="default">
            ✓ Use Default Voice (${escapeHtml(defaultVoiceMeta?.name || defaultVoiceId)} · ${escapeHtml(defaultVoiceMeta?.accent || "")})
          </button>
          <button type="button" class="chip gen-mode-btn" data-group="voice" data-mode="custom">
            ✎ Choose Different Voice
          </button>
        </div>
        <div id="gen-voice-default-box" style="display:flex; align-items:center; justify-content:space-between; gap:0.65rem; padding:0.65rem 0.85rem; background:#121620; border:1px solid var(--border); border-radius:10px;">
          <span style="font-size:0.9rem;">${escapeHtml(defaultVoiceMeta?.name || defaultVoiceId)} (${escapeHtml(defaultVoiceMeta?.accent || "English")})</span>
          <button id="gen-default-voice-preview" type="button" class="btn btn-secondary btn-sm">▶ Preview</button>
        </div>
        <div id="gen-voice-custom-box" class="hidden" style="display:flex; gap:0.55rem; align-items:center; padding:0.75rem; background:#121620; border:1px solid var(--border-strong); border-radius:10px;">
          <select id="gen-voice-select" class="select">
            ${voices.map((v) => `<option value="${escapeHtml(v.id)}" ${defaultVoiceId === v.id ? "selected" : ""}>${escapeHtml(v.name)} (${escapeHtml(v.accent)})</option>`).join("")}
          </select>
          <button id="gen-voice-preview" type="button" class="btn btn-secondary btn-sm">▶ Preview</button>
        </div>
      </div>

      <div class="form-group">
        <label style="display:flex; align-items:center; gap:0.5rem; cursor:pointer; font-size:0.88rem; color:var(--text-secondary);">
          <input type="checkbox" id="gen-force-fresh" />
          <span>Force fresh episode generation (even if a matching briefing was just created)</span>
        </label>
      </div>

      <div id="gen-progress-box" class="hidden" style="margin:1.25rem 0;">
        <div style="display:flex; justify-content:space-between; font-size:0.88rem; margin-bottom:0.4rem;">
          <span id="gen-stage-text">Initializing...</span>
          <span id="gen-pct-text">0%</span>
        </div>
        <div class="progress-bar"><div id="gen-progress-fill" class="progress-bar-fill" style="width:5%"></div></div>
      </div>

      <div style="display:flex; gap:0.75rem; flex-wrap:wrap;">
        <button id="gen-start-btn" class="btn btn-primary">✦ Generate Daily Podcast</button>
        <button id="gen-prefs-btn" class="btn btn-ghost">Edit Default Settings</button>
      </div>
    </div>
  `;

  const modeState = { topics: "default", duration: "default", voice: "default" };
  let customDur = defaultDur;

  container.querySelectorAll(".gen-mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const grp = btn.dataset.group;
      const mode = btn.dataset.mode;
      modeState[grp] = mode;

      container.querySelectorAll(`.gen-mode-btn[data-group="${grp}"]`).forEach((b) => {
        b.classList.toggle("selected", b.dataset.mode === mode);
      });

      if (grp === "topics") {
        container.querySelector("#gen-topics-default-box").classList.toggle("hidden", mode !== "default");
        container.querySelector("#gen-topics-custom-box").classList.toggle("hidden", mode !== "custom");
      } else if (grp === "duration") {
        container.querySelector("#gen-dur-custom-box").classList.toggle("hidden", mode !== "custom");
      } else if (grp === "voice") {
        container.querySelector("#gen-voice-default-box").classList.toggle("hidden", mode !== "default");
        container.querySelector("#gen-voice-custom-box").classList.toggle("hidden", mode !== "custom");
      }
    });
  });

  container.querySelectorAll(".gen-topic-chip").forEach((chip) => {
    chip.addEventListener("click", () => chip.classList.toggle("selected"));
  });

  const addGenCustomTopic = () => {
    const input = container.querySelector("#gen-custom-topic-input");
    const val = (input?.value || "").trim();
    if (!val) return;
    const grid = container.querySelector("#gen-topics-custom-grid");
    const existing = Array.from(grid.querySelectorAll(".gen-topic-chip")).find(
      (c) => c.dataset.topic.toLowerCase() === val.toLowerCase()
    );
    if (existing) {
      existing.classList.add("selected");
    } else {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip gen-topic-chip selected";
      btn.dataset.topic = val;
      btn.textContent = val;
      btn.addEventListener("click", () => btn.classList.toggle("selected"));
      grid.appendChild(btn);
    }
    input.value = "";
  };

  container.querySelector("#gen-add-topic-btn")?.addEventListener("click", addGenCustomTopic);
  container.querySelector("#gen-custom-topic-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      addGenCustomTopic();
    }
  });

  container.querySelectorAll(".gen-dur-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      container.querySelectorAll(".gen-dur-chip").forEach((c) => c.classList.remove("selected"));
      chip.classList.add("selected");
      const val = chip.dataset.dur;
      const cw = container.querySelector("#gen-custom-wrap");
      if (val === "custom") {
        cw.classList.remove("hidden");
        customDur = Number(container.querySelector("#gen-custom-dur").value || 7);
      } else {
        cw.classList.add("hidden");
        customDur = Number(val);
      }
    });
  });

  container.querySelector("#gen-custom-dur")?.addEventListener("input", (e) => {
    customDur = Number(e.target.value || 7);
  });

  container.querySelector("#gen-default-voice-preview")?.addEventListener("click", () => {
    playVoicePreview(defaultVoiceId);
  });
  container.querySelector("#gen-voice-preview")?.addEventListener("click", () => {
    playVoicePreview(container.querySelector("#gen-voice-select").value);
  });

  container.querySelector("#gen-prefs-btn")?.addEventListener("click", () => navigate("settings"));

  const syncGenBox = (job) => {
    const btn = container.querySelector("#gen-start-btn");
    const box = container.querySelector("#gen-progress-box");
    const stageEl = container.querySelector("#gen-stage-text");
    const pctEl = container.querySelector("#gen-pct-text");
    const fillEl = container.querySelector("#gen-progress-fill");
    if (!btn || !box) return;

    if (!job) {
      box.classList.add("hidden");
      btn.disabled = false;
      return;
    }

    const active = job.status === "pending" || job.status === "processing" || job.savingLocal;
    box.classList.remove("hidden");
    btn.disabled = active;
    const pctVal = job.savingLocal ? 96 : job.status === "completed" ? 100 : job.progress_percent || 8;
    stageEl.textContent = job.savingLocal
      ? "Saving audio & transcript locally on your device..."
      : job.status === "failed"
        ? `Failed: ${job.error_message || "Generation failed"}`
        : job.progress_stage || "Working...";
    pctEl.textContent = `${pctVal}%`;
    fillEl.style.width = `${pctVal}%`;
  };

  syncGenBox(generationManager.job);
  appState.genUnsub = generationManager.subscribe(syncGenBox);

  container.querySelector("#gen-start-btn")?.addEventListener("click", async () => {
    const chosenTopics =
      modeState.topics === "custom"
        ? Array.from(container.querySelectorAll(".gen-topic-chip.selected")).map((el) => el.dataset.topic)
        : defaultTopics;

    if (!chosenTopics.length) {
      showToast("Please select at least one topic for this episode.");
      return;
    }

    const chosenDuration = modeState.duration === "custom" ? customDur : defaultDur;
    const chosenVoice =
      modeState.voice === "custom" ? container.querySelector("#gen-voice-select").value : defaultVoiceId;

    try {
      await generationManager.start({
        topics: chosenTopics,
        duration_minutes: chosenDuration,
        voice: chosenVoice,
        force: container.querySelector("#gen-force-fresh").checked,
      });
    } catch (err) {
      showToast(err.message, 5000);
    }
  });
}

/* ==================== 5. INTERACTIVE PODCAST LISTENING ==================== */
async function renderPlayerView(container) {
  let state = player.getState();

  if (!state.podcast) {
    const localPods = await listLocalPodcasts();
    if (localPods.length) {
      await player.loadPodcast(localPods[0].id, false);
      state = player.getState();
    } else if (navigator.onLine) {
      try {
        const res = await apiRequest("/api/podcasts");
        const completed = (res.podcasts || []).find((p) => p.status === "completed");
        if (completed) {
          await player.loadPodcast(completed.id, false);
          state = player.getState();
        }
      } catch (_) {}
    }
  }

  if (!state.podcast) {
    container.innerHTML = `
      <div class="hero-card">
        <h2>No Podcast Loaded</h2>
        <p style="color:var(--text-secondary);">Generate a personalised daily briefing or choose an episode from My Podcasts.</p>
        <div style="display:flex; gap:0.65rem;">
          <button id="pl-gen-btn" class="btn btn-primary">✦ Generate Briefing</button>
          <button id="pl-lib-btn" class="btn btn-secondary">♫ My Podcasts</button>
        </div>
      </div>
    `;
    container.querySelector("#pl-gen-btn").onclick = () => navigate("generate");
    container.querySelector("#pl-lib-btn").onclick = () => navigate("my-podcasts");
    return;
  }

  const speeds = [0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0];

  container.innerHTML = `
    <div class="page-header" style="margin-bottom:1.1rem;">
      <div>
        <span class="badge badge-teal">${state.podcast.podcast_type === "deep_dive" ? "DEEP DIVE PODCAST" : "DAILY BRIEFING"}</span>
        <h1 style="font-size:1.55rem; margin-top:0.35rem;">${escapeHtml(state.podcast.title)}</h1>
      </div>
      <button id="pl-library-btn" class="btn btn-secondary btn-sm">♫ Switch Episode</button>
    </div>

    <div class="player-layout">
      <div class="player-left-col">
        <div id="player-card-deck-root"></div>

        <div class="audio-controls-card">
          <div class="seek-row">
            <span id="pl-cur-time" style="font-size:0.82rem; color:var(--text-secondary); min-width:44px;">${formatTime(state.currentTime)}</span>
            <input id="pl-seek-slider" class="seek-slider" type="range" min="0" max="${Math.max(1, Math.floor(state.duration))}" value="${Math.floor(state.currentTime)}" />
            <span id="pl-tot-time" style="font-size:0.82rem; color:var(--text-secondary); min-width:44px; text-align:right;">${formatTime(state.duration)}</span>
          </div>

          <div class="player-btn-row">
            <div class="player-transport">
              <button id="pl-prev-story" class="icon-btn" title="Previous Story">⏮ Story</button>
              <button id="pl-rew-15" class="icon-btn" title="Rewind 15s">-15s</button>
              <button id="pl-play-pause" class="btn-circle-primary" title="Play / Pause">${state.isPlaying ? "❚❚" : "▶"}</button>
              <button id="pl-fwd-15" class="icon-btn" title="Forward 15s">+15s</button>
              <button id="pl-next-story" class="icon-btn" title="Next Story">Story ⏭</button>
            </div>

            <div style="display:flex; align-items:center; gap:0.45rem;">
              <span style="font-size:0.78rem; color:var(--text-secondary);">Speed</span>
              <select id="pl-speed-select" class="select" style="width:auto; padding:0.35rem 0.6rem; font-size:0.84rem;">
                ${speeds.map((sp) => `<option value="${sp}" ${Math.abs(state.playbackRate - sp) < 0.01 ? "selected" : ""}>${sp}x</option>`).join("")}
              </select>
            </div>
          </div>
        </div>
      </div>

      <div id="player-transcript-root"></div>
    </div>

    <div id="player-assistant-root"></div>
  `;

  container.querySelector("#pl-library-btn").onclick = () => navigate("my-podcasts");

  const openStoryFromSegment = (seg) => {
    navigate("story", { clusterId: seg.cluster_id, segment: seg });
  };
  const openDeepDiveFromSegment = (seg) => {
    navigate("deep-dive", {
      clusterId: seg.cluster_id,
      podcastId: state.podcast.id,
      title: seg.headline,
    });
  };

  const deck = new CardDeckController(container.querySelector("#player-card-deck-root"), {
    onOpenStory: openStoryFromSegment,
    onExploreDeepDive: openDeepDiveFromSegment,
    onSyncAudioToCard: (seg) => {
      if (seg && typeof seg.start_time === "number") {
        player.seek(seg.start_time);
        player.play();
        showToast(`Synced audio to: ${seg.headline}`);
      }
    },
  });
  deck.setPodcast(state.podcast, state.activeSegmentIndex);

  const transcriptCtrl = new TranscriptController(container.querySelector("#player-transcript-root"), {
    onSeekToTime: (t) => {
      player.seek(t);
      player.play();
    },
  });
  transcriptCtrl.setSentences(state.podcast.sentences || [], state.activeSentenceIndex);

  const assistantCtrl = new AssistantPanelController(container.querySelector("#player-assistant-root"), {
    player,
    onOpenDeepDive: openDeepDiveFromSegment,
  });
  assistantCtrl.render();

  // Audio controls
  const seekSlider = container.querySelector("#pl-seek-slider");
  const curTimeEl = container.querySelector("#pl-cur-time");
  const totTimeEl = container.querySelector("#pl-tot-time");
  const playBtn = container.querySelector("#pl-play-pause");
  const speedSel = container.querySelector("#pl-speed-select");

  let isDraggingSeek = false;
  seekSlider.addEventListener("input", () => {
    isDraggingSeek = true;
    curTimeEl.textContent = formatTime(seekSlider.value);
  });
  seekSlider.addEventListener("change", () => {
    isDraggingSeek = false;
    player.seek(Number(seekSlider.value));
  });

  container.querySelector("#pl-play-pause").onclick = () => player.togglePlay();
  container.querySelector("#pl-rew-15").onclick = () => player.seekRelative(-15);
  container.querySelector("#pl-fwd-15").onclick = () => player.seekRelative(15);
  container.querySelector("#pl-prev-story").onclick = () => player.prevStory();
  container.querySelector("#pl-next-story").onclick = () => player.nextStory();
  speedSel.onchange = () => player.setSpeed(Number(speedSel.value));

  appState.playerUnsub = player.subscribe((evt, s) => {
    if (!document.getElementById("pl-play-pause")) return;
    playBtn.textContent = s.isPlaying ? "❚❚" : "▶";
    totTimeEl.textContent = formatTime(s.duration);
    seekSlider.max = Math.max(1, Math.floor(s.duration));
    if (!isDraggingSeek) {
      seekSlider.value = Math.floor(s.currentTime);
      curTimeEl.textContent = formatTime(s.currentTime);
    }
    speedSel.value = String(s.playbackRate);
    if (evt === "segmentchange" || evt === "seek" || evt === "loaded") {
      deck.syncActiveIndex(s.activeSegmentIndex);
    }
    transcriptCtrl.updateActiveSentence(s.activeSentenceIndex);
  });
}

/* ==================== 6. NEWS STORY DETAILS ==================== */
async function renderStoryDetailView(container, ctx) {
  let story = null;
  const clusterId = ctx?.clusterId;
  const seg = ctx?.segment;

  if (clusterId && navigator.onLine) {
    try {
      const res = await apiRequest(`/api/news/${clusterId}`);
      story = res.story;
    } catch (_) {}
  }

  if (!story && seg) {
    story = {
      id: seg.cluster_id,
      title: seg.headline,
      summary: seg.short_summary,
      background: seg.script_text,
      important_facts: [],
      timeline: [],
      related_developments: [],
      source_comparison: `Reported by ${seg.source}.`,
      confirmed_vs_unverified: { confirmed: [], unverified: [] },
      category: seg.category,
      primary_source: seg.source,
      published_at: seg.published_at,
      image_url: seg.image_url,
      sources: seg.original_url ? [{ source: seg.source, headline: seg.headline, original_url: seg.original_url }] : [],
    };
  }

  if (!story) {
    container.innerHTML = `<div class="card"><h3>Story details unavailable offline</h3><button id="st-back" class="btn btn-secondary btn-sm">Back</button></div>`;
    container.querySelector("#st-back").onclick = () => navigate("discover");
    return;
  }

  container.innerHTML = `
    <div class="page-header">
      <div>
        <div style="display:flex; gap:0.5rem; margin-bottom:0.45rem;">
          <span class="badge badge-accent">${escapeHtml(story.category || "News")}</span>
          <span class="badge badge-muted">${escapeHtml(story.primary_source || "Newscast")}</span>
        </div>
        <h1>${escapeHtml(story.title)}</h1>
      </div>
      <div style="display:flex; gap:0.55rem; flex-wrap:wrap;">
        ${
          seg && typeof seg.start_time === "number" && player.getState().podcast
            ? `<button id="sd-sync-audio-btn" class="btn btn-primary btn-sm">▶ Play This Segment</button>`
            : ""
        }
        <button id="sd-deep-dive-btn" class="btn btn-teal">❖ Explore This Story / Deep Dive</button>
        <button id="sd-back-btn" class="btn btn-secondary btn-sm">← Back</button>
      </div>
    </div>

    <div class="player-layout">
      <div class="card">
        ${story.image_url ? `<img src="${escapeHtml(story.image_url)}" alt="${escapeHtml(story.title)}" style="width:100%; max-height:290px; object-fit:cover; border-radius:12px; margin-bottom:1rem;" onerror="this.style.display='none'"/>` : ""}
        <h3>Detailed Summary</h3>
        <p style="color:#D6DAE6;">${escapeHtml(story.summary || "")}</p>
        ${story.background ? `<h3>Background</h3><p style="color:#D6DAE6;">${escapeHtml(story.background)}</p>` : ""}
        ${
          seg?.script_text && story.background !== seg.script_text
            ? `<h3>Podcast Narration Excerpt</h3><p style="color:#D6DAE6;">${escapeHtml(seg.script_text)}</p>`
            : ""
        }
        ${
          story.important_facts?.length
            ? `<h3>Important Facts</h3><ul>${story.important_facts.map((f) => `<li style="color:#D6DAE6;">${escapeHtml(f)}</li>`).join("")}</ul>`
            : ""
        }
        ${
          story.related_developments?.length
            ? `<h3>Related Developments</h3><ul>${story.related_developments.map((r) => `<li style="color:#D6DAE6;">${escapeHtml(r)}</li>`).join("")}</ul>`
            : ""
        }
        ${
          story.articles?.length
            ? `<h3>Detailed Coverage Across Sources</h3>
               ${story.articles
                 .map(
                   (art) => `
                 <div style="padding:0.75rem; margin-bottom:0.75rem; background:#121620; border:1px solid var(--border); border-radius:10px;">
                   <div style="font-size:0.78rem; color:var(--accent-2); font-weight:600; margin-bottom:0.25rem;">${escapeHtml(art.source)}</div>
                   <div style="font-weight:600; margin-bottom:0.35rem;">${escapeHtml(art.headline)}</div>
                   <p style="font-size:0.88rem; color:#D6DAE6; margin:0 0 0.4rem;">${escapeHtml((art.content || art.description || "").slice(0, 750))}</p>
                   <a href="${escapeHtml(art.original_url)}" target="_blank" rel="noopener" style="font-size:0.82rem;">Read original dispatch ↗</a>
                 </div>`
                 )
                 .join("")}`
            : ""
        }
      </div>

      <div style="display:flex; flex-direction:column; gap:1.25rem;">
        <div class="card">
          <h3>Source Verification & Comparison</h3>
          <p style="color:var(--text-secondary); font-size:0.9rem;">${escapeHtml(story.source_comparison || "")}</p>
          ${
            story.confirmed_vs_unverified?.confirmed?.length
              ? `<h4 style="color:var(--accent-2); font-size:0.9rem;">Confirmed Across Reporting</h4>
                 <ul style="font-size:0.86rem; color:#D6DAE6;">${story.confirmed_vs_unverified.confirmed.map((c) => `<li>${escapeHtml(c)}</li>`).join("")}</ul>`
              : ""
          }
          ${
            story.confirmed_vs_unverified?.unverified?.length
              ? `<h4 style="color:var(--warning); font-size:0.9rem;">Single-Source / Developing</h4>
                 <ul style="font-size:0.86rem; color:var(--text-secondary);">${story.confirmed_vs_unverified.unverified.map((u) => `<li>${escapeHtml(u)}</li>`).join("")}</ul>`
              : ""
          }
        </div>

        ${
          story.timeline?.length
            ? `<div class="card">
                 <h3>Timeline</h3>
                 <ul style="font-size:0.86rem; color:#D6DAE6;">${story.timeline.map((t) => `<li><strong>${escapeHtml(t.date)}:</strong> ${escapeHtml(t.event)}</li>`).join("")}</ul>
               </div>`
            : ""
        }

        <div class="card">
          <h3>Original Source Publications</h3>
          ${
            (story.sources || []).length
              ? story.sources
                  .map(
                    (s) => `
                  <div style="padding:0.5rem 0; border-bottom:1px solid var(--border);">
                    <div style="font-weight:600; font-size:0.88rem;">${escapeHtml(s.source)}</div>
                    <a href="${escapeHtml(s.original_url || "#")}" target="_blank" rel="noopener" style="font-size:0.85rem;">${escapeHtml(s.headline || s.original_url)}</a>
                  </div>`
                  )
                  .join("")
              : `<p style="color:var(--text-secondary); font-size:0.86rem;">No source links attached.</p>`
          }
        </div>
      </div>
    </div>
  `;

  container.querySelector("#sd-sync-audio-btn")?.addEventListener("click", () => {
    player.seek(seg.start_time);
    player.play();
    showToast("Playing this story segment");
  });
  container.querySelector("#sd-back-btn").onclick = () => navigate(player.getState().podcast ? "player" : "discover");
  container.querySelector("#sd-deep-dive-btn").onclick = () =>
    navigate("deep-dive", { clusterId: story.id, title: story.title });
}

/* ==================== 10. DISCOVER NEWS ==================== */
async function renderDiscoverNewsView(container) {
  const topics = appState.options?.topics || ["Technology", "Artificial Intelligence", "Cybersecurity", "Science", "Business and Finance", "World Affairs", "India News"];
  let stories = [];
  if (navigator.onLine) {
    try {
      const res = await apiRequest("/api/news");
      stories = res.stories || [];
    } catch (_) {}
  }

  const renderStories = (list) => {
    const grid = container.querySelector("#disc-grid");
    if (!list.length) {
      grid.innerHTML = `<div class="card"><p style="color:var(--text-secondary);">No news stories found. Click Refresh Live Feeds to collect reporting.</p></div>`;
      return;
    }
    grid.innerHTML = list
      .map(
        (s) => `
        <div class="card card-interactive disc-card" data-id="${s.id || ""}" data-url="${escapeHtml(s.original_url || "")}">
          <div style="display:flex; justify-content:space-between; margin-bottom:0.45rem;">
            <span class="badge badge-accent">${escapeHtml(s.category)}</span>
            <span style="font-size:0.75rem; color:var(--text-secondary);">${escapeHtml(s.primary_source || "")} · ${s.source_count || 1} src</span>
          </div>
          <h3 style="font-size:1.03rem;">${escapeHtml(s.title)}</h3>
          <p style="font-size:0.85rem; color:var(--text-secondary); margin:0 0 0.85rem;">${escapeHtml((s.summary || "").slice(0, 170))}...</p>
          <div style="display:flex; gap:0.5rem;">
            <button class="btn btn-teal btn-sm disc-dd-btn" data-id="${s.id || ""}" data-title="${escapeHtml(s.title)}">❖ Deep Dive</button>
            ${
              s.id
                ? `<button class="btn btn-secondary btn-sm disc-view-btn" data-id="${s.id}">Read Summary</button>`
                : `<a class="btn btn-secondary btn-sm" href="${escapeHtml(s.original_url || "#")}" target="_blank" rel="noopener">Open Source ↗</a>`
            }
          </div>
        </div>
      `
      )
      .join("");

    grid.querySelectorAll(".disc-card").forEach((c) => {
      c.addEventListener("click", (e) => {
        if (e.target.closest(".disc-dd-btn") || e.target.closest("a")) return;
        if (c.dataset.id) {
          navigate("story", { clusterId: Number(c.dataset.id) });
        } else if (c.dataset.url) {
          window.open(c.dataset.url, "_blank", "noopener");
        }
      });
    });
    grid.querySelectorAll(".disc-dd-btn").forEach((b) => {
      b.addEventListener("click", (e) => {
        e.stopPropagation();
        navigate("deep-dive", {
          clusterId: b.dataset.id ? Number(b.dataset.id) : null,
          title: b.dataset.title,
        });
      });
    });
  };

  container.innerHTML = `
    <div class="page-header">
      <div>
        <h1>News</h1>
        <p class="page-subtitle">Today's stories, merged across sources and ranked for you.</p>
      </div>
      <button id="disc-refresh-btn" class="btn btn-secondary btn-sm">↻ Refresh</button>
    </div>

    <form id="disc-search-form" class="search-row" role="search">
      <input id="disc-search-input" class="input" type="search" placeholder="Search stories or topics…" />
      <button id="disc-search-btn" type="submit" class="btn btn-primary">Search</button>
    </form>

    <div class="chip-scroll" style="margin-bottom:1.25rem;">
      <button class="chip selected disc-cat-chip" data-cat="">All</button>
      ${topics.map((t) => `<button class="chip disc-cat-chip" data-cat="${escapeHtml(t)}">${escapeHtml(t)}</button>`).join("")}
    </div>

    <div id="disc-grid" class="grid-3"></div>
  `;

  renderStories(stories);

  container.querySelector("#disc-refresh-btn").addEventListener("click", async (e) => {
    e.target.disabled = true;
    e.target.textContent = "Collecting...";
    try {
      const res = await apiRequest("/api/news/refresh", { method: "POST" });
      renderStories(res.stories || []);
      showToast(`Collected ${res.count} clustered stories`);
    } catch (err) {
      showToast(err.message);
    } finally {
      e.target.disabled = false;
      e.target.textContent = "↻ Refresh";
    }
  });

  container.querySelector("#disc-search-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const q = container.querySelector("#disc-search-input").value.trim();
    if (!q) return renderStories(stories);
    try {
      const res = await apiRequest(`/api/news/search?q=${encodeURIComponent(q)}`);
      const combined = [...(res.stories || [])];
      for (const art of res.live_results || []) {
        combined.push({
          id: null,
          title: art.headline,
          summary: art.description,
          category: art.category,
          primary_source: art.source,
          source_count: 1,
          original_url: art.original_url,
        });
      }
      renderStories(combined);
      if (!combined.length) {
        showToast("No matching articles found");
      }
    } catch (err) {
      showToast(err.message);
    }
  });

  container.querySelectorAll(".disc-cat-chip").forEach((chip) => {
    chip.addEventListener("click", async () => {
      container.querySelectorAll(".disc-cat-chip").forEach((c) => c.classList.remove("selected"));
      chip.classList.add("selected");
      const cat = chip.dataset.cat;
      const url = cat ? `/api/news?category=${encodeURIComponent(cat)}` : "/api/news";
      try {
        const res = await apiRequest(url);
        renderStories(res.stories || []);
      } catch (err) {
        showToast(err.message);
      }
    });
  });
}

/* ==================== 11. SETTINGS & STORAGE ==================== */
async function renderSettingsView(container) {
  const user = appState.user || {};
  const initial = escapeHtml((user.name || "U").trim()[0]?.toUpperCase() || "U");
  const talkLink = `${location.origin}/?talk`;
  container.innerHTML = `
    <div class="profile-page">
      <section class="profile-hero" aria-label="Your account">
        <div class="profile-avatar" aria-hidden="true">${initial}</div>
        <div class="profile-id">
          <div class="profile-name-row">
            <h1 id="profile-name">${escapeHtml(user.name || "Listener")}</h1>
            <button id="profile-edit-name" class="icon-btn" aria-label="Change your name" title="Change your name">✎</button>
          </div>
          <form id="profile-name-form" class="profile-name-form hidden">
            <input id="profile-name-input" class="input" maxlength="120" value="${escapeHtml(user.name || "")}" aria-label="Your name" />
            <button class="btn btn-primary btn-sm" type="submit">Save</button>
            <button class="btn btn-ghost btn-sm" type="button" id="profile-name-cancel">Cancel</button>
          </form>
          <p class="profile-email">${escapeHtml(user.email || "")}</p>
          <p class="profile-meta" id="profile-meta"></p>
        </div>
      </section>

      <section class="profile-stats" id="profile-stats" aria-label="Your listening">
        ${["Episodes", "Listened", "Deep dives", "Top topic"]
          .map((l) => `<div class="stat-tile"><div class="stat-value">–</div><div class="stat-label">${l}</div></div>`)
          .join("")}
      </section>

      <section class="card profile-usage" id="profile-usage" aria-label="Today's usage"></section>

      <h2 class="profile-group">Your briefing</h2>
      <div id="settings-prefs-slot"></div>

      <h2 class="profile-group">Cue</h2>
      <section class="card profile-card">
        <label class="profile-switch">
          <span><strong>Speak replies</strong><small>Cue reads its answers out loud</small></span>
          <input type="checkbox" id="profile-speak" ${cue.speakReplies ? "checked" : ""} />
        </label>
        <details class="profile-siri">
          <summary><strong>Talk to Cue with Siri</strong><small>Say “Hey Siri, Newscast” to open Cue listening</small></summary>
          <div class="profile-link-row">
            <code id="profile-talk-link">${escapeHtml(talkLink)}</code>
            <button id="profile-copy-link" class="btn btn-secondary btn-sm">Copy</button>
          </div>
          <ol class="profile-steps">
            <li>Open the <strong>Shortcuts</strong> app and tap <strong>+</strong>.</li>
            <li>Add the <strong>Open URLs</strong> action and paste the link above.</li>
            <li>Name the shortcut <strong>Newscast</strong>.</li>
            <li>Say “Hey Siri, Newscast”. It opens in Safari, so sign in there once.</li>
          </ol>
        </details>
      </section>

      <h2 class="profile-group">Downloads on this device</h2>
      <section class="card profile-card" id="settings-storage-slot"></section>

      <button id="profile-signout" class="btn btn-secondary profile-signout">Sign out</button>
    </div>
  `;

  renderPreferencesFormView(container.querySelector("#settings-prefs-slot"), { layout: "profile" });
  const refreshStorage = () =>
    renderStorageManagementSection(container.querySelector("#settings-storage-slot"), refreshStorage);
  refreshStorage();

  // Name editing
  const nameForm = container.querySelector("#profile-name-form");
  const nameRow = container.querySelector(".profile-name-row");
  const toggleNameEdit = (editing) => {
    nameForm.classList.toggle("hidden", !editing);
    nameRow.classList.toggle("hidden", editing);
    if (editing) container.querySelector("#profile-name-input").focus();
  };
  container.querySelector("#profile-edit-name").addEventListener("click", () => toggleNameEdit(true));
  container.querySelector("#profile-name-cancel").addEventListener("click", () => toggleNameEdit(false));
  nameForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await apiRequest("/api/profile", {
        method: "PATCH",
        body: JSON.stringify({ name: container.querySelector("#profile-name-input").value }),
      });
      appState.user = { ...appState.user, ...res.user };
      container.querySelector("#profile-name").textContent = res.user.name;
      container.querySelector(".profile-avatar").textContent = (res.user.name || "U")[0].toUpperCase();
      toggleNameEdit(false);
      showToast("Name updated");
    } catch (err) {
      showToast(err.message);
    }
  });

  container.querySelector("#profile-speak").addEventListener("change", (e) => cue.setSpeakReplies(e.target.checked));
  container.querySelector("#profile-copy-link").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(talkLink);
      showToast("Link copied");
    } catch (_) {
      const range = document.createRange();
      range.selectNodeContents(container.querySelector("#profile-talk-link"));
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      showToast("Link selected. Copy it from the menu.");
    }
  });
  container.querySelector("#profile-signout").addEventListener("click", signOut);

  if (!navigator.onLine) return;
  try {
    const data = await apiRequest("/api/profile");
    const joined = data.user.created_at
      ? new Date(/[zZ]$/.test(data.user.created_at) ? data.user.created_at : `${data.user.created_at}Z`).toLocaleDateString(undefined, { month: "long", year: "numeric" })
      : "";
    container.querySelector("#profile-meta").textContent = [`${data.user.sign_in} account`, joined && `joined ${joined}`].filter(Boolean).join(" · ");

    const st = data.stats;
    const mins = st.minutes_listened || 0;
    const listened = mins >= 60 ? `${(mins / 60).toFixed(mins >= 600 ? 0 : 1)} h` : `${mins} min`;
    const tiles = [
      [st.episodes, "Episodes"],
      [listened, "Listened"],
      [st.deep_dives, "Deep dives"],
      [st.top_topic || "–", "Top topic"],
    ];
    container.querySelector("#profile-stats").innerHTML = tiles
      .map(([v, l]) => `<div class="stat-tile"><div class="stat-value">${escapeHtml(String(v))}</div><div class="stat-label">${l}</div></div>`)
      .join("");

    const labels = { episodes: "Episodes", cue: "Cue messages", research: "Deep dives", voice: "Voice" };
    const hours = Math.max(1, Math.round(data.usage_resets_in_seconds / 3600));
    container.querySelector("#profile-usage").innerHTML = `
      <div class="usage-head"><h3>Today's usage</h3><span>Resets in ${hours} h</span></div>
      ${Object.entries(labels)
        .map(([k, label]) => {
          const u = data.usage[k] || { used: 0, limit: 0 };
          const pct = u.limit ? Math.min(100, Math.round((u.used / u.limit) * 100)) : 0;
          return `<div class="usage-row ${pct >= 90 ? "is-high" : ""}">
            <span class="usage-label">${label}</span>
            <span class="usage-bar" role="progressbar" aria-label="${label}" aria-valuemin="0" aria-valuemax="${u.limit}" aria-valuenow="${u.used}"><i style="width:${pct}%"></i></span>
            <span class="usage-count">${u.used} / ${u.limit}</span>
          </div>`;
        })
        .join("")}`;
  } catch (_) {
    container.querySelector("#profile-usage").classList.add("hidden");
  }
}

async function signOut() {
  try {
    await apiRequest("/api/auth/logout", { method: "POST" });
  } catch (_) {}
  clearAuthToken();
  player.pause();
  generationManager.dismiss();
  setAuthToken(null);
  appState.user = null;
  appState.preferences = null;
  await navigate("landing");
}

/* ==================== BOOTSTRAP ==================== */
async function initApp() {
  updateOnlineBadges();

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  document.querySelectorAll("[data-icon]").forEach((el) => {
    el.innerHTML = icons[el.dataset.icon]?.(el.closest(".mob-nav-btn") ? 22 : 19) || "";
  });

  document.querySelectorAll("[data-nav]").forEach((el) => {
    el.addEventListener("click", () => navigate(el.dataset.nav));
    el.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && el.getAttribute("role") === "button") navigate(el.dataset.nav);
    });
  });

  cue.mount({
    navigate,
    startBriefing,
    playLatest: playLatestEpisode,
    getRoute: () => appState.route,
    getUserName: () => appState.user?.name || "",
  });

  document.getElementById("btn-mobile-menu")?.addEventListener("click", () => {
    const sidebar = document.getElementById("app-sidebar");
    const backdrop = document.getElementById("mobile-backdrop");
    const isOpen = sidebar?.classList.toggle("open");
    backdrop?.classList.toggle("hidden", !isOpen);
  });

  document.getElementById("mobile-backdrop")?.addEventListener("click", () => {
    document.getElementById("app-sidebar")?.classList.remove("open");
    document.getElementById("mobile-backdrop")?.classList.add("hidden");
  });

  document.getElementById("btn-logout")?.addEventListener("click", signOut);

  bindMiniPlayerEvents(() => navigate("player"));

  document.getElementById("gen-banner-info")?.addEventListener("click", () => {
    if (generationManager.job?.status === "completed" && !generationManager.job?.savingLocal) {
      playEpisode(generationManager.job.id);
    } else {
      navigate("generate");
    }
  });
  document.getElementById("gen-banner-open-btn")?.addEventListener("click", () => navigate("generate"));
  document.getElementById("gen-banner-listen-btn")?.addEventListener("click", () => {
    if (generationManager.job?.id) playEpisode(generationManager.job.id);
  });
  document.getElementById("gen-banner-dismiss-btn")?.addEventListener("click", () => generationManager.dismiss());

  try {
    // Fetch the account and preferences together instead of one after the other.
    const prefsPromise = navigator.onLine ? apiRequest("/api/preferences").catch(() => null) : Promise.resolve(null);
    const meRes = await apiRequest("/api/auth/me");
    if (meRes.token) setAuthToken(meRes.token);
    appState.user = meRes.user;
    const prefsRes = await prefsPromise;
    if (prefsRes) {
      appState.preferences = prefsRes.preferences;
      appState.options = prefsRes.options;
    } else {
      await loadPreferences();
    }
    generationManager.resumeIfPending();
    if (!appState.user.onboarding_completed) {
      await navigate("onboarding");
    } else {
      await navigate("dashboard");
    }
  } catch (err) {
    if (err.status === 401) clearAuthToken();
    // Offline fallback: allow browsing local podcasts even if /api/auth/me fails offline
    const localPods = await listLocalPodcasts();
    if (!navigator.onLine && localPods.length) {
      appState.user = { name: "Offline Listener", onboarding_completed: true };
      await navigate("my-podcasts");
    } else {
      await navigate("landing");
    }
  }
}

initApp();
