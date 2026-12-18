// Minimal service worker: makes the app installable and shows a friendly page when the PC is off.
// It never caches API calls or chat content, only the app shell (HTML).
const CACHE = 'retro-shell-v3';
const OFFLINE = '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
  '<body dir="rtl" style="background:#fafafa;color:#111827;font:18px system-ui;display:grid;place-items:center;height:100vh;margin:0;text-align:center">' +
  '<div><h2>ريترو مش متصل</h2><p>اتأكد إن الكمبيوتر شغّال والبرنامج شغّال،<br>وإن Tailscale متوصّل على التليفون.</p></div>';

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', (e) => {
  if (e.request.mode !== 'navigate') return;
  const isHome = new URL(e.request.url).pathname === '/';
  e.respondWith(
    fetch(e.request).then((r) => {
      if (isHome && r.ok && !r.redirected) { const c = r.clone(); caches.open(CACHE).then((ca) => ca.put('/', c)); }
      return r;
    }).catch(() => caches.match('/').then((r) => r || new Response(OFFLINE, { headers: { 'Content-Type': 'text/html; charset=utf-8' } })))
  );
});
