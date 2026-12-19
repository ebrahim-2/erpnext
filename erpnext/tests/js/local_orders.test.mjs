import assert from "node:assert/strict";
import { test } from "node:test";
import { validateOrder, verifyOrder } from "../../public/local/orders.js";
import {
  availableToReserve,
  stockAlerts,
} from "../../public/local/inventory.js";
import { projectedCosts } from "../../public/local/valuation.js";
import {
  units,
  active,
  dependency,
  setDependencies,
} from "../../public/local/ledger.js";
import { ruleFor } from "../../public/local/approval.js";

const date = "2026-12-19";
const warehouse = "Store";
function order(mode, source = "") {
  const purchase = mode === "purchaseReceipt" || mode === "purchaseOrder";
  const b = {
    task: "order",
    mode,
    company: "Business",
    actor: "operator",
    date,
    due: date,
    operation: crypto.randomUUID(),
    source,
    trade: purchase ? "purchase" : "sale",
    reserve: false,
    currency: "YER",
    warehouse,
    party: purchase ? "Supplier" : "Customer",
    lines: [
      {
        code: "Paper",
        qty: "1",
        unit: "Nos",
        rate: "60",
        account: purchase ? "Expense" : "Income",
      },
    ],
    total: "60",
  };
  if (mode === "purchaseReceipt")
    b.stock = { warehouse, before: { Paper: "1" }, account: "Asset" };
  if (mode === "deliveryNote") b.stock = { warehouse, before: { Paper: "2" } };
  return b;
}
function setup() {
  const item = {
    name: "Paper",
    stock_uom: "Nos",
    is_stock_item: true,
    units: [{ unit: "Nos", factor: "1" }],
  };
  const data = {
    company: "Business",
    user: "operator",
    currency: "YER",
    items: [item],
    customers: [{ name: "Customer" }],
    orders: [
      "quotation",
      "salesOrder",
      "purchaseOrder",
      "deliveryNote",
      "purchaseReceipt",
      "reserve",
    ],
    books: {
      from_date: date,
      to_date: date,
      can_read_ledger: true,
      precision: 2,
      perpetual: true,
      stock_account: "Unbilled",
      warehouse_accounts: { Store: "Asset" },
      permissions: { sale: true, purchase: true },
      defaults: { expense: "Expense" },
      buy_items: [item],
      suppliers: [{ name: "Supplier" }],
    },
    inventory: {
      items: [item],
      warehouses: [warehouse],
      can_invoice: true,
      precision: 3,
      balances: [{ item: "Paper", warehouse, qty: "1", value: "60" }],
    },
  };
  return { data, queue: [] };
}
test("only receipts and delivery notes move stock, without creating invoice balances", () => {
  const state = setup();
  const po = order("purchaseOrder"),
    receipt = order("purchaseReceipt", po.operation),
    quote = order("quotation"),
    so = order("salesOrder", quote.operation),
    delivery = order("deliveryNote", so.operation);
  for (const body of [po, receipt, quote, so, delivery]) {
    assert.equal(verifyOrder(state, body, date), units("60"));
    assert.equal(active({ body }), false);
    assert.equal(
      ruleFor(body, { approvals: { rules: { sale: true, purchase: true } } }),
      undefined
    );
    state.queue.push({ body });
  }
  const postings = projectedCosts(state);
  assert.equal(postings.size, 2);
  assert.equal(
    postings.get(receipt.operation).find((r) => r.account === "Unbilled")
      .credit,
    "60.00"
  );
  assert.equal(
    postings.get(delivery.operation).find((r) => r.account === "Expense").debit,
    "60.00"
  );
  assert.throws(() =>
    verifyOrder(state, order("salesOrder", quote.operation), date)
  );
  assert.throws(() =>
    verifyOrder(state, order("deliveryNote", so.operation), date)
  );
  assert.throws(() => validateOrder({ ...so, total: "0" }));
  assert.throws(() => validateOrder({ ...po, reserve: true }));
});
test("pending and confirmed reservations are counted once and release on delivery", () => {
  const state = setup(),
    so = { ...order("salesOrder"), reserve: true };
  verifyOrder(state, so, date);
  state.queue.push({ body: so });
  assert.equal(availableToReserve(state, "Paper", warehouse), 0n);
  assert.throws(() =>
    verifyOrder(state, { ...so, operation: crypto.randomUUID() }, date)
  );
  state.data.inventory.balances[0].reserved = "1";
  state.queue[0].included = true;
  assert.equal(availableToReserve(state, "Paper", warehouse), 0n);
  const dn = order("deliveryNote", so.operation);
  dn.stock.before.Paper = "1";
  state.queue.push({ body: dn });
  assert.equal(availableToReserve(state, "Paper", warehouse), 0n);
});
test("threshold and expiry alerts ignore depleted, remote and later lots", () => {
  const state = setup(),
    item = state.data.items[0];
  item.reorder = { Store: "1" };
  item.has_batch_no = true;
  item.batches = [
    { batch: "expired", warehouse, qty: "0.5", expiry: "2026-12-17" },
    { batch: "soon", warehouse, qty: "0.5", expiry: "2027-01-18" },
    { batch: "later", warehouse, qty: "1", expiry: "2027-01-19" },
    { batch: "depleted", warehouse, qty: "0", expiry: date },
    { batch: "other", warehouse: "Remote", qty: "1", expiry: date },
  ];
  const alerts = stockAlerts(state, item, warehouse, date);
  assert.equal(alerts.length, 3);
  assert.match(alerts[0], /مخزون منخفض/);
  assert.match(alerts[1], /expired/);
  assert.match(alerts[2], /soon/);
});

test("reservations wait for pending receipts and guard later issues in that bin", () => {
  const receipt = { body: order("purchaseReceipt") };
  const reserve = { body: { ...order("salesOrder"), reserve: true } };
  const issue = { body: order("deliveryNote", reserve.body.operation) };
  const unrelated = {
    body: {
      ...reserve.body,
      warehouse: "Remote",
      operation: crypto.randomUUID(),
    },
  };
  const queue = [receipt, reserve, issue, unrelated];
  assert.equal(dependency(reserve, queue), receipt);
  assert.equal(dependency(issue, queue), reserve);
  assert.ok(!dependency(unrelated, queue));
  receipt.review = true;
  setDependencies(queue);
  assert.equal(reserve.blocked, true);
  assert.equal(issue.blocked, true);
  assert.equal(unrelated.blocked, false);
});
