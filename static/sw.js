const CACHE_NAME = "newscast-shell-v10";
const SHELL_ASSETS = [
  "/",
  "/manifest.json",
  "/static/css/styles.css",
  "/static/js/main.js",
  "/static/js/api.js",
  "/static/js/local_storage.js",
  "/static/js/audio_player.js",
  "/static/js/card_deck.js",
  "/static/js/transcript.js",
  "/static/js/voice_commands.js",
  "/static/js/assistant_panel.js",
  "/static/js/deep_dive.js",
  "/static/js/podcast_library.js",
  "/static/js/storage_manager.js",
  "/static/js/cue.js",
  "/static/js/icons.js",
  "/static/icons/icon-192.png",
  "/static/icons/apple-touch-icon.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_ASSETS)).catch(() => null)
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.pathname.startsWith("/api/")) {
    return;
  }
  if (event.request.method !== "GET") return;

  // Network-first when online so code updates take effect immediately; cache fallback offline
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        if (response && response.status === 200 && response.type === "basic") {
          const clone = response.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
        }
        return response;
      })
      .catch(() => caches.match(event.request).then((cached) => cached || caches.match("/")))
  );
});
