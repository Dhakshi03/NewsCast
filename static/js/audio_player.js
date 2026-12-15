import { apiRequest, fetchAudioBlob, formatTime, showToast } from "./api.js";
import {
  getLocalAudioObjectUrl,
  getLocalPodcast,
  savePodcastLocally,
  updateLocalPlaybackState,
} from "./local_storage.js";

class SharedAudioPlayer {
  constructor() {
    this.audio = new Audio();
    this.audio.preload = "auto";
    this.podcast = null;
    this.objectUrl = null;
    this.activeSegmentIndex = 0;
    this.activeSentenceIndex = -1;
    this.listeners = new Set();
    this.lastSyncAt = 0;
    // Where the listener really is. Phones sometimes reload or reset the audio on their own
    // (e.g. when the mic switches on); we use this to put them back instead of restarting at 0:00.
    this.knownTime = 0;
    this.intendedJumpUntil = 0; // a seek the user asked for is in progress
    this.audio.addEventListener("playing", () => this._guardAgainstReset());
    this.audio.addEventListener("seeked", () => this._guardAgainstReset());

    this.audio.addEventListener("timeupdate", () => this._onTimeUpdate());
    this.audio.addEventListener("play", () => this._notify("playstate"));
    this.audio.addEventListener("pause", () => {
      this._persistProgress(true);
      this._notify("playstate");
    });
    this.audio.addEventListener("ended", () => {
      this.knownTime = 0;
      this._allowJump();
      this._persistProgress(true, true);
      this._notify("ended");
    });
    this.audio.addEventListener("loadedmetadata", () => this._notify("loaded"));
    this.audio.addEventListener("ratechange", () => this._notify("rate"));
    this.audio.addEventListener("error", () => {
      const fallbackUrl = this.podcast?.audio_url;
      if (fallbackUrl && this.audio.src && this.audio.src.startsWith("blob:")) {
        console.warn("Blob playback failed, falling back to server stream:", this.audio.error);
        this._swapSource(fallbackUrl, !this.audio.paused);
      } else if (this.audio.error) {
        showToast("Audio playback error. Try reloading the episode.");
      }
    });
  }

  subscribe(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  _notify(event = "update") {
    const state = this.getState();
    this._updateMediaSession(event, state);
    this._updateMiniPlayer(state);
    for (const fn of this.listeners) {
      try {
        fn(event, state);
      } catch (err) {
        console.error("Audio listener error:", err);
      }
    }
  }

  getState() {
    const segments = this.podcast?.segments || [];
    const sentences = this.podcast?.sentences || [];
    return {
      podcast: this.podcast,
      isPlaying: !this.audio.paused && !this.audio.ended,
      currentTime: this.audio.currentTime || 0,
      duration: this.audio.duration || this.podcast?.actual_duration_seconds || 0,
      playbackRate: this.audio.playbackRate || 1.0,
      activeSegmentIndex: this.activeSegmentIndex,
      activeSegment: segments[this.activeSegmentIndex] || null,
      activeSentenceIndex: this.activeSentenceIndex,
      activeSentence: sentences[this.activeSentenceIndex] || null,
    };
  }

  async loadPodcast(podcastOrId, autoPlay = true) {
    let data = typeof podcastOrId === "object" ? podcastOrId : null;
    const pid = typeof podcastOrId === "object" ? podcastOrId.id : Number(podcastOrId);

    // Already loaded and working: don't reload it (that would restart it), just carry on.
    if (this.podcast && Number(this.podcast.id) === pid && this.audio.src && !this.audio.error) {
      if (autoPlay && this.audio.paused) await this.audio.play().catch(() => {});
      this._notify("loaded");
      return this.podcast;
    }

    // 1. Always try local IndexedDB/OPFS first!
    let localRec = await getLocalPodcast(pid);
    if (!data && localRec) {
      data = localRec;
    }

    // 2. If not complete locally and online, fetch metadata from API
    if ((!data || !data.segments || data.segments.length === 0) && navigator.onLine) {
      const res = await apiRequest(`/api/podcasts/${pid}`);
      data = res.podcast;
    }

    if (!data) {
      throw new Error("Episode not found locally or on server");
    }

    if (this.objectUrl) {
      URL.revokeObjectURL(this.objectUrl);
      this.objectUrl = null;
    }

    let localAudioUrl = await getLocalAudioObjectUrl(pid);
    if (!localAudioUrl && navigator.onLine && data.audio_url) {
      try {
        let blob;
        try {
          blob = await fetchAudioBlob(data.audio_url);
        } catch (err) {
          if (!/\(404\)/.test(err?.message || "")) throw err;
          // Audio was lost on the server (older episode): make it again from the saved script.
          try {
            data = await this._rebuildAudio(pid, data);
          } catch (rebuildErr) {
            rebuildErr.restoreFailed = true;
            throw rebuildErr;
          }
          blob = await fetchAudioBlob(data.audio_url);
        }
        localRec = await savePodcastLocally(data, blob);
        data = localRec;
        localAudioUrl = await getLocalAudioObjectUrl(pid);
      } catch (err) {
        if (err?.restoreFailed) throw err; // nothing to stream either
        console.warn("Could not cache audio locally, falling back to stream:", err);
      }
    } else if (localAudioUrl && !localRec?.segments?.length && data.segments?.length) {
      await savePodcastLocally(data, null);
    }

    this.podcast = data;
    const chosenSrc = localAudioUrl || data.audio_url;
    if (!chosenSrc) {
      throw new Error(
        data.status && data.status !== "completed"
          ? `Episode is currently "${data.status}". Wait for completion or generate a new briefing.`
          : "No audio source found for this episode."
      );
    }
    const resumePos = localRec?.playback_position || 0;
    this.knownTime = resumePos > 1 ? resumePos : 0;
    this.intendedJumpUntil = performance.now() + 4000; // a new episode starts where it starts
    this.objectUrl = localAudioUrl || null;
    this.audio.src = chosenSrc;
    this.audio.load();

    const savedSpeed = localRec?.playback_speed || 1.0;

    this.audio.playbackRate = savedSpeed;
    this.activeSegmentIndex = 0;
    this.activeSentenceIndex = -1;

    await new Promise((resolve) => {
      const onReady = () => {
        this.audio.removeEventListener("loadedmetadata", onReady);
        if (resumePos > 1 && resumePos < (this.audio.duration || 99999) - 2) {
          this.audio.currentTime = resumePos;
        }
        resolve();
      };
      this.audio.addEventListener("loadedmetadata", onReady);
      setTimeout(resolve, 1200);
    });

    this._syncIndicesForTime(this.audio.currentTime || 0);
    this._notify("loaded");

    if (autoPlay) {
      try {
        await this.audio.play();
      } catch (err) {
        showToast("Click Play to start audio playback");
      }
    }
    return this.podcast;
  }

  async _rebuildAudio(pid, data) {
    showToast("Restoring this episode's audio… one moment.");
    this._notify("restoring");
    try {
      const res = await apiRequest(`/api/podcasts/${pid}/rebuild-audio`, { method: "POST" });
      showToast("Audio restored. Starting playback.");
      return { ...data, ...res.podcast };
    } catch (err) {
      showToast(err?.message || "Couldn't restore this episode's audio.");
      throw err;
    }
  }

  /** Change the audio source but keep the listener's place (and playing state). */
  _swapSource(url, keepPlaying) {
    const at = this.knownTime;
    this.audio.src = url;
    this.audio.load();
    const restore = () => {
      this.audio.removeEventListener("loadedmetadata", restore);
      if (at > 1) this.audio.currentTime = at;
      if (keepPlaying) this.audio.play().catch(() => {});
    };
    this.audio.addEventListener("loadedmetadata", restore);
  }

  /** Undo a jump back to the start that nobody asked for. */
  _guardAgainstReset() {
    if (performance.now() < this.intendedJumpUntil) return;
    const t = this.audio.currentTime || 0;
    if (this.knownTime > 5 && t < 1.5 && !this.audio.ended) {
      console.warn(`Audio jumped to ${t.toFixed(1)}s on its own; returning to ${this.knownTime.toFixed(1)}s`);
      this.audio.currentTime = this.knownTime;
    }
  }

  _allowJump() {
    this.intendedJumpUntil = performance.now() + 1500;
  }

  play() {
    if (!this.podcast) return;
    if ((!this.audio.src || this.audio.error) && this.podcast.audio_url) {
      this._swapSource(this.podcast.audio_url, false);
    }
    return this.audio.play().catch((err) => {
      console.error("Audio play() failed:", err);
      showToast(`Playback blocked or failed: ${err?.message || "click Play again"}`);
    });
  }

  pause() {
    this.userPausedAt = performance.now(); // the listener (or a command) chose to pause
    this.audio.pause();
  }

  togglePlay() {
    if (!this.podcast) return;
    if (this.audio.paused) {
      this.play();
    } else {
      this.pause();
    }
  }

  seek(seconds) {
    if (!this.podcast) return;
    const dur = this.audio.duration || this.podcast.actual_duration_seconds || 0;
    const target = Math.max(0, Math.min(dur || seconds, seconds));
    this._allowJump();
    this.knownTime = target;
    this.audio.currentTime = target;
    this._syncIndicesForTime(target);
    this._notify("seek");
  }

  seekRelative(deltaSeconds) {
    this.seek((this.audio.currentTime || 0) + deltaSeconds);
  }

  setSpeed(rate) {
    const r = Math.max(0.5, Math.min(2.0, Number(rate) || 1.0));
    this.audio.playbackRate = r;
    this._persistProgress(true);
    this._notify("rate");
  }

  nextStory() {
    const segs = this.podcast?.segments || [];
    if (!segs.length) return;
    const nextIdx = Math.min(segs.length - 1, this.activeSegmentIndex + 1);
    this.seek(segs[nextIdx].start_time || 0);
  }

  /* ---------- Lock screen, Control Centre, AirPods and car controls ---------- */
  _setupMediaSession() {
    const ms = navigator.mediaSession;
    if (!ms || this._mediaSessionReady) return;
    this._mediaSessionReady = true;
    const handlers = {
      play: () => this.play(),
      pause: () => this.pause(),
      seekbackward: (d) => this.seekRelative(-(d?.seekOffset || 15)),
      seekforward: (d) => this.seekRelative(d?.seekOffset || 15),
      previoustrack: () => this.prevStory(),
      nexttrack: () => this.nextStory(),
      seekto: (d) => {
        if (typeof d?.seekTime === "number") this.seek(d.seekTime);
      },
    };
    for (const [action, fn] of Object.entries(handlers)) {
      try {
        ms.setActionHandler(action, fn);
      } catch (_) {} // not every browser supports every action
    }
  }

  _updateMediaSession(event, state) {
    const ms = navigator.mediaSession;
    if (!ms || !this.podcast) return;
    this._setupMediaSession();
    {
      const seg = state.activeSegment;
      const story = seg && (seg.segment_type || "story") === "story" ? seg.headline || "" : "";
      const title = this.podcast.title || "Newscast";
      if (typeof MediaMetadata !== "undefined" && (this._mediaTitle !== title || this._mediaStory !== story)) {
        this._mediaTitle = title;
        this._mediaStory = story;
        ms.metadata = new MediaMetadata({
          title,
          artist: story || "Newscast",
          album: "Newscast",
          artwork: [
            { src: "/static/icons/icon-192.png", sizes: "192x192", type: "image/png" },
            { src: "/static/icons/icon-512.png", sizes: "512x512", type: "image/png" },
          ],
        });
      }
    }
    if (event === "playstate" || event === "loaded") ms.playbackState = state.isPlaying ? "playing" : "paused";
    // Keep the lock-screen progress bar right (often enough, not on every tick).
    const now = performance.now();
    if (ms.setPositionState && (event !== "timeupdate" || now - (this._lastPositionAt || 0) > 5000)) {
      const duration = Number(this.audio.duration);
      if (Number.isFinite(duration) && duration > 0) {
        this._lastPositionAt = now;
        try {
          ms.setPositionState({
            duration,
            playbackRate: this.audio.playbackRate || 1,
            position: Math.min(duration, Math.max(0, this.audio.currentTime || 0)),
          });
        } catch (_) {}
      }
    }
  }

  prevStory() {
    const segs = this.podcast?.segments || [];
    if (!segs.length) return;
    const curSeg = segs[this.activeSegmentIndex];
    if (curSeg && this.audio.currentTime - curSeg.start_time > 4) {
      this.seek(curSeg.start_time);
    } else {
      const prevIdx = Math.max(0, this.activeSegmentIndex - 1);
      this.seek(segs[prevIdx].start_time || 0);
    }
  }

  repeatCurrentStory() {
    const segs = this.podcast?.segments || [];
    const curSeg = segs[this.activeSegmentIndex];
    if (curSeg) {
      this.seek(curSeg.start_time || 0);
      this.play();
    }
  }

  _syncIndicesForTime(t) {
    const segs = this.podcast?.segments || [];
    for (let i = 0; i < segs.length; i++) {
      if (t >= segs[i].start_time && (t < segs[i].end_time || i === segs.length - 1)) {
        this.activeSegmentIndex = i;
        break;
      }
    }

    const sents = this.podcast?.sentences || [];
    let foundSent = -1;
    for (let i = 0; i < sents.length; i++) {
      if (t >= sents[i].start_time && t <= sents[i].end_time) {
        foundSent = i;
        break;
      }
    }
    if (foundSent === -1 && sents.length) {
      for (let i = sents.length - 1; i >= 0; i--) {
        if (t >= sents[i].start_time) {
          foundSent = i;
          break;
        }
      }
    }
    this.activeSentenceIndex = foundSent;
  }

  _onTimeUpdate() {
    const t = this.audio.currentTime || 0;
    if (t >= 1.5 || performance.now() < this.intendedJumpUntil || this.knownTime <= 5) {
      this.knownTime = t;
    } else if (!this.audio.ended) {
      this._guardAgainstReset();
      return;
    }
    const prevSeg = this.activeSegmentIndex;
    const prevSent = this.activeSentenceIndex;
    this._syncIndicesForTime(this.audio.currentTime || 0);
    this._persistProgress(false);
    if (prevSeg !== this.activeSegmentIndex) {
      this._notify("segmentchange");
    } else if (prevSent !== this.activeSentenceIndex) {
      this._notify("sentencechange");
    } else {
      this._notify("timeupdate");
    }
  }

  _persistProgress(force = false, completed = false) {
    if (!this.podcast) return;
    const now = Date.now();
    if (!force && now - this.lastSyncAt < 3500) return;
    this.lastSyncAt = now;

    const pos = this.audio.currentTime || 0;
    const speed = this.audio.playbackRate || 1.0;
    updateLocalPlaybackState(this.podcast.id, pos, speed, completed).catch(() => {});

    if (navigator.onLine) {
      apiRequest(`/api/podcasts/${this.podcast.id}/history`, {
        method: "POST",
        body: JSON.stringify({ position_seconds: pos, playback_speed: speed, completed }),
      }).catch(() => {});
    }
  }

  _updateMiniPlayer(state) {
    const mini = document.getElementById("mini-player");
    if (!mini) return;
    document.body.classList.toggle("has-mini-player", Boolean(state.podcast));
    if (!state.podcast) {
      mini.classList.add("hidden");
      return;
    }
    mini.classList.remove("hidden");
    document.getElementById("mini-episode-title").textContent = state.podcast.title || "Newscast";
    document.getElementById("mini-story-title").textContent =
      state.activeSegment?.headline || "Listening...";
    document.getElementById("mini-play-btn").textContent = state.isPlaying ? "❚❚" : "▶";
    document.getElementById("mini-time").textContent = `${formatTime(state.currentTime)} / ${formatTime(state.duration)}`;
    const pct = state.duration > 0 ? Math.min(100, (state.currentTime / state.duration) * 100) : 0;
    document.getElementById("mini-progress-fill").style.width = `${pct}%`;
  }
}

export const player = new SharedAudioPlayer();

export function bindMiniPlayerEvents(onExpand) {
  document.getElementById("mini-play-btn")?.addEventListener("click", () => player.togglePlay());
  document.getElementById("mini-rewind-btn")?.addEventListener("click", () => player.seekRelative(-15));
  document.getElementById("mini-forward-btn")?.addEventListener("click", () => player.seekRelative(15));
  document.getElementById("mini-expand-btn")?.addEventListener("click", onExpand);
  document.getElementById("mini-expand-trigger")?.addEventListener("click", onExpand);
}

