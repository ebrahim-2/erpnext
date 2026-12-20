import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { it } from "node:test";
import {
  entries,
  request,
  units,
  validate,
} from "../../public/local/ledger.js";
import {
  returnAvailability,
  returnPayload,
  validateReturn,
} from "../../public/local/returns.js";
import {
  denominationTotal,
  verifyCash,
  beginCash,
  scanItem,
  verifyPacks,
} from "../../public/local/pos.js";
import { cashProjection } from "../../public/local/cash_count.js";
import { capture, refill } from "../../public/local/recovery.js";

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

it("keeps receipt photos out of credit balances and return limits", () => {
  for (const kind of ["sale", "purchase"]) {
    const invoice = { body: { ...sale, kind, cash: undefined } };
    const photo = {
      body: { task: "operation", mode: "photo", source: sale.operation },
    };
    const state = {
      data: {
        ...data,
        user: sale.actor,
        company: sale.company,
        books: {
          ...data.books,
          permissions: { [kind]: true },
          from_date: sale.date,
          to_date: sale.date,
        },
      },
      queue: [invoice, photo],
    };
    const available = () => returnAvailability(invoice, state, sale.date);
    assert.equal(available().balance, units("200"));
    photo.review = true;
    assert.equal(available().full, true);
    state.queue.push({
      body: {
        kind: kind === "sale" ? "collection" : "payment",
        source: sale.operation,
        amount: "35",
      },
    });
    assert.equal(available().balance, units("165"));
    assert.equal(available().full, false);
  }
});

it("retains a scanned pack through form recovery and validates its conversion", () => {
  const record = {
    name: "SKU",
    stock_uom: "Nos",
    units: [
      { unit: "Nos", factor: "1", whole: true },
      { unit: "Box", factor: "12", whole: true },
    ],
    barcodes: [{ barcode: "ABC", unit: "Box" }],
  };
  const catalog = { items: [record] };
  const qty = {};
  const item = {
    name: "code",
    value: "",
    dataset: {},
    closest: () => ({ querySelector: () => qty }),
    setPack: ({ unit, factor }) => {
      item.dataset.pack = unit;
      item.dataset.packFactor = factor;
    },
    dispatchEvent: (e) => {
      if (e.type === "change") item.dataset = {};
    },
  };
  const form = { querySelectorAll: () => [item] };
  const scan = { value: "ABC", dispatchEvent: () => {} };
  scanItem(scan, form, catalog.items, catalog, null, String);
  scan.onchange();
  assert.equal(qty.value, "12");
  const saved = capture(form);
  item.dataset = {};
  assert.equal(refill(form, saved), true);
  assert.deepEqual(item.dataset, { pack: "Box", packFactor: "12" });
  const line = {
    ...sale.lines[0],
    qty: qty.value,
    rate: "18",
    pack_unit: item.dataset.pack,
    pack_factor: item.dataset.packFactor,
  };
  const body = { ...sale, total: "216", lines: [line] };
  assert.equal(validate(body, 2), units("216"));
  verifyPacks(body.lines, catalog);
  assert.deepEqual(request(body)[1].lines, [line]);
  assert.throws(() => verifyPacks([{ ...line, qty: "13" }], catalog));
  for (const bad of [
    { pack_unit: "Nos" },
    { pack_factor: "0" },
    { pack_factor: undefined },
  ])
    assert.throws(() => validate({ ...body, lines: [{ ...line, ...bad }] }, 2));
  record.units[1].factor = "6";
  assert.throws(() => verifyPacks(body.lines, catalog));
  assert.throws(() => verifyPacks(body.lines, null));
  verifyPacks(sale.lines, null);
});

it("returns single stock units from a pack after its conversion changes", () => {
  const line = {
    ...sale.lines[0],
    qty: "12",
    rate: "18",
    pack_unit: "Box",
    pack_factor: "12",
  };
  const invoice = { body: { ...sale, lines: [line], total: "216" } };
  const state = {
    data: {
      ...data,
      user: sale.actor,
      company: sale.company,
      books: {
        ...data.books,
        precision: 2,
        permissions: { sale: true },
        accounts: [...accounts, { name: "Debtors" }, { name: "Trading" }],
        from_date: sale.date,
        to_date: sale.date,
      },
    },
    queue: [invoice],
  };
  const note = returnPayload(
    state,
    invoice,
    sale.date,
    randomUUID(),
    [{ qty: "1" }],
    refund.cash
  );
  assert.equal(validateReturn(note, 2), units("18"));
  assert.deepEqual(note.lines, [{ ...sale.lines[0], qty: "12", rate: "18" }]);
  assert.equal(invoice.body.lines[0].pack_factor, "12");
});
