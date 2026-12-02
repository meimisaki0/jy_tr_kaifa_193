// Service Worker — 仓位管理器 PWA
// 策略：network-first（优先网络，离线回退缓存），确保版本一致性
const CACHE_NAME = 'pos-mgr-v28';
const ASSETS = [
    './',
    './index.html',
    './manifest.webmanifest',
    './icons/icon-192.png',
    './icons/icon-512.png'
];

// 安装：预缓存核心资源
self.addEventListener('install', event => {
    event.waitUntil(
        caches.open(CACHE_NAME).then(cache => cache.addAll(ASSETS))
    );
    self.skipWaiting();
});

// 激活：清除旧版本缓存，确保用户获取最新版本
self.addEventListener('activate', event => {
    event.waitUntil(
        caches.keys().then(keys =>
            Promise.all(keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k)))
        )
    );
    self.clients.claim();
});

// 请求拦截：network-first 策略
// HTML 页面和 API 请求优先走网络（保证版本最新和数据实时性）
// 静态资源网络失败时回退到缓存（保证离线可用）
self.addEventListener('fetch', event => {
    const url = new URL(event.request.url);

    // API 请求不缓存，始终走网络
    if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/sb-api/')) {
        event.respondWith(
            fetch(event.request).catch(() =>
                new Response(JSON.stringify({ error: '网络不可用' }), {
                    status: 503,
                    headers: { 'Content-Type': 'application/json' }
                })
            )
        );
        return;
    }

    // HTML 页面：network-first，确保版本最新
    if (event.request.mode === 'navigate' || url.pathname.endsWith('.html') || url.pathname === '/') {
        event.respondWith(
            fetch(event.request)
                .then(response => {
                    // 缓存最新版本
                    const clone = response.clone();
                    caches.open(CACHE_NAME).then(cache => cache.put(event.request, clone));
                    return response;
                })
                .catch(() => caches.match(event.request))
        );
        return;
    }

    // 其他静态资源：stale-while-revalidate（先用缓存，后台更新）
    event.respondWith(
        caches.match(event.request).then(cached => {
            const fetchPromise = fetch(event.request)
                .then(response => {
                    caches.open(CACHE_NAME).then(cache => cache.put(event.request, response));
                    return response;
                })
                .catch(() => cached);
            return cached || fetchPromise;
        })
    );
});
