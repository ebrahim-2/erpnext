import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { describe, it } from "node:test";
import {
  entries,
  request,
  tradeAmount,
  units,
  validate,
} from "../../public/local/ledger.js";
import { validateReturn } from "../../public/local/returns.js";
import { taxAmounts, taxTotal } from "../../public/local/taxes.js";

function invoice(kind = "sale") {
  return {
    kind,
    actor: "Clerk",
    operation: randomUUID(),
    date: "2026-12-18",
    currency: "YER",
    company: "Demo",
    party: "Party",
    control: "Control",
    lines: [
      { code: "SKU", unit: "Nos", qty: "2", rate: "100", account: "Trading" },
    ],
    adjustment: {
      subtotal: "200",
      discount: "20",
      template: "Tax",
      rows: [{ account: "Tax", rate: "10" }],
      precision: 2,
      rounding: "even",
      row_wise: false,
    },
    total: "198",
  };
}

function partial({ kind, ...body }) {
  return {
    ...body,
    task: "return",
    trade: kind,
    source: body.operation,
    operation: randomUUID(),
    quantities: ["1"],
  };
}

function balances(body) {
  return entries(body).map((r) => [
    r.account,
    units(r.debit) - units(r.credit),
  ]);
}

describe("Local invoice adjustments", () => {
  for (const kind of ["sale", "purchase"]) {
    it("balances a discounted " + kind + " and a partial return", () => {
      const b = invoice(kind);
      const sign = kind === "sale" ? 1n : -1n;
      assert.equal(validate(b, 2), units("198"));
      assert.deepEqual(balances(b), [
        ["Control", sign * units("198")],
        ["Trading", -sign * units("180")],
        ["Tax", -sign * units("18")],
      ]);
      assert.deepEqual(request(b)[1].adjustment, b.adjustment);
      const note = partial(b);
      assert.equal(validateReturn(note, 2), units("99"));
      assert.equal(tradeAmount(note, 2), units("99"));
      assert.deepEqual(balances(note), [
        ["Control", -sign * units("99")],
        ["Trading", sign * units("90")],
        ["Tax", sign * units("9")],
      ]);
    });
  }
  it("distributes discount remainders once and respects row-level rounding", () => {
    const lines = Array.from({ length: 3 }, () => ({ qty: "1", rate: "10" }));
    const adj = {
      ...invoice().adjustment,
      subtotal: "30",
      discount: "1",
      rows: [{ account: "Tax", rate: "5" }],
    };
    assert.deepEqual(
      taxAmounts(lines, adj).net,
      ["9.67", "9.66", "9.67"].map(units)
    );
    assert.equal(taxTotal(lines, adj), units("30.45"));
    assert.equal(taxTotal(lines, { ...adj, row_wise: true }), units("30.44"));
    assert.throws(() => taxTotal(lines.slice(0, 1), adj), RangeError);
  });
  it("handles negative half-cent allocation residuals under legacy rounding", () => {
    const lines = Array.from({ length: 2 }, () => ({ qty: "1", rate: "10" }));
    const adj = {
      ...invoice().adjustment,
      subtotal: "20",
      discount: "0.01",
      rounding: "legacy",
    };
    assert.deepEqual(taxAmounts(lines, adj).net, [units("10"), units("9.99")]);
  });
  it("rounds ties on integer millionths and excludes zero-value tax lines", () => {
    const b = invoice();
    b.lines[0].qty = "1";
    b.lines[0].rate = "0.05";
    Object.assign(b.adjustment, { subtotal: "0.05", discount: "0" });
    assert.deepEqual(taxAmounts(b.lines, b.adjustment).taxes, []);
    assert.equal(
      taxTotal(b.lines, { ...b.adjustment, rounding: "commercial" }),
      units("0.06")
    );
  });
  it("rejects a forged subtotal, excessive discount, invalid tax and precision loss", () => {
    const b = invoice();
    for (const patch of [
      { subtotal: "201" },
      { discount: "200" },
      { discount: "1.001" },
      { rows: [{ account: "Tax", rate: "-10" }] },
      { precision: 7 },
    ]) {
      assert.throws(
        () => validate({ ...b, adjustment: { ...b.adjustment, ...patch } }, 2),
        RangeError
      );
    }
  });
  it("converts net and tax separately without a floating point intermediate", () => {
    const b = invoice();
    b.fx = {
      base_currency: "YRN",
      account_currency: "YER",
      rate: "0.5",
      base_total: "99",
    };
    assert.equal(validate(b, 2), units("99"));
    assert.deepEqual(balances(b), [
      ["Control", units("99")],
      ["Trading", -units("90")],
      ["Tax", -units("9")],
    ]);
  });
  it("rejects an inexact foreign stock amount even when the invoice total converts exactly", () => {
    const b = invoice("purchase");
    b.stock = {
      warehouse: "Stores",
      account: "Stock",
      before: { SKU: "0" },
      standard_rates: { SKU: "100" },
      variance_accounts: { SKU: "Variance" },
    };
    b.fx = {
      base_currency: "YRN",
      account_currency: "YER",
      rate: "2",
      base_total: "396",
    };
    assert.equal(validate(b, 2), units("396"));
    assert.deepEqual(balances(b), [
      ["Control", -units("396")],
      ["Stock", units("200")],
      ["Variance", units("160")],
      ["Tax", units("36")],
    ]);
    b.fx = { ...b.fx, rate: "3", base_total: "594" };
    assert.throws(() => validate(b, 2), RangeError);
  });
  it("splits the price variance after discount and reverses only the returned quantity", () => {
    const b = invoice("purchase");
    b.stock = {
      warehouse: "Stores",
      account: "Stock",
      before: { SKU: "0" },
      standard_rates: { SKU: "100" },
      variance_accounts: { SKU: "Variance" },
    };
    assert.equal(validate(b, 2), units("218"));
    assert.deepEqual(balances(b), [
      ["Control", -units("198")],
      ["Stock", units("200")],
      ["Variance", -units("20")],
      ["Tax", units("18")],
    ]);
    const note = partial(b);
    note.stock = { ...b.stock, before: { SKU: "2" } };
    assert.equal(validateReturn(note, 2), units("109"));
    assert.deepEqual(balances(note), [
      ["Control", units("99")],
      ["Stock", -units("100")],
      ["Variance", units("10")],
      ["Tax", -units("9")],
    ]);
    delete b.stock.variance_accounts;
    assert.throws(() => validate(b, 2), RangeError);
  });
});

it("reverses included rates before taxing previous totals and previous tax amounts", () => {
  const b = invoice();
  b.lines[0].rate = "110";
  b.adjustment = {
    ...b.adjustment,
    subtotal: "220",
    discount: "0",
    rows: [
      { account: "Tax", rate: "10", inclusive: true },
      { account: "Tax2", rate: "5", base: "total", reference: 1 },
      { account: "Tax3", rate: "5", base: "amount", reference: 1 },
    ],
  };
  b.total = "232";
  assert.equal(validate(b, 2), units("232"));
  assert.equal(validateReturn(partial(b), 2), units("116"));
  assert.deepEqual(balances(b), [
    ["Control", units("232")],
    ["Trading", -units("200")],
    ["Tax", -units("20")],
    ["Tax2", -units("11")],
    ["Tax3", -units("1")],
  ]);
  b.adjustment.rows[1].reference = 2;
  assert.throws(() => validate(b, 2));
});
