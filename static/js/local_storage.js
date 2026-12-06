const DB_NAME = "newscast_local_db";
const DB_VERSION = 1;

function openDB() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = (event) => {
      const db = event.target.result;
      if (!db.objectStoreNames.contains("podcasts")) {
        db.createObjectStore("podcasts", { keyPath: "id" });
      }
      if (!db.objectStoreNames.contains("audio_blobs")) {
        db.createObjectStore("audio_blobs", { keyPath: "id" });
      }
      if (!db.objectStoreNames.contains("deep_dives")) {
        db.createObjectStore("deep_dives", { keyPath: "id" });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function idbPut(storeName, value) {
  const db = await openDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, "readwrite");
    tx.objectStore(storeName).put(value);
    tx.oncomplete = () => resolve(true);
    tx.onerror = () => reject(tx.error);
  });
}

async function idbGet(storeName, key) {
  const db = await openDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, "readonly");
    const req = tx.objectStore(storeName).get(key);
    req.onsuccess = () => resolve(req.result || null);
    req.onerror = () => reject(req.error);
  });
}

async function idbGetAll(storeName) {
  const db = await openDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, "readonly");
    const req = tx.objectStore(storeName).getAll();
    req.onsuccess = () => resolve(req.result || []);
    req.onerror = () => reject(req.error);
  });
}

async function idbDelete(storeName, key) {
  const db = await openDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, "readwrite");
    tx.objectStore(storeName).delete(key);
    tx.oncomplete = () => resolve(true);
    tx.onerror = () => reject(tx.error);
  });
}

async function idbClear(storeName) {
  const db = await openDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, "readwrite");
    tx.objectStore(storeName).clear();
    tx.oncomplete = () => resolve(true);
    tx.onerror = () => reject(tx.error);
  });
}

function supportsOPFS() {
  return Boolean(navigator.storage && typeof navigator.storage.getDirectory === "function");
}

function opfsFilename(podcastId) {
  return `newscast_podcast_${podcastId}.mp3`;
}

async function saveAudioToOPFSOrIDB(podcastId, audioBlob) {
  const sizeBytes = audioBlob.size || 0;
  if (supportsOPFS()) {
    try {
      const root = await navigator.storage.getDirectory();
      const handle = await root.getFileHandle(opfsFilename(podcastId), { create: true });
      const writable = await handle.createWritable();
      await writable.write(audioBlob);
      await writable.close();
      return { backend: "opfs", sizeBytes };
    } catch (_) {
      // Fallback to IndexedDB blob storage
    }
  }
  await idbPut("audio_blobs", { id: Number(podcastId), blob: audioBlob, sizeBytes });
  return { backend: "indexeddb", sizeBytes };
}

async function readAudioBlob(podcastId) {
  const pid = Number(podcastId);
  if (supportsOPFS()) {
    try {
      const root = await navigator.storage.getDirectory();
      const handle = await root.getFileHandle(opfsFilename(pid));
      const file = await handle.getFile();
      if (file && file.size > 0) return file;
    } catch (_) {
      // Try IndexedDB fallback
    }
  }
  const rec = await idbGet("audio_blobs", pid);
  return rec ? rec.blob : null;
}

async function removeAudioFile(podcastId) {
  const pid = Number(podcastId);
  if (supportsOPFS()) {
    try {
      const root = await navigator.storage.getDirectory();
      await root.removeEntry(opfsFilename(pid));
    } catch (_) {
      // Ignore if absent
    }
  }
  await idbDelete("audio_blobs", pid);
}

export async function savePodcastLocally(podcastData, audioBlob) {
  const existing = await idbGet("podcasts", Number(podcastData.id));
  let storageInfo = {
    backend: existing?.audio_storage_backend || "none",
    sizeBytes: existing?.audio_size_bytes || 0,
  };

  if (audioBlob) {
    storageInfo = await saveAudioToOPFSOrIDB(podcastData.id, audioBlob);
  }

  const record = {
    ...podcastData,
    id: Number(podcastData.id),
    offline_available: Boolean(audioBlob || existing?.offline_available),
    audio_storage_backend: storageInfo.backend,
    audio_size_bytes: storageInfo.sizeBytes,
    playback_position: existing?.playback_position ?? 0,
    playback_speed: existing?.playback_speed ?? 1.0,
    completed: existing?.completed ?? false,
    last_played_at: existing?.last_played_at ?? null,
    saved_at: new Date().toISOString(),
  };

  await idbPut("podcasts", record);
  return record;
}

export async function getLocalPodcast(podcastId) {
  return await idbGet("podcasts", Number(podcastId));
}

export async function getLocalAudioObjectUrl(podcastId) {
  const blob = await readAudioBlob(podcastId);
  if (!blob || blob.size === 0) return null;
  const typedBlob = blob.type && blob.type.startsWith("audio/") ? blob : new Blob([blob], { type: "audio/mpeg" });
  return URL.createObjectURL(typedBlob);
}

export async function getLocalAudioBlob(podcastId) {
  return await readAudioBlob(podcastId);
}

export async function listLocalPodcasts() {
  const items = await idbGetAll("podcasts");
  return items.sort((a, b) => new Date(b.created_at || b.saved_at) - new Date(a.created_at || a.saved_at));
}

export async function updateLocalPlaybackState(podcastId, positionSeconds, playbackSpeed, completed = false) {
  const rec = await idbGet("podcasts", Number(podcastId));
  if (!rec) return;
  rec.playback_position = Number(positionSeconds) || 0;
  rec.playback_speed = Number(playbackSpeed) || 1.0;
  rec.completed = Boolean(completed || rec.completed);
  rec.last_played_at = new Date().toISOString();
  await idbPut("podcasts", rec);
}

export async function deleteLocalPodcast(podcastId) {
  const pid = Number(podcastId);
  await removeAudioFile(pid);
  await idbDelete("podcasts", pid);
}

export async function clearAllLocalPodcasts() {
  const all = await listLocalPodcasts();
  for (const ep of all) {
    await removeAudioFile(ep.id);
  }
  await idbClear("podcasts");
  await idbClear("audio_blobs");
}

export async function saveDeepDiveLocally(deepDiveData) {
  if (!deepDiveData || !deepDiveData.id) return;
  await idbPut("deep_dives", {
    ...deepDiveData,
    id: Number(deepDiveData.id),
    saved_at: new Date().toISOString(),
  });
}

export async function listLocalDeepDives() {
  const items = await idbGetAll("deep_dives");
  return items.sort((a, b) => new Date(b.updated_at || b.saved_at) - new Date(a.updated_at || a.saved_at));
}

export async function getLocalDeepDive(id) {
  return await idbGet("deep_dives", Number(id));
}

export async function deleteLocalDeepDive(id) {
  await idbDelete("deep_dives", Number(id));
}

export async function exportPodcastAudio(podcastId, title = "newscast-episode") {
  const blob = await readAudioBlob(podcastId);
  if (!blob) return false;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  const slug = (title || "episode").toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, 50);
  a.href = url;
  a.download = `${slug}-${podcastId}.mp3`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
  return true;
}

export async function requestPersistentStorage() {
  if (navigator.storage && typeof navigator.storage.persist === "function") {
    try {
      const granted = await navigator.storage.persist();
      return { supported: true, granted };
    } catch {
      return { supported: true, granted: false };
    }
  }
  return { supported: false, granted: false };
}

export async function getStorageStats() {
  const episodes = await listLocalPodcasts();
  const audioBytes = episodes.reduce((acc, ep) => acc + (ep.audio_size_bytes || 0), 0);
  let quota = null;
  let usage = null;
  let persisted = null;

  if (navigator.storage && typeof navigator.storage.estimate === "function") {
    try {
      const est = await navigator.storage.estimate();
      quota = est.quota ?? null;
      usage = est.usage ?? null;
    } catch (_) {}
  }
  if (navigator.storage && typeof navigator.storage.persisted === "function") {
    try {
      persisted = await navigator.storage.persisted();
    } catch (_) {}
  }

  return {
    episodeCount: episodes.length,
    audioBytes,
    quota,
    usage,
    persisted,
    opfsSupported: supportsOPFS(),
    episodes,
  };
}

