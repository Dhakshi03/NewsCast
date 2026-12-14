import { apiRequest, showToast } from "./api.js";

export function parsePlaybackCommandLocally(transcript) {
  const text = (transcript || "").trim().toLowerCase();
  if (!text) return null;

  const speedMatch = text.match(/(?:play\s+at|set\s+speed(?:\s+to)?|speed)\s+(\d+(?:\.\d+)?)\s*x?/);
  if (speedMatch) {
    const val = parseFloat(speedMatch[1]);
    if (!Number.isNaN(val)) {
      const allowed = [0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0];
      const closest = allowed.reduce((a, b) => (Math.abs(b - val) < Math.abs(a - val) ? b : a));
      return { type: "playback", action: "set_speed", value: closest };
    }
  }

  if (/\b(pause|stop playback|hold on|stop playing)\b/.test(text)) {
    return { type: "playback", action: "pause" };
  }
  if (/\b(resume|continue playing|unpause|keep playing)\b/.test(text) || text === "play") {
    return { type: "playback", action: "resume" };
  }
  if (/\b(skip this story|next story|skip story|next segment)\b/.test(text)) {
    return { type: "playback", action: "next_story" };
  }
  if (/\b(previous story|last story|go back a story)\b/.test(text)) {
    return { type: "playback", action: "prev_story" };
  }
  if (/\b(repeat that|say that again|repeat story)\b/.test(text)) {
    return { type: "playback", action: "repeat_story" };
  }
  if (/\b(go back 15|rewind 15|back 15|rewind)\b/.test(text)) {
    return { type: "playback", action: "rewind_15" };
  }
  if (/\b(forward 15|skip 15|ahead 15|fast forward)\b/.test(text)) {
    return { type: "playback", action: "forward_15" };
  }
  return null;
}

export function executePlaybackCommand(cmd, player) {
  switch (cmd.action) {
    case "pause":
      player.pause();
      showToast("Paused playback");
      return true;
    case "resume":
      player.play();
      showToast("Resumed playback");
      return true;
    case "next_story":
      player.nextStory();
      showToast("Skipped to next story");
      return true;
    case "prev_story":
      player.prevStory();
      showToast("Went to previous story");
      return true;
    case "repeat_story":
      player.repeatCurrentStory();
      showToast("Repeating current story");
      return true;
    case "rewind_15":
      player.seekRelative(-15);
      showToast("Rewound 15 seconds");
      return true;
    case "forward_15":
      player.seekRelative(15);
      showToast("Forwarded 15 seconds");
      return true;
    case "set_speed":
      player.setSpeed(cmd.value);
      showToast(`Playback speed set to ${cmd.value}x`);
      return true;
    default:
      return false;
  }
}


/* ==================== Robust voice capture ====================
 * 1. Browser speech recognition (Chrome / Edge / Safari) with live interim text.
 * 2. Browsers allow ONE recognizer at a time. Before starting we stop text-to-speech and abort
 *    every other recognizer (e.g. the "Hey Cue" wake listener), and wait until they have
 *    actually ended. Starting too early is what makes Chrome fire "aborted".
 * 3. If a session still gets aborted we retry once, then fall back to recording the mic and
 *    transcribing on the server (/api/assistant/transcribe). "aborted" is never shown raw.
 */
const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
const FALLBACK_ERRORS = new Set(["network", "service-not-allowed", "language-not-supported"]);
const liveRecognizers = new Set();
// Phones: the built-in recognizer often hears nothing on the 2nd+ use (one-mic-at-a-time, audio focus
// after spoken replies). Recording + server transcription is reliable there, so phones always use it.
export const IS_PHONE =
  /Android|iPhone|iPad|iPod/i.test(navigator.userAgent) ||
  (navigator.maxTouchPoints > 1 && /Macintosh/.test(navigator.userAgent));
let sharedAudioCtx = null;
/** Create/resume the analyser's AudioContext inside the tap, so phones don't keep it suspended. */
function unlockAudioContext() {
  try {
    // iPhone can leave a context "interrupted" (after calls, other audio, the mic) for good: start fresh.
    if (sharedAudioCtx && sharedAudioCtx.state !== "running" && sharedAudioCtx.state !== "suspended") {
      try { sharedAudioCtx.close(); } catch (_) {}
      sharedAudioCtx = null;
    }
    sharedAudioCtx = sharedAudioCtx || new (window.AudioContext || window.webkitAudioContext)();
    if (sharedAudioCtx.state !== "running") sharedAudioCtx.resume().catch(() => {});
  } catch (_) {
    sharedAudioCtx = null;
  }
}
let speechServiceUnavailable = false; // set when the browser speech service itself is unavailable (not for one-off glitches)
let activeCapture = null;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export function isVoiceInputSupported() {
  return Boolean(SpeechRec) || canRecordAudio();
}

function canRecordAudio() {
  return Boolean(navigator.mediaDevices?.getUserMedia && window.MediaRecorder);
}

/** Register any SpeechRecognition (including wake-word listeners) so captures can wait for it to release the mic. */
export function trackRecognizer(rec) {
  liveRecognizers.add(rec);
  const done = () => liveRecognizers.delete(rec);
  rec.addEventListener("end", done);
  rec.addEventListener("error", (e) => {
    // Some browsers skip "end" after a start failure.
    if (e.error === "not-allowed" || e.error === "service-not-allowed") done();
  });
  return rec;
}

let lastSpeechOutputAt = 0;
/** Call whenever spoken output starts or ends, so the next capture waits for the speaker to hand back the mic. */
export function noteSpeechOutput() {
  lastSpeechOutputAt = Date.now();
}

/** Stop speech output and other recognizers, and wait until the mic is genuinely free. */
async function releaseMic(except) {
  let busy = false;
  const synth = window.speechSynthesis;
  if (synth && (synth.speaking || synth.pending)) {
    synth.cancel();
    busy = true;
  }
  for (const rec of liveRecognizers) {
    if (rec === except) continue;
    busy = true;
    try { rec.abort(); } catch (_) { liveRecognizers.delete(rec); }
  }
  const t0 = Date.now();
  while ([...liveRecognizers].some((r) => r !== except) && Date.now() - t0 < 1500) await sleep(40);
  for (const rec of [...liveRecognizers]) if (rec !== except) liveRecognizers.delete(rec);
  // Let the audio device settle before reopening it (Android needs longer after speech output).
  const sinceSpeech = Date.now() - lastSpeechOutputAt;
  if (busy || sinceSpeech < 600) await sleep(Math.max(350, 600 - sinceSpeech));
}

export function stopActiveVoiceCapture() {
  activeCapture?.cancel();
  activeCapture = null;
}

function micErrorMessage(code) {
  switch (code) {
    case "not-allowed":
    case "NotAllowedError":
    case "SecurityError":
      return window.isSecureContext
        ? "Microphone access is blocked. Allow the mic for this site (lock icon in the address bar) and try again."
        : "Voice input needs a secure page (https or localhost). Open the app over https to use the mic.";
    case "audio-capture":
    case "NotFoundError":
      return "No microphone found. Plug one in or type your request.";
    case "NotReadableError":
      return "Your microphone is busy in another app or tab. Close it there and try again.";
    case "no-speech":
      return "I didn't catch anything. Tap the mic and speak a little closer.";
    case "aborted":
      return "The mic got interrupted. Tap the mic and try again.";
    default:
      return `Voice input failed (${code}). Try again or type your request.`;
  }
}

/**
 * Start listening. Returns a controller { stop(), cancel() } right away, or null if unsupported.
 * stop()   - finish now and use what was heard
 * cancel() - throw it away, no callbacks
 */
/**
 * autoStop: true  = stop by itself after a pause (old behaviour, used by other screens).
 *           false = keep listening until stop() is called (Cue: the user taps mic/send to finish).
 * onResult(text, { byUser }) - byUser is true when stop() ended the capture.
 */
export function startVoiceRecognition({ onResult, onStatus, onError, onInterim, onLevel, autoStop = true } = {}) {
  stopActiveVoiceCapture();
  if (!SpeechRec && !canRecordAudio()) {
    onError?.("Voice input isn't available in this browser. Type your request instead.");
    return null;
  }

  const useRecorder = canRecordAudio() && (!SpeechRec || speechServiceUnavailable || IS_PHONE);
  if (useRecorder) unlockAudioContext();

  let cancelled = false;
  let stopRequested = false;
  let inner = null;
  const guard = (fn) => (...args) => !cancelled && fn?.(...args);
  const cb = {
    autoStop,
    result: guard((text) => onResult?.(text, { byUser: stopRequested })),
    status: guard(onStatus),
    error: guard(onError),
    interim: guard(onInterim),
    level: guard(onLevel),
  };

  const outer = {
    stop() {
      stopRequested = true;
      inner?.stop();
    },
    cancel() {
      cancelled = true;
      inner?.cancel();
    },
  };
  activeCapture = outer;

  (async () => {
    await releaseMic();
    if (cancelled) return;
    inner = useRecorder ? startRecorder(cb) : startWebSpeech(cb, 0);
    if (!inner) {
      if (activeCapture === outer) activeCapture = null;
      return;
    }
    if (stopRequested) inner.stop();
  })();

  return outer;
}

function startWebSpeech(cb, attempt) {
  const recognition = trackRecognizer(new SpeechRec());
  recognition.lang = navigator.language?.startsWith("en") ? navigator.language : "en-US";
  recognition.continuous = !cb.autoStop;
  recognition.interimResults = true;
  recognition.maxAlternatives = 1;

  let cancelled = false;
  let finished = false;
  let stopRequested = false;
  let finalText = "";
  let interimText = "";
  let handoff = null; // a replacement capture (retry or recorder fallback)

  const controller = {
    kind: "speech",
    stop() {
      stopRequested = true;
      if (handoff) return handoff.stop();
      try { recognition.stop(); } catch (_) {}
    },
    cancel() {
      cancelled = true;
      if (handoff) return handoff.cancel();
      try { recognition.abort(); } catch (_) {}
    },
  };

  let started = false;
  let startedAt = 0;
  let heardSpeech = false;
  let startTimer = null;
  let maxTimer = null;
  const clearTimers = () => {
    clearTimeout(startTimer);
    clearTimeout(maxTimer);
  };
  // Some phones silently never start a second recognizer: give up on it and try again.
  const fallBack = () => {
    if (attempt === 0) return void replaceWith(() => startWebSpeech(cb, 1));
    if (canRecordAudio()) return void replaceWith(() => startRecorder(cb));
    finished = true;
    cb.status("idle");
    cb.error("Couldn't start the microphone. Try again or type your request.");
  };

  const replaceWith = async (factory) => {
    clearTimers();
    finished = true;
    try { recognition.abort(); } catch (_) {}
    liveRecognizers.delete(recognition); // abandoned: don't wait on it if it never reports "end"
    await releaseMic();
    if (cancelled) return;
    handoff = factory();
    if (handoff && stopRequested) handoff.stop();
  };

  recognition.onstart = () => {
    started = true;
    startedAt = Date.now();
    clearTimeout(startTimer);
    cb.status("listening");
    maxTimer = setTimeout(() => {
      try { recognition.stop(); } catch (_) {}
    }, cb.autoStop ? 20000 : 45000);
  };
  recognition.onspeechstart = () => {
    heardSpeech = true;
  };
  recognition.onresult = (event) => {
    interimText = "";
    for (let i = event.resultIndex; i < event.results.length; i++) {
      const r = event.results[i];
      if (r.isFinal) finalText += r[0].transcript;
      else interimText += r[0].transcript;
    }
    cb.interim((finalText + " " + interimText).trim());
  };
  recognition.onerror = (event) => {
    if (cancelled) return;
    const code = event.error;
    const heard = (finalText || interimText).trim();

    if (code === "aborted") {
      if (heard) return; // onend delivers what we have
      return fallBack();
    } else if (FALLBACK_ERRORS.has(code) && canRecordAudio()) {
      // Browser speech service unavailable here: record + transcribe on the server instead.
      speechServiceUnavailable = true;
      return void replaceWith(() => startRecorder(cb));
    } else if (code === "no-speech" && heard) {
      return;
    }
    finished = true;
    cb.status("idle");
    cb.error(micErrorMessage(code));
  };
  recognition.onend = () => {
    clearTimers();
    if (cancelled || finished) return;
    const text = (finalText || interimText).trim();
    // Ended almost instantly without hearing anything: the mic wasn't really free yet. Try once more.
    if (!text && !heardSpeech && !stopRequested && (!started || Date.now() - startedAt < 1500)) return fallBack();
    finished = true;
    cb.status("idle");
    if (text) cb.result(text);
    else cb.error(micErrorMessage("no-speech"));
  };

  try {
    recognition.start();
    startTimer = setTimeout(() => {
      if (!started && !finished && !cancelled) fallBack();
    }, 3000);
  } catch (err) {
    liveRecognizers.delete(recognition);
    if (attempt === 0) {
      void replaceWith(() => startWebSpeech(cb, 1));
      return controller;
    }
    if (canRecordAudio()) return startRecorder(cb);
    cb.error("Couldn't start the microphone. Try again or type your request.");
    return null;
  }
  return controller;
}

function startRecorder(cb) {
  let cancelled = false;
  let stopRequested = false;
  let stream = null;
  let recorder = null;
  let sourceNode = null;
  let rafId = null;
  let partialTimer = null;
  let spoke = false; // real speech detected (not just noise)
  let levelWorks = false;
  let lastVoiceAt = 0; // false if the level analyser couldn't run (then we can't judge silence)
  let finalizing = false;
  let hardTimer = null;
  const chunks = [];

  const cleanup = () => {
    if (rafId) cancelAnimationFrame(rafId);
    clearTimeout(hardTimer);
    clearInterval(partialTimer);
    stream?.getTracks().forEach((t) => t.stop());
    try { sourceNode?.disconnect(); } catch (_) {}
  };

  const controller = {
    kind: "recorder",
    stop() {
      stopRequested = true;
      if (recorder?.state === "recording") recorder.stop();
    },
    cancel() {
      cancelled = true;
      if (recorder?.state === "recording") recorder.stop();
      cleanup();
    },
  };

  (async () => {
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch (err) {
      cb.status("idle");
      cb.error(micErrorMessage(err?.name || "not-allowed"));
      if (activeCapture === controller) activeCapture = null;
      return;
    }
    if (cancelled || stopRequested) {
      cleanup();
      cb.status("idle");
      if (activeCapture === controller) activeCapture = null;
      if (!cancelled) cb.error(micErrorMessage("no-speech")); // tapped stop before the mic opened
      return;
    }

    const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"].find(
      (m) => window.MediaRecorder.isTypeSupported?.(m)
    );
    recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    recorder.ondataavailable = (e) => e.data?.size && chunks.push(e.data);
    recorder.onstop = async () => {
      finalizing = true;
      cb.level(0);
      cleanup();
      if (activeCapture === controller) activeCapture = null;
      if (cancelled) return;
      const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
      // Never send silence: speech-to-text models invent words for empty audio.
      if (blob.size < 1200 || (levelWorks && !spoke)) {
        cb.status("idle");
        cb.error(micErrorMessage("no-speech"));
        return;
      }
      cb.status("transcribing");
      try {
        const form = new FormData();
        form.append("audio", blob, "speech.webm");
        const res = await apiRequest("/api/assistant/transcribe", { method: "POST", body: form });
        cb.status("idle");
        const text = (res.transcript || "").trim();
        if (text) cb.result(text);
        else cb.error(micErrorMessage("no-speech"));
      } catch (err) {
        cb.status("idle");
        cb.error(err.message || "Couldn't transcribe that. Try typing instead.");
      }
    };
    recorder.start(250);
    cb.status("listening");

    // Live preview: every ~1.5s while the user is talking, transcribe what's been recorded so far.
    let partialInFlight = false;
    let lastPartialBytes = 0;
    let lastPartialAt = 0;
    partialTimer = setInterval(async () => {
      if (!spoke || partialInFlight || finalizing || cancelled || recorder.state !== "recording") return;
      const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
      if (blob.size < 4000 || blob.size - lastPartialBytes < 3000) return;
      if (levelWorks && lastVoiceAt <= lastPartialAt) return; // nothing new said since the last preview
      partialInFlight = true;
      lastPartialAt = performance.now();
      lastPartialBytes = blob.size;
      try {
        const form = new FormData();
        form.append("audio", blob, "partial.webm");
        form.append("partial", "1");
        const res = await apiRequest("/api/assistant/transcribe", { method: "POST", body: form });
        const text = (res.transcript || "").trim();
        if (text && !finalizing && !cancelled) cb.interim(`${text}…`);
      } catch (_) {
        // previews are best effort
      } finally {
        partialInFlight = false;
      }
    }, 1500);

    // Auto-stop: after ~1.3s of silence once speech started, 6s if nothing said, 15s max.
    try {
      if (!sharedAudioCtx) unlockAudioContext();
      const audioCtx = sharedAudioCtx;
      if (audioCtx.state !== "running") await Promise.race([audioCtx.resume().catch(() => {}), sleep(400)]);
      const analyser = audioCtx.createAnalyser();
      analyser.fftSize = 1024;
      sourceNode = audioCtx.createMediaStreamSource(stream);
      sourceNode.connect(analyser);
      const buf = new Uint8Array(analyser.fftSize);
      const t0 = performance.now();
      let lastLoud = t0;
      let lastLevelAt = 0;
      let lastTick = t0;
      let loudMs = 0;
      let floor = Infinity; // quietest level heard: the room's background noise
      let sawSignal = false;
      let lastResumeTry = 0;
      const tick = () => {
        if (recorder.state !== "recording") return;
        analyser.getByteTimeDomainData(buf);
        let peak = 0;
        for (let i = 0; i < buf.length; i++) peak = Math.max(peak, Math.abs(buf[i] - 128));
        const now = performance.now();
        const dt = Math.min(100, now - lastTick);
        lastTick = now;
        if (peak > 0) sawSignal = true;
        // Only trust the level meter when it is really hearing the mic. If the phone has paused
        // audio processing it reads flat zero, and we must not mistake that for silence.
        levelWorks = audioCtx.state === "running" && sawSignal;
        if (audioCtx.state !== "running" && now - lastResumeTry > 1000) {
          lastResumeTry = now;
          audioCtx.resume().catch(() => {});
        }
        floor = Math.min(floor, Math.max(1, peak));
        const threshold = Math.min(30, Math.max(9, floor * 2.5));
        if (now - lastLevelAt > 60) {
          lastLevelAt = now;
          cb.level(Math.min(1, peak / 70));
        }
        if (peak > threshold) {
          loudMs += dt;
          lastLoud = now;
          lastVoiceAt = now;
          if (loudMs > 220) spoke = true; // a quarter second of voice, not a click or bump
        }
        if (cb.autoStop) {
          if ((spoke && now - lastLoud > 1300) || (!spoke && now - t0 > 6000)) {
            controller.stop();
            return;
          }
        } else if (levelWorks && !spoke && now - t0 > 15000) {
          controller.stop(); // nobody's talking: don't leave the mic open
          return;
        }
        rafId = requestAnimationFrame(tick);
      };
      rafId = requestAnimationFrame(tick);
    } catch (_) {}
    hardTimer = setTimeout(() => controller.stop(), cb.autoStop ? 15000 : 60000);
  })();

  return controller;
}
