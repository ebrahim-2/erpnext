import assert from "node:assert/strict";
import { test } from "node:test";
import {
  operationForm,
  operationLabel,
  verifyOperation,
} from "../../public/local/operations.js";
import {
  validate,
  request,
  accountDelta,
  units,
} from "../../public/local/ledger.js";
import { masterDirectory } from "../../public/local/masters.js";
import { priceOptions } from "../../public/local/pos.js";

const data = {
  currency: "YER",
  company: "Shop",
  user: "Clerk",
  operations: { remit: true },
  books: { precision: 2, accounts: [] },
  settlement: {
    accounts: [],
    rates: [
      {
        kind: "collection",
        currency: "YRN",
        rate: "0.25",
        quote: "Buy",
        date: "2026-01-01",
      },
    ],
  },
};
const base = {
  operation: "1c877d28-63e6-48c5-9af1-4010ae81efe3",
  actor: data.user,
  company: data.company,
  currency: data.currency,
  date: "2026-01-02",
};
function form(mode, values) {
  const read = operationForm({
    mode,
    vault: { state: { data } },
    field: (_, label, key) => ({ value: values[key] }),
    add: () => {},
    number: (s) => s.replace(/[٠-٩]/g, (d) => "٠١٢٣٤٥٦٧٨٩".indexOf(d)),
    currency: {},
    date: { value: base.date },
  });
  return { ...base, ...read() };
}
test("Arabic fees are normalized before testing for zero, and duplicate references are blocked", () => {
  const b = form("remit", {
    network: "شبكة",
    direction: "واردة",
    reference: "123",
    sender: "علي",
    receiver: "محمد",
    sentCurrency: "YER",
    sentAmount: "٢٠٠٠",
    fee: "٥٠",
  });
  assert.equal(b.fee, "50");
  assert.match(operationLabel(b), /العمولة.*50/);
  assert.equal(
    verifyOperation({ data, queue: [] }, b, base.date),
    units("2000")
  );
  assert.throws(() =>
    verifyOperation({ data, queue: [{ body: b }] }, b, base.date)
  );
});
test("Cash exchange preserves foreign units while balancing the company ledger", () => {
  const b = {
    kind: "journal",
    ...form("exchange", {
      baseBox: "YER cash",
      foreignBox: "YRN cash",
      foreignAmount: "٤٠٠",
      quote: "0",
    }),
  };
  assert.equal(validate(b, 2), units("100"));
  assert.equal(accountDelta(b, b.lines[0]), units("400"));
  assert.equal(accountDelta(b, b.lines[1]), -units("100"));
  assert.equal(request(b)[0], "erpnext.accounts.local_operations.record");
  assert.throws(() => validate({ ...b, total: "101" }, 2));
});
test("Pending edits affect only the local catalog until accepted", () => {
  const items = [
    { name: "A", item_name: "Original", stock_uom: "Nos", reference: "20" },
  ];
  const state = {
    data: {
      items,
      operations: { priceEdit: [{ name: "p", item: "A", unit: "Nos" }] },
    },
    queue: [
      {
        body: {
          task: "operation",
          mode: "priceEdit",
          target: "p",
          value: "30",
        },
      },
    ],
  };
  assert.equal(masterDirectory(state).items[0].reference, "30");
  state.queue[0].review = true;
  assert.equal(masterDirectory(state).items[0].reference, "20");
  assert.equal(items[0].reference, "20");
});

test("pending pack and stock prices apply to their exact list entries only", () => {
  const common = { start: "2026-01-01", default: true };
  const item = {
    name: "A",
    stock_uom: "Nos",
    reference: "25",
    prices: [
      { ...common, name: "unit", uom: "Nos", rate: "25" },
      { ...common, name: "pack", uom: "Box", rate: "216" },
      { ...common, name: "buyer", uom: "Box", customer: "M", rate: "180" },
      { ...common, name: "other", uom: "Box", default: false, rate: "240" },
    ],
  };
  const edit = (target, value) => ({
    body: { task: "operation", mode: "priceEdit", target, value },
  });
  const state = {
    data: {
      items: [item],
      books: { buy_items: [item] },
      operations: {
        priceEdit: [
          { name: "pack", item: "A", unit: "Box" },
          { name: "unit", item: "A", unit: "Nos" },
        ],
      },
    },
    queue: [edit("pack", "192")],
  };
  const current = () => masterDirectory(state).items[0];
  const rates = (uom) =>
    priceOptions(current(), "M", "2026-01-05", uom).map((p) => p.rate);
  assert.deepEqual(rates("Box"), ["180", "192", "240"]);
  assert.equal(current().reference, "25");
  state.queue.push(edit("unit", "23"));
  assert.deepEqual(rates("Nos"), ["23"]);
  assert.equal(current().reference, "23");
  assert.deepEqual(rates("Box"), ["180", "192", "240"]);
  assert.equal(item.prices[1].rate, "216");
  assert.equal(masterDirectory(state).buy_items[0], item);
  state.queue[0].blocked = true;
  assert.deepEqual(rates("Box"), ["180", "216", "240"]);
  state.queue[1].included = true;
  assert.equal(current(), item);
});
