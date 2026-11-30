const CACHE = 'thought-v1';
const SHELL = ['/offline', '/static/css/base.css', '/static/js/base.js', '/static/icons/icon-192.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (req.mode === 'navigate') {
    e.respondWith(fetch(req).catch(() => caches.match('/offline')));
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    e.respondWith(caches.open(CACHE).then(async c => {
      const hit = await c.match(req);
      const fresh = fetch(req).then(r => { if (r.ok) c.put(req, r.clone()); return r; }).catch(() => hit);
      return hit || fresh;
    }));
  }
});

self.addEventListener('push', e => {
  e.waitUntil(fetch('/api/push/latest', {credentials: 'same-origin'})
    .then(r => r.ok ? r.json() : Promise.reject())
    .catch(() => ({title: 'Thought', body: 'You have new activity.', url: '/notifications', tag: 'thought'}))
    .then(n => self.registration.showNotification(n.title, {
      body: n.body, tag: n.tag, renotify: true, data: {url: n.url},
      icon: '/static/icons/icon-192.png', badge: '/static/icons/icon-192.png'
    })));
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  const target = (e.notification.data && e.notification.data.url) || '/notifications';
  e.waitUntil(self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(list => {
    for (const c of list) {
      if (new URL(c.url).origin === location.origin && 'focus' in c) { c.navigate(target); return c.focus(); }
    }
    return self.clients.openWindow(target);
  }));
});
