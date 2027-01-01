const CACHE_NAME = "edgeiq-shell-20270101-track-payout";
const SHELL_ASSETS = [
  "/",
  "/static/index.html",
  "/static/styles.css",
  "/static/app.js",
  "/static/circuit-audio.js",
  "/static/ui-shell.js",
  "/static/ui-utils.js",
  "/static/js/api.js",
  "/static/js/beta.js",
  "/static/js/games.js",
  "/static/js/state.js",
  "/static/js/opportunity-score.js",
  "/static/js/best-lines.js",
  "/static/js/player-workspace.js",
  "/static/js/entry-summary.js",
  "/static/js/streaks.js",
  "/static/js/model-track-record.js",
  "/static/js/evidence-lab.js",
  "/static/js/source-health.js",
  "/static/js/forecast-range.js",
  "/static/js/recommendation-disclosure.js",
  "/static/js/recommendation-card.js",
  "/static/js/ready-now.js",
  "/static/js/slate-changes.js",
  "/static/js/alerts.js",
  "/static/js/provider-health.js",
  "/static/js/personal-edge.js",
  "/static/js/recommendation-compare.js",
  "/static/js/market-disagreement.js",
  "/static/js/market-model-timeline.js",
  "/static/edgeiq-icon.png",
  "/static/manifest.webmanifest"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL_ASSETS.map((asset) => new Request(asset, { cache: "reload" }))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.pathname.startsWith("/api/")) return;
  if (event.request.mode === "navigate") {
    event.respondWith(
      fetch(new Request(event.request, { cache: "no-store" }))
        .catch(() => caches.match("/static/index.html"))
    );
    return;
  }
  event.respondWith(
    fetch(event.request).catch(() => caches.match(event.request).then((cached) => cached || caches.match("/")))
  );
});
