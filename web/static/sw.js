// Lightweight network-first PWA service worker for Homes.
// Strictly NEVER intercepts or caches /auth/*, /api/*, /mcp, /.well-known/*, /webhooks/*,
// /authorize, /token, /register, /revoke, or /tiles/*.
const CACHE_NAME = 'homes-shell-v1';
const BYPASS_PREFIXES = ['/auth/', '/api/', '/mcp', '/.well-known/', '/webhooks/', '/tiles/'];
const BYPASS_EXACT = ['/authorize', '/token', '/register', '/revoke', '/healthz'];

function shouldBypass(pathname) {
  if (BYPASS_PREFIXES.some((prefix) => pathname === prefix || pathname.startsWith(prefix))) {
    return true;
  }
  return BYPASS_EXACT.some((p) => pathname === p || pathname.startsWith(p + '/'));
}

self.addEventListener('install', (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (shouldBypass(url.pathname)) return;

  event.respondWith(
    fetch(req)
      .then((resp) => {
        if (resp && resp.ok && resp.type === 'basic') {
          const finalPath = resp.url ? new URL(resp.url).pathname : url.pathname;
          if (!shouldBypass(finalPath)) {
            const copy = resp.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, copy)).catch(() => {});
          }
        }
        return resp;
      })
      .catch(() => caches.match(req))
  );
});

self.addEventListener('push', (event) => {
  let payload = { title: 'Homes', body: '', tag: 'homes', url: '/' };
  try {
    const parsed = JSON.parse(event.data?.text() || '{}');
    if (parsed && typeof parsed === 'object') {
      payload = {
        title: typeof parsed.title === 'string' && parsed.title ? parsed.title : 'Homes',
        body: typeof parsed.body === 'string' ? parsed.body : '',
        tag: typeof parsed.tag === 'string' && parsed.tag ? parsed.tag : 'homes',
        url: typeof parsed.url === 'string' && parsed.url.startsWith('/') && !parsed.url.startsWith('//') ? parsed.url : '/'
      };
    }
  } catch {
    // Use fallback payload.
  }
  event.waitUntil(
    self.registration.showNotification(payload.title, {
      body: payload.body,
      tag: payload.tag,
      icon: '/icon-192.png',
      badge: '/icon-192.png',
      data: { url: payload.url }
    })
  );
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const rawUrl = event.notification?.data?.url;
  const path = typeof rawUrl === 'string' && rawUrl.startsWith('/') && !rawUrl.startsWith('//') ? rawUrl : '/';
  const target = new URL(path, self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(async (list) => {
      for (const client of list) {
        if (new URL(client.url).origin !== self.location.origin) continue;
        await client.focus();
        if ('navigate' in client) await client.navigate(target);
        return;
      }
      await self.clients.openWindow(target);
    })
  );
});
