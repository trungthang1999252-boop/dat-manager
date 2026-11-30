const CACHE_NAME = 'dat-manager-v7.2';
const ASSETS_TO_CACHE = [
  '/manifest.json',
  '/static/icons/apple-touch-icon.png',
  '/static/icons/icon-192.png'
];

const OFFLINE_HTML = `<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>DAT Manager Pro - Đang kết nối</title>
  <style>
    body{font-family:-apple-system,BlinkMacSystemFont,sans-serif;background:#f8fafc;color:#1e293b;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:24px;text-align:center}
    .card{background:#fff;border-radius:16px;padding:24px;max-width:340px;box-shadow:0 10px 25px rgba(15,23,42,.08);border:1px solid #e2e8f0}
    h2{margin:0 0 8px;font-size:18px}
    p{margin:0 0 18px;font-size:13px;color:#64748b;line-height:1.5}
    button{background:#2563eb;color:#fff;border:0;border-radius:10px;padding:10px 18px;font-weight:700;font-size:14px;cursor:pointer;width:100%}
  </style>
</head>
<body>
  <div class="card">
    <h2>Máy chủ đang khởi động hoặc mất mạng</h2>
    <p>Nếu dùng bản Online trên Render, máy chủ có thể cần vài giây để thức dậy. Bấm nút bên dưới để tải lại.</p>
    <button onclick="location.reload()">Tải lại trang</button>
  </div>
</body>
</html>`;

self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return Promise.allSettled(ASSETS_TO_CACHE.map((url) => cache.add(url)));
    })
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.map((key) => (key !== CACHE_NAME ? caches.delete(key) : Promise.resolve()))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  const url = req.url;

  // 0. Không bao giờ chặn request ngoài domain (CDN Tailwind, FontAwesome...) hoặc non-GET
  if (req.method !== 'GET' || !url.startsWith(self.location.origin)) {
    return;
  }

  // 1. Luôn bỏ qua API và ảnh cabin tải lên để không bao giờ phục vụ dữ liệu cũ
  if (url.includes('/api/') || url.includes('/uploads/')) {
    return;
  }

  // 2. NETWORK-FIRST cho trang chủ HTML và Điều Hướng (đảm bảo luôn trả Response hợp lệ, không bao giờ null)
  const pathname = new URL(url).pathname;
  if (req.mode === 'navigate' || req.destination === 'document' || pathname === '/') {
    event.respondWith((async () => {
      try {
        const networkResponse = await fetch(req);
        if (networkResponse && networkResponse.ok) {
          const clone = networkResponse.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put('/', clone)).catch(() => {});
          return networkResponse;
        }
        const cached = await caches.match(req, { ignoreSearch: true }) || await caches.match('/');
        return cached || networkResponse || new Response(OFFLINE_HTML, {
          status: 503,
          headers: { 'Content-Type': 'text/html; charset=utf-8' }
        });
      } catch (_) {
        const cached = await caches.match(req, { ignoreSearch: true }) || await caches.match('/');
        return cached || new Response(OFFLINE_HTML, {
          status: 503,
          headers: { 'Content-Type': 'text/html; charset=utf-8' }
        });
      }
    })());
    return;
  }

  // 3. Stale-While-Revalidate cho tài nguyên tĩnh cùng domain (luôn trả Response hợp lệ)
  event.respondWith((async () => {
    const cachedResponse = await caches.match(req);
    const networkPromise = fetch(req)
      .then((networkResponse) => {
        if (networkResponse && networkResponse.ok) {
          const clone = networkResponse.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(req, clone)).catch(() => {});
        }
        return networkResponse;
      })
      .catch(() => null);

    if (cachedResponse) {
      event.waitUntil(networkPromise);
      return cachedResponse;
    }
    const netResp = await networkPromise;
    return netResp || new Response('', { status: 504 });
  })());
});
