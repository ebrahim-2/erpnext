import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { test } from "node:test";
import { replayPending, snapshotVersions } from "../../public/local/replay.js";

const user = "clerk@example.test";
const company = "Test Company";
const currency = "YER";
const body = (extra = {}) => ({
  actor: user,
  company,
  currency,
  date: "2026-12-18",
  operation: randomUUID(),
  ...extra,
});
const operation = () => body({ task: "operation", mode: "remit" });
const ack = (b) => ({ name: "ACK-" + b.operation, operation: b.operation });
const vaultFor = (...bodies) => ({
  state: {
    data: { user, company, currency },
    queue: bodies.map((b) => ({ body: b })),
  },
  writes: 0,
  async commit(change) {
    const next = structuredClone(this.state);
    change(next);
    this.state = next;
    this.writes++;
  },
});
const auth = { user, csrf: "session" };
const run = (vault, api, recheck) =>
  replayPending({
    vault,
    api,
    auth,
    recheck,
    onProgress() {},
    onBlocked() {},
  });
const httpError = (status) => Object.assign(new Error("http"), { status });

test("1,000 queued operations stop on outage and retry the lost receipt with the original ID", async () => {
  const rows = Array.from({ length: 1000 }, operation);
  const vault = vaultFor(...rows);
  const server = new Map();
  const sent = [];
  let outage = true;
  const api = async (_, { payload }) => {
    const id = payload.operation;
    sent.push(id);
    if (!server.has(id)) server.set(id, ack(payload));
    if (outage && sent.length === 48) throw httpError(503);
    return server.get(id);
  };
  await assert.rejects(run(vault, api), { status: 503 });
  assert.equal(sent.length, 48);
  assert.equal(vault.state.queue.filter((q) => q.invoice).length, 47);
  assert.ok(vault.state.queue.slice(47).every((q) => !q.review && !q.invoice));
  outage = false;
  await run(vault, api);
  assert.equal(sent[47], sent[48]);
  assert.equal(server.size, 1000);
  assert.equal(sent.length, 1001);
  assert.ok(vault.writes < 70);
  assert.ok(vault.state.queue.every((q) => q.invoice === ack(q.body).name));
});

test("storage failure keeps the full batch pending and stops new requests", async () => {
  const vault = vaultFor(...Array.from({ length: 42 }, operation));
  const ids = [];
  const commit = vault.commit;
  vault.commit = async () => {
    throw new Error("quota");
  };
  const api = async (_, { payload }) => {
    ids.push(payload.operation);
    return ack(payload);
  };
  await assert.rejects(run(vault, api), /quota/);
  assert.equal(ids.length, 20);
  assert.ok(vault.state.queue.every((q) => !q.invoice));
  vault.commit = commit;
  await run(vault, api);
  assert.deepEqual(ids.slice(0, 20), ids.slice(20, 40));
  assert.ok(vault.state.queue.every((q) => q.invoice));
});

test("validation and approval holds block dependents while independent work continues", async () => {
  const first = operation();
  const dependent = body({ task: "operation", source: first.operation });
  const held = body({ task: "order", workflow: "a".repeat(64) });
  const later = body({ task: "order", source: held.operation });
  const last = operation();
  const vault = vaultFor(first, dependent, held, later, last);
  const sent = [];
  const api = async (_, { payload }, workflow) => {
    sent.push(payload.operation);
    if (payload.operation === first.operation && sent.length === 1)
      throw httpError(417);
    if (payload.operation === held.operation) {
      assert.equal(workflow, held.workflow);
      assert.equal(payload.workflow, undefined);
      return { ...ack(payload), waiting: true };
    }
    if (payload.operation === dependent.operation)
      assert.ok(vault.state.queue[0].invoice);
    return ack(payload);
  };
  await run(vault, api);
  assert.deepEqual(sent, [first.operation, held.operation, last.operation]);
  assert.equal(vault.state.queue[0].review, true);
  assert.equal(vault.state.queue[1].blocked, true);
  assert.equal(vault.state.queue[2].hold, true);
  assert.equal(vault.state.queue[3].blocked, true);
  await run(vault, api, first.operation);
  assert.deepEqual(sent.slice(3), [first.operation, dependent.operation]);
  assert.equal(vault.state.queue[0].review, false);
  assert.equal(vault.state.queue[1].invoice, ack(dependent).name);
});

test("new masters resolve before sending dependent drafts, and concurrent saves stay queued", async () => {
  const master = body({ task: "master", action: "customer" });
  const draft = body({ customer: "محلي-" + master.operation });
  const extra = operation();
  const vault = vaultFor(master, draft);
  const api = async (method, data) => {
    if (method === "save_draft") {
      assert.equal(data.customer, "Customer-1");
      return ack(data);
    }
    assert.equal(data.payload.operation, master.operation);
    await vault.commit((s) => s.queue.push({ body: extra }));
    return { operation: master.operation, name: "Customer-1" };
  };
  await run(vault, api);
  assert.ok(vault.state.queue[1].invoice);
  assert.equal(vault.state.queue[2].invoice, undefined);
});

test("an invalid receipt, expired login or changed session cannot be accepted as a rejection", async () => {
  for (const failure of [401, 403, 429, 500, "receipt", "offline"]) {
    const vault = vaultFor(operation(), operation());
    let calls = 0;
    await assert.rejects(
      run(vault, async (method) => {
        if (method === "session") return { ...auth, csrf: "changed" };
        calls++;
        if (failure === "receipt") return ack(operation());
        if (failure === "offline") throw new TypeError("offline");
        throw httpError(failure);
      })
    );
    assert.equal(calls, 1);
    assert.equal(vault.writes, 0);
  }
});

test("a backup with an already uploaded photo still restores other pending operations", async () => {
  globalThis.location = { origin: "https://shop.example.test" };
  const { unlock } = await import("../../public/local/vault.js");
  const { restorePending } = await import("../../public/local/backup.js");
  const photo = body({
    task: "operation",
    mode: "photo",
    source: randomUUID(),
    image: "aGVsbG8=",
    voucher: "Sales Invoice",
  });
  const draft = body({
    customer: "Customer-1",
    lines: [{ code: "Item", unit: "Nos", qty: "1" }],
  });
  // One profile write is enough to exercise the real encrypted backup round trip.
  const db = {
    transaction() {
      const tx = {
        objectStore: () => ({
          get: () => {
            const request = {};
            queueMicrotask(() => {
              request.onsuccess();
              tx.oncomplete?.();
            });
            return request;
          },
          put() {},
        }),
      };
      return tx;
    },
  };
  const key = "temporary test passphrase";
  const sender = await unlock(db, "sender", key, {
    version: 1,
    ...vaultFor(photo, draft).state,
  });
  const backup = await sender.backup();
  const vault = vaultFor(photo);
  await run(vault, async (_, { payload }) => ack(payload));
  assert.equal(vault.state.queue[0].body.image, undefined);
  assert.equal(await restorePending(vault, backup.file, key), 1);
  assert.equal(await restorePending(vault, backup.file, key), 0);
  assert.equal(vault.state.queue[0].body.image, undefined);
  assert.equal(vault.state.queue[1].review, true);
  assert.deepEqual(vault.state.queue[1].body, draft);
  vault.state.queue[0].body.source = randomUUID();
  await assert.rejects(restorePending(vault, backup.file, key), /conflict/);
});

test("the offline worker installs every local script and leaves account requests alone", async () => {
  const { readFile } = await import("node:fs/promises");
  const { runInNewContext } = await import("node:vm");
  const root = new URL("../../public/local/", import.meta.url);
  const workerURL = "https://shop.example.test/assets/erpnext/local/sw.js";
  const handlers = new Map();
  let installed;
  let ready;
  const self = {
    location: { href: workerURL },
    addEventListener(name, fn) {
      handlers.set(name, fn);
    },
  };
  const caches = {
    async open() {
      return {
        async addAll(requests) {
          installed = requests;
        },
      };
    },
  };
  runInNewContext(await readFile(new URL("sw.js", root), "utf8"), {
    self,
    caches,
    URL,
    Request,
  });
  handlers.get("install")({
    waitUntil(promise) {
      ready = promise;
    },
  });
  await ready;
  const cached = new Set(installed.map((r) => r.url));
  assert.ok(cached.has(new URL("index.html", workerURL).href));
  assert.ok(cached.has(new URL("sales.js", workerURL).href));
  for (const request of installed) {
    assert.equal(request.credentials, "omit");
    assert.equal(request.cache, "reload");
    assert.ok(
      request.url.startsWith("https://shop.example.test/assets/erpnext/")
    );
    if (!request.url.endsWith(".js")) continue;
    const file = new URL(request.url.split("/").at(-1), root);
    const source = await readFile(file, "utf8");
    for (const [, dependency] of source.matchAll(/from "(\.\/[^"]+\.js)"/g)) {
      assert.ok(cached.has(new URL(dependency, request.url).href), dependency);
    }
  }
  const url =
    "https://shop.example.test/api/method/erpnext.selling.local_sales.snapshot";
  for (const method of ["GET", "POST"]) {
    handlers.get("fetch")({
      request: new Request(url, { method }),
      respondWith() {
        assert.fail("private snapshot should never go through Cache Storage");
      },
    });
  }
});

test("competing cashiers retry the same operation and keep prolonged contention pending", async () => {
  const first = operation();
  const second = operation();
  const vault = vaultFor(first, second);
  const sent = [];
  const api = async (_, { payload }) => {
    sent.push(payload.operation);
    if (sent.length === 2) return ack(payload);
    throw httpError(508);
  };
  await assert.rejects(run(vault, api), { status: 508 });
  assert.deepEqual(sent, [
    first.operation,
    first.operation,
    second.operation,
    second.operation,
    second.operation,
  ]);
  assert.equal(vault.state.queue[0].invoice, ack(first).name);
  assert.ok(!vault.state.queue[1].invoice && !vault.state.queue[1].review);
});

test("old profiles download missing sections on upgrade without losing cached empty sections", () => {
  const versions = { timeline: "t1", books: "b1", approvals: "a1" };
  const profile = { versions, books: {}, approvals: [] };
  assert.deepEqual(snapshotVersions(profile), { books: "b1", approvals: "a1" });
  assert.equal(versions.timeline, "t1");
  assert.deepEqual(snapshotVersions({ ...profile, timeline: [] }), versions);
  assert.deepEqual(snapshotVersions({}), {});
});
