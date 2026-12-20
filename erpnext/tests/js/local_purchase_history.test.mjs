import assert from "node:assert/strict";
import { test } from "node:test";
import { purchaseHistory } from "../../public/local/posting.js";

const item = {
  name: "P",
  stock_uom: "Nos",
  unit: "وحدة",
  history: [
    ["A", "2026-03-01", "وحدة", "100", "YER"],
    ["B", "2026-03-01", "وحدة", "77", "YER"],
  ],
};
const data = {
  user: "u",
  company: "c",
  books: { permissions: { purchase: true } },
};
const body = {
  kind: "purchase",
  actor: "u",
  company: "c",
  party: "A",
  currency: "YRN",
  date: "2026-03-04",
  operation: "1",
  lines: [{ code: "P", unit: "Nos", rate: "24" }],
};
const history = (...queue) =>
  purchaseHistory({ data, queue }, item, "A", "2026-03-04");

test("supplier history separates pending prices from the server and respects date and currency", () => {
  assert.deepEqual(history({ body }), [
    ["2026-03-04", "وحدة", "24", "YRN", true],
    ["2026-03-01", "وحدة", "100", "YER", false],
  ]);
  for (const extra of [
    { actor: "other" },
    { company: "other" },
    { party: "B" },
    { date: "2026-03-05" },
    { kind: "sale" },
    { original: "1" },
  ])
    assert.deepEqual(history({ body: { ...body, ...extra } }), history());
  assert.deepEqual(
    purchaseHistory(
      { data: { ...data, books: { permissions: {} } }, queue: [{ body }] },
      item,
      "A"
    ),
    []
  );
});

test("a receipt, rejection or local reversal removes the pending price", () => {
  for (const state of [
    "invoice",
    "hold",
    "review",
    "blocked",
    "included",
    "resolved",
  ])
    assert.deepEqual(history({ body, [state]: true }), history());
  assert.deepEqual(
    history({ body }, { body: { ...body, original: "1", operation: "2" } }),
    history()
  );
});
