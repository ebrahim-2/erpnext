// Only public, versioned application files. Never cache Desk HTML or API responses.
const prefix = "erpnext-local-sales-";
const cacheName = prefix + "23";
const files = [
	"index.html",
	"sales.css",
	"sales.js",
	"replay.js",
	"ledger.js",
	"barcode.js",
	"operations.js",
	"pos.js",
	"orders.js",
	"printing.js",
	"valuation.js",
	"approval.js",
	"taxes.js",
	"settlement.js",
	"tracking.js",
	"posting.js",
	"reports.js",
	"timeline.js",
	"debts.js",
	"vault.js",
	"inventory.js",
	"returns.js",
	"cash_count.js",
	"masters.js",
	"recovery.js",
	"collect.js",
	"backup.js",
	"marks.svg",
	"manifest.webmanifest",
	"../images/erpnext-logo-192.png",
	"../images/erpnext-logo.png",
	"../fonts/ibm-plex-sans-arabic/400.woff2",
	"../fonts/ibm-plex-sans-arabic/700.woff2",
	"../fonts/outfit/outfit-latin-wght-normal.woff2",
].map((path) => new URL(path, self.location.href).href);

self.addEventListener("install", (event) => {
	event.waitUntil(
		caches
			.open(cacheName)
			.then((cache) =>
				cache.addAll(
					files.map(
						(url) => new Request(url, { cache: "reload", credentials: "omit", redirect: "error" })
					)
				)
			)
	);
});
self.addEventListener("activate", (event) => {
	event.waitUntil(
		(async () => {
			for (const key of await caches.keys()) {
				if (key.startsWith(prefix) && key !== cacheName) await caches.delete(key);
			}
			await self.clients.claim();
		})()
	);
});
self.addEventListener("fetch", (event) => {
	if (event.request.method === "GET" && files.includes(event.request.url)) {
		event.respondWith(
			caches
				.open(cacheName)
				.then(async (cache) => (await cache.match(event.request)) || fetch(event.request))
		);
	}
});

// Never unlock a profile or replay authenticated requests in the worker.
self.addEventListener("sync", (event) => {
	if (event.tag === "erpnext-pending")
		event.waitUntil(
			self.clients.matchAll({ type: "window" }).then((clients) => {
				for (const client of clients) client.postMessage("erpnext-reconnect");
			})
		);
});
