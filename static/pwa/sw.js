/* Service worker de Ventas Club.
   - Paginas: siempre desde la red (los datos deben ser los actuales); si no hay
     conexion se muestra la ultima copia guardada o la pagina "sin conexion".
   - Archivos estaticos (css, iconos, bootstrap): cache con actualizacion en segundo plano.
   - Nunca guarda POST ni respuestas de la API. */
const VERSION = 'vc-v1';
const STATIC_CACHE = VERSION + '-static';
const PAGES_CACHE = VERSION + '-pages';
const PRECACHE = [
  '/offline',
  '/static/css/styles.css',
  '/static/icons/icon-192x192.png',
  '/static/icons/icon-512x512.png',
  '/static/img/logo-small.png'
];

self.addEventListener('install', event => {
  event.waitUntil(caches.open(STATIC_CACHE).then(c => c.addAll(PRECACHE)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys => Promise.all(keys.filter(k => !k.startsWith(VERSION)).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);

  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req).then(res => {
        const html = (res.headers.get('Content-Type') || '').includes('text/html');
        if (res.ok && html && url.origin === location.origin) {
          const copy = res.clone();
          caches.open(PAGES_CACHE).then(c => c.put(req, copy));
        }
        return res;
      }).catch(() => caches.match(req).then(r => r || caches.match('/offline')))
    );
    return;
  }

  const esEstatico = (url.origin === location.origin && url.pathname.startsWith('/static/')) ||
                     url.hostname === 'cdn.jsdelivr.net';
  if (esEstatico) {
    event.respondWith(
      caches.open(STATIC_CACHE).then(cache => cache.match(req).then(cached => {
        const red = fetch(req).then(res => {
          if (res.ok || res.type === 'opaque') cache.put(req, res.clone());
          return res;
        }).catch(() => cached);
        return cached || red;
      }))
    );
  }
});
