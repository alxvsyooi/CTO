// Service worker: делает сайт приложением, которое можно установить на телефон.
// Стратегия «сначала сеть»: если интернет есть — всегда берём свежие файлы с сервера,
// поэтому после обновления на сервере приложение обновляется само.
// Если интернета нет — показываем последнюю сохранённую версию.
const CACHE = "sto-app";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));

self.addEventListener("fetch", event => {
  const req = event.request;
  const url = new URL(req.url);
  // Запросы к API и чужим сайтам (карта) не трогаем
  if (req.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;

  event.respondWith(
    fetch(req)
      .then(res => {
        const copy = res.clone();
        caches.open(CACHE).then(c => c.put(req, copy));
        return res;
      })
      .catch(() => caches.match(req))
  );
});
