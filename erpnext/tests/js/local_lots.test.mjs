import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { test } from "node:test";

import {
  invoiceStock,
  movements,
  stockCatalog,
  validateInventory,
} from "../../public/local/inventory.js";
import { enqueue, units } from "../../public/local/ledger.js";
import {
  batchDependency,
  checkTracking,
  countBefore,
  resolveBatchRefs,
  translatedBatchRef,
  validateBatch,
} from "../../public/local/tracking.js";

function fixture() {
  const actor = "operator",
    company = "Store",
    currency = "YER";
  const item = {
    name: "Device",
    item_name: "جهاز",
    stock_uom: "Nos",
    has_serial_no: 1,
    has_batch_no: 1,
    units: [{ unit: "Nos", factor: "1", whole: true }],
    batches: [{ batch: "OLD", label: "OLD-01", warehouse: "W", qty: "3" }],
    serials: ["X", "Y", "Z"].map((serial) => ({
      serial,
      warehouse: "W",
      batch: "OLD",
    })),
  };
  const state = {
    data: {
      user: actor,
      company,
      currency,
      books: {
        can_read_ledger: true,
        permissions: { sale: true, purchase: true },
      },
      inventory: {
        items: [item],
        precision: 3,
        warehouses: ["W"],
        can_move: true,
        can_batch: true,
        balances: [{ item: item.name, warehouse: "W", qty: "3" }],
      },
    },
    queue: [],
  };
  const header = {
    actor,
    company,
    currency,
    date: "2026-12-18",
    operation: randomUUID(),
    item: item.name,
  };
  const batch = {
    ...header,
    task: "batch",
    label: "NEW-02",
    expiry: "2027-12-18",
  };
  assert.ok(validateBatch(batch));
  enqueue(state, batch);
  const local = stockCatalog(state).items[0].batches[0].batch;
  const receipt = {
    ...header,
    task: "inventory",
    action: "receipt",
    operation: randomUUID(),
    warehouse: "W",
    unit: "Nos",
    factor: "1",
    qty: "2",
    before: "3",
    rate: "25",
    recorded_time: "14:30:00",
    tracking: { batch: local, serials: ["A", "B"] },
  };
  return { state, batch, receipt, local };
}

test("local batch IDs resolve by actor, company and item for movements and invoice lines", () => {
  const { state, batch, receipt, local } = fixture();
  assert.equal(state.data.inventory.items[0].batches.length, 1);
  assert.throws(
    () => validateBatch({ ...batch, expiry: "2026-02-30" }),
    RangeError
  );
  assert.throws(
    () => validateBatch({ ...batch, label: "<script>" }),
    RangeError
  );
  const invoice = {
    ...batch,
    task: undefined,
    kind: "purchase",
    currency: "USD",
    operation: randomUUID(),
    stock: invoiceStock(
      state,
      "purchase",
      "W",
      [{ code: "Device", unit: "Nos", qty: "2" }],
      { Device: structuredClone(receipt.tracking) },
      false,
      batch.date
    ),
  };
  const [parent] = state.queue;
  assert.equal(batchDependency(receipt, state.queue), parent);
  assert.equal(batchDependency(invoice, state.queue), parent);
  for (const patch of [
    { actor: "other" },
    { company: "other" },
    { item: "other" },
  ])
    assert.ok(batchDependency({ ...receipt, ...patch }, state.queue).review);
  parent.invoice = "NATIVE-BATCH-ID";
  resolveBatchRefs(state, receipt);
  resolveBatchRefs(state, invoice);
  assert.equal(receipt.tracking.batch, parent.invoice);
  assert.equal(invoice.stock.tracking.Device.batch, parent.invoice);
  assert.equal(translatedBatchRef(state, local), parent.invoice);
  assert.equal(batchDependency(invoice, state.queue), null);
  assert.equal(stockCatalog(state).items[0].batches[0].batch, parent.invoice);
});

test("offline counts update the selected batch while preserving other serials and Bin totals", () => {
  const { state, receipt, local } = fixture();
  assert.ok(validateInventory(receipt));
  enqueue(state, receipt);
  const item = stockCatalog(state).items[0];
  const prior = countBefore(state, item, "W", local);
  assert.deepEqual(prior, { qty: "2", serials: ["A", "B"] });
  const { rate, ...header } = receipt;
  const count = {
    ...header,
    action: "count",
    operation: randomUUID(),
    before: "5",
    qty: "4",
    tracking: { batch: local, serials: ["B"] },
    count_before: prior,
  };
  assert.ok(validateInventory(count));
  assert.equal(movements(count)[0].after, units("4"));
  assert.throws(
    () => validateInventory({ ...count, recorded_time: "24:00:00" }),
    RangeError
  );
  assert.throws(() => validateInventory({ ...count, qty: "2" }), RangeError);
  assert.throws(
    () =>
      checkTracking(
        state,
        item,
        "W",
        { batch: local, serials: ["X"] },
        units("1"),
        "count",
        count.date,
        prior
      ),
    RangeError
  );
  checkTracking(
    state,
    item,
    "W",
    count.tracking,
    units("1"),
    "count",
    count.date,
    prior
  );
  enqueue(state, count);
  assert.deepEqual(countBefore(state, item, "W", local), {
    qty: "1",
    serials: ["B"],
  });
  assert.deepEqual(countBefore(state, item, "W", "OLD"), {
    qty: "3",
    serials: ["X", "Y", "Z"],
  });
  assert.throws(
    () =>
      checkTracking(
        state,
        item,
        "W",
        count.tracking,
        units("1"),
        "count",
        count.date,
        prior
      ),
    RangeError
  );
  const zero = {
    ...count,
    operation: randomUUID(),
    before: "4",
    qty: "3",
    tracking: { batch: local, serials: [] },
    count_before: countBefore(state, item, "W", local),
  };
  assert.ok(validateInventory(zero));
  enqueue(state, zero);
  assert.deepEqual(countBefore(state, item, "W", local), {
    qty: "0",
    serials: [],
  });
  assert.deepEqual(
    invoiceStock(
      state,
      "sale",
      "W",
      [{ code: "Device", qty: "1", unit: "Nos" }],
      { Device: { batch: "OLD", serials: ["Y"] } },
      false,
      count.date
    ).before,
    { Device: "3" }
  );
});

test("awaiting approval never adds units to available stock", () => {
  const { state, receipt, local } = fixture();
  state.data.approvals = { rules: { inventory: "a".repeat(64) } };
  enqueue(state, receipt);
  assert.equal(state.queue[1].hold, true);
  const item = stockCatalog(state).items[0];
  assert.deepEqual(countBefore(state, item, "W", local), {
    qty: "0",
    serials: [],
  });
  assert.throws(
    () =>
      invoiceStock(
        state,
        "sale",
        "W",
        [{ code: "Device", qty: "2", unit: "Nos" }],
        { Device: receipt.tracking },
        false,
        receipt.date
      ),
    RangeError
  );
  assert.deepEqual(
    invoiceStock(
      state,
      "sale",
      "W",
      [{ code: "Device", qty: "1", unit: "Nos" }],
      { Device: { batch: "OLD", serials: ["Y"] } },
      false,
      receipt.date
    ).before,
    { Device: "3" }
  );
});

test("standard costs and variance accounts are copied only where applicable", () => {
  const { state, receipt } = fixture();
  const [item] = state.data.inventory.items;
  Object.assign(item, { standard_rate: "25", variance_account: "PPV" });
  Object.assign(state.data.books, {
    perpetual: true,
    warehouse_accounts: { W: "Stock" },
  });
  assert.throws(
    () => validateInventory({ ...receipt, standard_rate: "30" }),
    RangeError
  );
  const lines = [{ code: item.name, unit: "Nos", qty: "2" }];
  const purchase = invoiceStock(
    state,
    "purchase",
    "W",
    lines,
    { Device: receipt.tracking },
    false,
    receipt.date
  );
  assert.deepEqual(purchase.standard_rates, { Device: "25" });
  assert.deepEqual(purchase.variance_accounts, { Device: "PPV" });
  const sale = invoiceStock(
    state,
    "sale",
    "W",
    lines,
    { Device: { batch: "OLD", serials: ["X", "Y"] } },
    false,
    receipt.date
  );
  assert.deepEqual(sale.standard_rates, { Device: "25" });
  assert.equal(sale.variance_accounts, undefined);
});
