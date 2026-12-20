import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { test } from "node:test";
import {
  accountDelta,
  controlAmount,
  converted,
  entries,
  invoiceMovements,
  request,
  setDependencies,
  tradeAmount,
  units,
  updateSnapshot,
  validate,
  active,
} from "../../public/local/ledger.js";
import { validateReturn } from "../../public/local/returns.js";
import { checkTracking } from "../../public/local/tracking.js";

function invoice() {
  const lines = ["A", "B"].map((code) => ({
    code,
    qty: "2",
    rate: "100",
    unit: "Nos",
    account: "Sales",
  }));
  return {
    kind: "sale",
    actor: "cashier",
    company: "Company",
    operation: randomUUID(),
    date: "2026-12-18",
    party: "Client",
    control: "Receivable",
    currency: "YRN",
    lines,
    total: "400",
    fx: {
      account_currency: "YRN",
      base_currency: "YER",
      rate: "0.25",
      base_total: "100",
    },
  };
}
function credit(source) {
  const { kind, operation, ...body } = source;
  return {
    ...body,
    task: "return",
    trade: kind,
    operation: randomUUID(),
    source: operation,
    quantities: ["0", "1"],
  };
}

test("partial credit keeps the source and separates base and control amounts", () => {
  const original = invoice(),
    note = credit(original);
  assert.equal(validate(original, 2), units("100"));
  assert.deepEqual(request(original)[1].fx, original.fx);
  assert.equal(validateReturn(note, 2), units("25"));
  assert.equal(tradeAmount(note), units("100"));
  assert.equal(controlAmount(note), units("100"));
  const [party, sales] = entries(note);
  assert.equal(accountDelta(note, party), units("-100"));
  assert.equal(accountDelta(note, sales), units("25"));
  assert.equal(units(party.credit), units(sales.debit));
  note.fx = { ...note.fx, account_currency: "YER" };
  assert.equal(controlAmount(note), units("25"));
  assert.equal(accountDelta(note, party), units("-25"));
  assert.equal(original.lines[1].qty, "2");
});

test("recovery rejects invalid credit quantities and rate discrepancies", () => {
  const note = credit(invoice());
  for (const quantities of [
    [],
    ["1"],
    ["0", "0"],
    ["0", "3"],
    ["-1", "0"],
    [0, "1"],
  ]) {
    assert.throws(() => validateReturn({ ...note, quantities }, 2), RangeError);
  }
  assert.throws(
    () => validateReturn({ ...note, fx: { ...note.fx, base_total: "99" } }, 2),
    RangeError
  );
  assert.throws(
    () => converted(units("100"), { rate: "0.250000001" }, 2),
    RangeError
  );
  assert.equal(
    converted(units("10000000"), { rate: "0.250000001" }, 2),
    units("2500000.01")
  );
});

test("partial stock returns move only selected items and invert both directions", () => {
  const note = credit(invoice());
  note.stock = { warehouse: "W", before: { B: "2" } };
  assert.deepEqual(invoiceMovements(note), [
    { item: "B", warehouse: "W", before: units("2"), after: units("3") },
  ]);
  note.trade = "purchase";
  note.stock.account = "Stock";
  assert.equal(invoiceMovements(note)[0].after, units("1"));
  assert.equal(entries(note)[1].account, "Stock");
  note.stock.before.B = "0";
  assert.throws(() => invoiceMovements(note), RangeError);
});

test("a disputed credit holds later settlements until its receipt arrives", () => {
  const original = invoice(),
    note = credit(original);
  const state = {
    queue: [
      { body: original, invoice: "INV" },
      { body: note, review: true },
      { body: { kind: "payment", against: "INV" } },
      { body: { kind: "collection", against: "INV" } },
    ],
  };
  setDependencies(state.queue);
  assert.equal(state.queue[2].blocked, false);
  assert.equal(state.queue[3].blocked, true);
  Object.assign(state.queue[1], { review: false, invoice: "CR" });
  setDependencies(state.queue);
  assert.equal(state.queue[3].blocked, false);
  assert.equal(active(state.queue[1]), true);
  updateSnapshot(state, { confirmed: [] });
  assert.equal(active(state.queue[1]), false);
});

test("offline receipt and transfer change serial locations and batch availability", () => {
  const item = {
    name: "B",
    has_batch_no: true,
    has_serial_no: true,
    serials: [],
    batches: [{ batch: "LOT", warehouse: "", qty: "0" }],
  };
  const tracking = { batch: "LOT", serials: ["S1"] };
  const receipt = {
    task: "inventory",
    item: "B",
    warehouse: "W",
    action: "receipt",
    qty: "1",
    tracking,
  };
  const state = {
    queue: [
      { body: receipt },
      { body: { ...receipt, action: "transfer", target: "T" } },
    ],
  };
  const check = (warehouse, pick = tracking) =>
    checkTracking(
      state,
      item,
      warehouse,
      pick,
      units("1"),
      "sale",
      "2026-12-18"
    );
  assert.throws(() => check("W"), RangeError);
  assert.throws(
    () => check("T", { batch: "LOT", serials: ["S2"] }),
    RangeError
  );
  check("T");
  item.batches[0].expiry = "2026-12-17";
  assert.throws(() => check("T"), RangeError);
});
