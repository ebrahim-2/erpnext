import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { test } from "node:test";

import { cashProjection } from "../../public/local/cash_count.js";
import { invoices } from "../../public/local/debts.js";
import {
  accountDelta,
  entries,
  request,
  units,
  validate,
} from "../../public/local/ledger.js";
import { verifySettlement } from "../../public/local/settlement.js";

function example(pay = false, synced = false) {
  const date = "2026-12-18",
    center = "Main",
    currency = "YER";
  const common = { date, actor: "Administrator", company: "Test" };
  const control = pay ? "Payable" : "Receivable",
    party = "Party";
  const base = {
    name: "base",
    account_type: "Cash",
    account_currency: currency,
    balance: "1000",
  };
  const cash = { ...base, name: "cash", account_currency: "YRN" };
  const invoice = {
    ...common,
    operation: randomUUID(),
    kind: pay ? "purchase" : "sale",
    party,
    control,
    currency: "YRN",
    total: "300",
    fx: {
      base_currency: currency,
      rate: "0.2",
      account_currency: "YRN",
      base_total: "60",
    },
    lines: [
      {
        qty: "3",
        rate: "100",
        account: pay ? "Expense" : "Sales",
        unit: "Nos",
        code: "Item",
      },
    ],
  };
  const partyField = pay ? "supplier" : "customer";
  const serverInvoice = {
    name: "INV-01",
    posting_date: date,
    currency: "YRN",
    party_account_currency: "YRN",
    conversion_rate: "0.2",
    outstanding_amount: "300",
    [pay ? "credit_to" : "debit_to"]: control,
    [partyField]: party,
  };
  const kind = pay ? "payment" : "collection";
  const quote = {
    currency: "YRN",
    quote: "branch-rate",
    rate: pay ? "0.3" : "0.25",
  };
  const paid = pay ? "30" : "25";
  const body = {
    ...common,
    kind,
    currency,
    control,
    amount: "200",
    operation: randomUUID(),
    source: synced ? "" : invoice.operation,
    against: synced ? serverInvoice.name : "",
    outstanding: "300",
    [partyField]: party,
    settlement: {
      ...quote,
      center,
      original_rate: "0.2",
      total: pay ? "60" : "50",
      value: "40",
      gain_account: pay ? "loss" : "gain",
      round_even: true,
      precision: 2,
      payments: [
        { ...quote, account: cash.name, amount: "100", value: paid },
        {
          account: base.name,
          currency,
          amount: paid,
          value: paid,
          quote: "",
          rate: "1",
        },
      ],
    },
  };
  const state = {
    queue: synced ? [] : [{ body: invoice }],
    data: {
      currency,
      books: { can_read_ledger: true, precision: 2, accounts: [base] },
      fx: {
        accounts: [
          { name: control, account_currency: "YRN", account_type: control },
        ],
      },
      cash_count: { accounts: [base, cash], as_of: date },
      settlement: {
        round_even: true,
        gain: "gain",
        loss: "loss",
        accounts: [cash],
        invoices: synced ? [serverInvoice] : [],
        rates: [{ ...quote, kind, center, date, expires: "2026-12-21" }],
      },
    },
  };
  return { body, state };
}

for (const pay of [false, true]) {
  for (const synced of [false, true]) {
    test(
      "settle " +
        (synced ? "a synchronized" : "a pending") +
        " " +
        (pay ? "purchase" : "sales") +
        " invoice",
      () => {
        const { state, body } = example(pay, synced);
        const sign = pay ? -1n : 1n;
        assert.equal(validate(body, 2), units(pay ? "60" : "50"));
        assert.deepEqual(request(body), [
          "erpnext.accounts.local_settlement.post",
          { payload: body },
        ]);
        verifySettlement(state, body);
        const rows = entries(body);
        assert.equal(
          rows.reduce(
            (total, r) => total + units(r.debit) - units(r.credit),
            0n
          ),
          0n
        );
        assert.equal(accountDelta(body, rows[2]), -sign * units("200"));
        assert.equal(accountDelta(body, rows[3]), units(pay ? "20" : "-10"));
        state.queue.push({ body });
        assert.equal(invoices(state, pay).rows[0].remaining, units("100"));
        assert.equal(
          cashProjection(state, "cash", body.date).expected,
          units("1000") + sign * units("100")
        );
        const base = cashProjection(state, "base", body.date);
        assert.equal(
          base.expected,
          units("1000") + sign * units(pay ? "30" : "25")
        );
        assert.deepEqual(base.depends, [body.operation]);
        assert.throws(() => verifySettlement(state, body), RangeError);
      }
    );
  }
}

test("approval requests do not change debt or cash or permit a duplicate allocation", () => {
  const { state, body } = example();
  body.workflow = "e".repeat(64);
  validate(body, 2);
  state.queue.push({ body, hold: true });
  assert.equal(invoices(state, false).rows[0].remaining, units("300"));
  assert.equal(
    cashProjection(state, "cash", body.date).expected,
    units("1000")
  );
  assert.throws(() => verifySettlement(state, body), RangeError);
});
test("reject quote changes and stale prices on the first invalid day", () => {
  const { state, body } = example();
  verifySettlement(state, { ...body, date: "2026-12-20" });
  assert.throws(
    () => verifySettlement(state, { ...body, date: "2026-12-21" }),
    RangeError
  );
  state.data.settlement.rates[0].quote = "replacement";
  assert.throws(() => verifySettlement(state, body), RangeError);
});
test("backup validation rejects altered values, duplicated accounts and unrelated actions", () => {
  const { body } = example();
  assert.throws(
    () => validate({ ...body, original: randomUUID() }),
    RangeError
  );
  assert.throws(() => validate({ ...body, workflow: "invalid" }), RangeError);
  assert.throws(() => validate({ ...body, outstanding: "199.99" }), RangeError);
  const [foreign, base] = body.settlement.payments;
  foreign.value = "26";
  assert.throws(() => validate(body), RangeError);
  foreign.value = "25";
  foreign.account = base.account;
  assert.throws(() => validate(body), RangeError);
});
