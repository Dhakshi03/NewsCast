import { showToast } from "./api.js";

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

export function startVoiceRecognition({ onResult, onStatus, onError }) {
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) {
    onError?.("Browser speech recognition is unavailable here. Use the text prompt below.");
    return null;
  }

  const recognition = new SpeechRec();
  recognition.lang = "en-US";
  recognition.interimResults = false;
  recognition.maxAlternatives = 1;

  recognition.onstart = () => onStatus?.("listening");
  recognition.onresult = (event) => {
    const transcript = event.results?.[0]?.[0]?.transcript || "";
    onResult?.(transcript);
  };
  recognition.onerror = (event) => {
    const msg =
      event.error === "not-allowed"
        ? "Microphone permission was denied. Please allow mic access or type your question."
        : `Voice input error: ${event.error}`;
    onError?.(msg);
  };
  recognition.onend = () => onStatus?.("idle");

  recognition.start();
  return recognition;
}

