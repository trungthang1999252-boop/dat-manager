const CACHE_NAME = 'dat-manager-v9.2';
const ASSETS_TO_CACHE = [
  '/manifest.json',
  '/static/icons/apple-touch-icon.png',
  '/static/icons/icon-192.png'
];

self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll(ASSETS_TO_CACHE);
    })
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) => {
      return Promise.all(
        keys.map((key) => {
          if (key !== CACHE_NAME) {
            console.log('[SW] Xóa cache cũ:', key);
            return caches.delete(key);
          }
        })
      );
    }).then(() => {
      return self.clients.claim();
    })
  );
});

self.addEventListener('fetch', (event) => {
  const url = event.request.url;

  // 1. Chỉ xử lý GET cùng origin, luôn bỏ qua API
  let parsedUrl;
  try {
    parsedUrl = new URL(url);
  } catch (_) {
    return;
  }
  if (parsedUrl.origin !== self.location.origin || url.includes('/api/') || event.request.method !== 'GET') {
    return;
  }

  // 2. KHÔNG cache trang HTML (/) để tránh lỗi trắng màn hình trên iOS Safari PWA
  if (event.request.mode === 'navigate' || event.request.destination === 'document' || url.endsWith('/') || url.includes('/?')) {
    return;
  }

  // 3. Stale-While-Revalidate cho các tài nguyên tĩnh (icons, manifest)
  event.respondWith(
    caches.match(event.request).then((cachedResponse) => {
      const fetchPromise = fetch(event.request).then((networkResponse) => {
        if (networkResponse && networkResponse.status === 200) {
          const responseClone = networkResponse.clone();
          caches.open(CACHE_NAME).then((cache) => {
            cache.put(event.request, responseClone);
          });
        }
        return networkResponse;
      }).catch(() => cachedResponse || Response.error());

      return cachedResponse || fetchPromise;
    })
  );
});
