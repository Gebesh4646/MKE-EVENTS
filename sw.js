const VERSION = "mke-shell-v3";

const home = new URL("./index.html", self.registration.scope).href;

self.addEventListener("install", (e) =>
  e.waitUntil(
    (async () => {
      const cache = await caches.open(VERSION);

      await cache.add(
        new Request(home, { cache: "reload" })
      );

      await self.skipWaiting();
    })()
  )
);

self.addEventListener("activate", (e) =>
  e.waitUntil(
    (async () => {
      for (const key of await caches.keys()) {
        if (key.startsWith("mke-shell-") && key !== VERSION) {
          await caches.delete(key);
        }
      }

      await self.clients.claim();
    })()
  )
);

self.addEventListener("fetch", (e) => {
  const req = e.request;
  const u = new URL(req.url);

  if (
    req.method !== "GET" ||
    req.mode !== "navigate" ||
    ![home, self.registration.scope].includes(u.origin + u.pathname)
  ) {
    return;
  }

  e.respondWith(
    (async () => {
      const cache = await caches.open(VERSION);

      try {
        const res = await fetch(req, {
          cache: "no-cache"
        });

        if (
          res.ok &&
          !res.redirected &&
          res.headers.get("content-type")?.includes("text/html")
        ) {
          await cache.put(home, res.clone()).catch(() => {});
        }

        return res;
      } catch {
        return (await cache.match(home)) || Response.error();
      }
    })()
  );
});
