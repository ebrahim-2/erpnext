import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { it } from "node:test";
import {
  entries,
  request,
  units,
  validate,
} from "../../public/local/ledger.js";
import { validateReturn } from "../../public/local/returns.js";
import {
  denominationTotal,
  verifyCash,
  beginCash,
} from "../../public/local/pos.js";
import { cashProjection } from "../../public/local/cash_count.js";

const sale = {
  kind: "sale",
  actor: "Clerk",
  operation: randomUUID(),
  date: "2026-12-18",
  currency: "YER",
  company: "Demo",
  party: "Customer",
  control: "Debtors",
  lines: [
    { code: "SKU", unit: "Nos", qty: "2", rate: "100", account: "Trading" },
  ],
  total: "200",
  cash: {
    account: "Till",
    shift: "Morning",
    tendered: "250",
    payment: randomUUID(),
  },
};
const { kind, ...source } = sale;
const refund = {
  ...source,
  trade: kind,
  task: "return",
  source: sale.operation,
  operation: randomUUID(),
  quantities: ["1"],
  cash: { payment: randomUUID(), account: "Till", shift: "Morning" },
};
const accounts = [
  {
    name: "Till",
    account_currency: "YER",
    account_type: "Cash",
    balance: "500",
  },
];
const data = {
  pos: true,
  cash_count: { accounts, as_of: sale.date, shifts: [] },
  books: { currency: "YER", accounts, closed: [], can_read_ledger: true },
};

it("posts cash sale and partial refund without counting the tender or duplicating debt", () => {
  assert.equal(validate(sale, 2), units("200"));
  assert.equal(validateReturn(refund, 2), units("100"));
  assert.deepEqual(request(sale)[1].cash, sale.cash);
  const queue = [sale, refund].map((body) => ({ body }));
  const result = cashProjection({ data, queue }, "Till", sale.date);
  assert.equal(result.expected, units("600"));
  assert.deepEqual(result.depends, [sale.operation, refund.operation]);
  for (const b of [sale, refund])
    assert.equal(
      entries(b)
        .filter((r) => r.account === "Debtors")
        .reduce((n, r) => n + units(r.debit) - units(r.credit), 0n),
      0n
    );
});
it("rejects mismatched shifts, duplicate payment IDs and insufficient tender", () => {
  const state = { data, queue: [] };
  beginCash(state, sale);
  assert.throws(() =>
    verifyCash(state, { ...sale, cash: { ...sale.cash, shift: "Other" } })
  );
  for (const bad of [
    { tendered: "199.99" },
    { payment: sale.operation },
    { shift: "" },
  ])
    assert.throws(() =>
      validate({ ...sale, cash: { ...sale.cash, ...bad } }, 2)
    );
});
it("counts denominations with exact currency precision", () => {
  assert.equal(
    denominationTotal("100 × 3، 0.25 * 5", 2, (v) => v),
    "301.25"
  );
  for (const bad of ["100", "1 × -1", "0.005 x 5", "1 x 1.5"])
    assert.throws(() => denominationTotal(bad, 2, (v) => v));
});

it("restricts price suggestions to active lists and the selected customer", async () => {
  const { priceOptions } = await import("../../public/local/pos.js");
  const common = { start: "2026-01-01", default: true };
  const item = {
    prices: [
      { ...common, rate: "100" },
      { ...common, customer: "M", rate: "85" },
      { ...common, customer: "N", rate: "75" },
      { ...common, rate: "5", end: "2026-01-15" },
      { ...common, rate: "70", default: false },
    ],
  };
  assert.deepEqual(
    priceOptions(item, "M", "2026-01-20").map((p) => p.rate),
    ["85", "100", "70"]
  );
  assert.deepEqual(
    priceOptions(item, "", "2026-01-20").map((p) => p.rate),
    ["100", "70"]
  );
});

it("keeps package and stock unit prices independent", async () => {
  const { priceOptions } = await import("../../public/local/pos.js");
  const item = {
    stock_uom: "Nos",
    prices: [
      { uom: "Box", rate: "216", start: "2026-01-01" },
      { uom: "Nos", rate: "25", start: "2026-01-01" },
    ],
  };
  assert.deepEqual(
    priceOptions(item, "", "2026-01-01").map((p) => p.rate),
    ["25"]
  );
  assert.deepEqual(
    priceOptions(item, "", "2026-01-01", "Box").map((p) => p.rate),
    ["216"]
  );
});
