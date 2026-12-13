const AUTH_TOKEN_KEY = "newscast_auth_token";

export function setAuthToken(token) {
  try {
    if (token) localStorage.setItem(AUTH_TOKEN_KEY, token);
    else localStorage.removeItem(AUTH_TOKEN_KEY);
  } catch (_) {}
}

export function clearAuthToken() {
  setAuthToken("");
}

function getAuthToken() {
  try {
    return localStorage.getItem(AUTH_TOKEN_KEY) || "";
  } catch (_) {
    return "";
  }
}

export async function apiRequest(url, options = {}) {
  const headers = {
    ...(getAuthToken() ? { Authorization: `Bearer ${getAuthToken()}` } : {}),
    ...(options.body && !(options.body instanceof FormData) ? { "Content-Type": "application/json" } : {}),
    ...(options.headers || {}),
  };
  const opts = {
    credentials: "same-origin",
    ...options,
    headers,
  };

  const resp = await fetch(url, opts);
  const contentType = resp.headers.get("content-type") || "";
  let payload = null;
  if (contentType.includes("application/json")) {
    payload = await resp.json();
  } else {
    payload = await resp.text();
  }

  if (!resp.ok) {
    const errMsg = (payload && payload.error) || `Request failed (${resp.status})`;
    const err = new Error(errMsg);
    err.status = resp.status;
    err.payload = payload;
    throw err;
  }

  return payload;
}

export async function fetchAudioBlob(url) {
  // The server sends audio in pieces of at most a few MB (hosting response-size limit),
  // so long episodes are downloaded range by range and joined.
  const token = getAuthToken();
  const parts = [];
  let start = 0;
  for (let i = 0; i < 60; i++) {
    const resp = await fetch(url, {
      credentials: "same-origin",
      headers: { ...(token ? { Authorization: `Bearer ${token}` } : {}), Range: `bytes=${start}-` },
    });
    if (!resp.ok) {
      throw new Error(`Failed to download audio (${resp.status})`);
    }
    parts.push(await resp.arrayBuffer());
    if (resp.status !== 206) break; // got the whole file
    const m = (resp.headers.get("Content-Range") || "").match(/bytes (\d+)-(\d+)\/(\d+)/);
    if (!m) break;
    start = Number(m[2]) + 1;
    if (start >= Number(m[3])) break;
  }
  const blob = new Blob(parts, { type: "audio/mpeg" });
  if (!blob.size) {
    throw new Error("Downloaded audio file is empty");
  }
  return blob;
}

export function formatTime(seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0));
  const hrs = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function showToast(message, duration = 3200) {
  const root = document.getElementById("toast-root");
  if (!root) return;
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = message;
  root.appendChild(el);
  setTimeout(() => el.remove(), duration);
}

export function showConfirmModal(title, bodyText, confirmLabel = "Confirm") {
  return new Promise((resolve) => {
    const root = document.getElementById("modal-root");
    root.classList.remove("hidden");
    root.innerHTML = `
      <div class="modal-card">
        <h3>${escapeHtml(title)}</h3>
        <p style="color: var(--text-secondary); margin-bottom: 1.25rem;">${escapeHtml(bodyText)}</p>
        <div style="display:flex; justify-content:flex-end; gap:0.65rem;">
          <button id="modal-cancel" class="btn btn-secondary btn-sm">Cancel</button>
          <button id="modal-confirm" class="btn btn-danger btn-sm">${escapeHtml(confirmLabel)}</button>
        </div>
      </div>
    `;
    const cleanup = (val) => {
      root.classList.add("hidden");
      root.innerHTML = "";
      resolve(val);
    };
    root.querySelector("#modal-cancel").onclick = () => cleanup(false);
    root.querySelector("#modal-confirm").onclick = () => cleanup(true);
  });
}

