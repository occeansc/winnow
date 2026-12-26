/* Winnow __VERSION__: fonts and icons cache-first, everything else network-first. */
var CACHE = 'winnow-__VERSION__';
var ASSETS = ['./', 'index.html', 'ledger.html', 'method.html', 'offline.html', 'styles.css?v=__VERSION__', 'app.js?v=__VERSION__',
  'manifest.webmanifest', 'fonts/inter.woff2', 'fonts/source-serif.woff2',
  'icon-192.png', 'icon-512.png', 'apple-touch-icon.png', 'favicon.ico'];

self.addEventListener('install', function (e) {
  e.waitUntil(caches.open(CACHE).then(function (c) {
    // Bypass the HTTP cache so a new release never precaches old files.
    return c.addAll(ASSETS.map(function (u) { return new Request(u, { cache: 'reload' }); }));
  }).then(function () { return self.skipWaiting(); }));
});

self.addEventListener('activate', function (e) {
  e.waitUntil(caches.keys().then(function (keys) {
    var old = keys.filter(function (k) { return k.indexOf('winnow-') === 0 && k !== CACHE; });
    return Promise.all(old.map(function (k) { return caches.delete(k); }))
      .then(function () { return self.clients.claim(); })
      .then(function () {
        // The 5.0.0 worker served old styles against new pages: reload open windows once.
        if (old.indexOf('winnow-5.0.0') === -1) return;
        return self.clients.matchAll({ type: 'window' }).then(function (open) {
          open.forEach(function (client) { client.navigate(client.url); });
        });
      });
  }));
});

function save(request, response) {
  if (response.ok) {
    var copy = response.clone();
    caches.open(CACHE).then(function (c) { c.put(request, copy); });
  }
  return response;
}

self.addEventListener('fetch', function (e) {
  var request = e.request, url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== self.location.origin || url.pathname.indexOf('/_vercel/') === 0) return;
  if (/\.(woff2|png|ico)$/.test(url.pathname)) {
    e.respondWith(caches.match(request).then(function (hit) {
      return hit || fetch(request).then(function (res) { return save(request, res); });
    }));
    return;
  }
  e.respondWith(fetch(request).then(function (res) { return save(request, res); }).catch(function () {
    return caches.match(request, { ignoreSearch: true }).then(function (hit) {
      if (hit) return hit;
      return request.mode === 'navigate' ? caches.match('offline.html') : Response.error();
    });
  }));
});
