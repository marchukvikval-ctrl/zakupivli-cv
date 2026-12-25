const CACHE = 'radar-cv-v2';
const SHELL = [
  './',
  './index.html',
  './manifest.json',
  './icon-192.png',
  './icon-512.png',
  './apple-touch-icon.png'
];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

// Network-first for daily JSON feeds so 17:00 updates arrive immediately; cache-first for app shell
self.addEventListener('fetch', (e) => {
  if (e.request.method !== 'GET') return;
  const url = new URL(e.request.url);
  if (url.pathname.includes('latest.json') || url.pathname.includes('dates.json') || url.pathname.includes('/data/history/')) {
    e.respondWith(
      fetch(e.request).then((resp) => {
        const cl = resp.clone();
        caches.open(CACHE).then((c) => c.put(e.request, cl)).catch(() => {});
        return resp;
      }).catch(() => caches.match(e.request))
    );
    return;
  }
  e.respondWith(
    caches.match(e.request).then((cached) =>
      cached || fetch(e.request).then((resp) => {
        const cl = resp.clone();
        caches.open(CACHE).then((c) => c.put(e.request, cl)).catch(() => {});
        return resp;
      }).catch(() => caches.match('./index.html'))
    )
  );
});
