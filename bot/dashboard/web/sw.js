// Memecoin Lab service worker: app shell cached for fast start/offline;
// live data (/api/*) always goes to the network.
const CACHE = 'mclab-v11';
const SHELL = ['./', 'app.css?v=11', 'app.js?v=11', 'live.js?v=11', 'bots.js?v=11', 'bot3.js?v=11', 'bot2.js?v=11', 'ui.js?v=11', 'vendor/mqtt.min.js?v=5.10.1', 'manifest.webmanifest', 'icons/icon-192.png', 'icons/icon-512.png'];
self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin) return;
  if (url.pathname.startsWith('/api/') || url.pathname.includes('botstate/') || /summary\.json$|live\.json$|status\.json$|metrics\.json$|signals\.json$|recent\.json$|patterns\.json$/.test(url.pathname)) return; // never cache live data
  // network-first so updates show immediately; fall back to cache offline
  e.respondWith(
    fetch(e.request).then(r => {
      if (r.ok) { const copy = r.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); }
      return r;
    }).catch(() => caches.match(e.request).then(r => r || caches.match('./')))
  );
});
