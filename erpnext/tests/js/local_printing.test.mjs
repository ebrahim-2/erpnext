import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { it } from "node:test";
import { csv, voucher, shareText } from "../../public/local/printing.js";
import {
  request,
  units,
  validate,
  dependency,
} from "../../public/local/ledger.js";
import {
  statements,
  installments,
  checkCredit,
  invoices,
} from "../../public/local/debts.js";
import { profitSummary } from "../../public/local/reports.js";

function state() {
  const body = {
    actor: "Clerk",
    operation: randomUUID(),
    company: "المتجر",
    date: "2026-12-19",
    kind: "sale",
    control: "AR",
    party: "عميل",
    currency: "YRN",
    lines: [
      { code: "SKU", unit: "Nos", qty: "2", rate: "100", account: "Sales" },
    ],
    total: "200",
  };
  return {
    data: {
      currency: "YRN",
      customers: [],
      collections: { due: [] },
      books: {
        accounts: [{ name: "AR", account_currency: "YRN" }],
        recent: [],
        credit_limits: { عميل: "500" },
        party_balances: [
          {
            party: "عميل",
            party_type: "Customer",
            currency: "YER",
            base: "100",
            balance: "80",
          },
        ],
      },
    },
    queue: [{ body }],
  };
}
it("prints the actual returned amount and paid cash change", () => {
  const s = state(),
    q = s.queue[0],
    currency = { YRN: "ريال يمني جديد" };
  q.body.cash = { account: "نقد", shift: "وردية", tendered: "300" };
  const doc = voucher(s, q, currency);
  assert.match(shareText(doc), /نسخة محلية غير معتمدة/);
  assert.match(shareText(doc), /ريال يمني جديد/);
  assert.match(doc.rows.at(-1)[1], /100/);
  const { kind, ...b } = q.body;
  const refund = voucher(
    s,
    {
      body: {
        ...b,
        task: "return",
        trade: kind,
        quantities: ["1"],
        source: b.operation,
        operation: randomUUID(),
      },
      invoice: "CN",
      payment: "REFUND",
    },
    currency
  );
  assert.match(shareText(refund), /REFUND/);
  assert.match(shareText(refund), /مرتجع/);
  assert.doesNotMatch(shareText(refund), /الباقي/);
  assert.match(refund.rows.find((r) => r[0] === "الإجمالي")[1], /100/);
  assert.equal(invoices(s, false).rows.length, 0);
});
it("quotes spreadsheet values and neutralizes formulas", () => {
  const text = csv({ rows: [["=1+1", '"سعر"', "\u200f -cmd"]] });
  assert.ok(text.includes('"\'=1+1"'));
  assert.ok(text.includes('"""سعر"""'));
  assert.ok(text.includes('"\'\u200f -cmd"'));
});
it("uses party balances in each currency and checks limits in base currency", () => {
  const s = state(),
    q = s.queue[0];
  s.queue.push({ ...q, hold: true }, { ...q, included: true });
  const p = statements(s, "Customer").get("عميل");
  assert.equal(p.get("YER").total, units("80"));
  assert.equal(p.get("YRN").total, units("200"));
  checkCredit(s, q.body);
  assert.throws(() => checkCredit(s, { ...q.body, total: "201" }), RangeError);
  checkCredit(s, { ...q.body, total: "201", cash: {} });
});
it("splits at currency precision, retaining month-end dates", () => {
  assert.deepEqual(installments(units("100"), 3, "2028-01-31", 2), [
    { amount: "33.33", date: "2028-01-31" },
    { amount: "33.33", date: "2028-02-29" },
    { amount: "33.34", date: "2028-03-31" },
  ]);
  assert.throws(
    () => installments(units("0.01"), 2, "2028-01-01", 2),
    RangeError
  );
});
it("daily result adds confirmed and provisional income and expense accounts", () => {
  const summary = profitSummary(
    [
      { root: "Expense", account: "Travel", balance: "20" },
      { root: "Income", balance: "-100" },
    ],
    [
      { account: "Travel", debit: "0", credit: "5" },
      { account: "Sales", debit: "0", credit: "40" },
    ],
    new Map([
      ["Sales", { root_type: "Income" }],
      ["Travel", { root_type: "Expense" }],
    ])
  );
  assert.equal(summary.income - summary.expenses, units("125"));
  assert.equal(summary.byAccount.get("Travel"), units("15"));
});
it("opening entries are party journals with an explicit server flag", () => {
  const b = {
    ...state().queue[0].body,
    kind: "journal",
    remark: "أرصدة افتتاحية",
    opening: true,
    lines: [
      {
        account: "AR",
        party_type: "Customer",
        party: "عميل",
        debit: "200",
        credit: "0",
      },
      {
        account: "Equity",
        party_type: "",
        party: "",
        debit: "0",
        credit: "200",
      },
    ],
  };
  validate(b, 2);
  assert.equal(request(b)[1].opening, true);
  b.lines[0].party_type = "";
  b.lines[0].party = "";
  assert.throws(() => validate(b, 2), RangeError);
});
it("keeps supplier and customer statements separate even with the same party code", () => {
  const s = state();
  const sale = s.queue[0].body;
  s.data.books.accounts.push({ name: "AP", account_currency: "YRN" });
  s.queue.push({
    body: { ...sale, operation: randomUUID(), kind: "purchase", control: "AP" },
  });
  assert.equal(
    statements(s, "Supplier").get("عميل").get("YRN").total,
    -units("200")
  );
  assert.equal(
    statements(s, "Customer").get("عميل").get("YRN").total,
    units("200")
  );
});
it("schedules wait for collections against an existing invoice", () => {
  const receipt = {
    body: { operation: randomUUID(), kind: "collection", against: "SI-1" },
  };
  const plan = {
    body: { operation: randomUUID(), task: "schedule", against: "SI-1" },
  };
  assert.equal(dependency(plan, [receipt, plan]), receipt);
  receipt.invoice = "PE-1";
  assert.equal(dependency(plan, [receipt, plan]), undefined);
});
it("prints order and source references without calling either an invoice", () => {
  const s = state(),
    { kind, ...order } = s.queue[0].body;
  const q = {
    body: {
      ...order,
      task: "order",
      trade: kind,
      mode: "salesOrder",
      warehouse: "المخزن",
      source: randomUUID(),
    },
  };
  const output = shareText(voucher(s, q, {}));
  assert.match(output, /أمر بيع/);
  assert.match(output, /المخزن/);
  assert.doesNotMatch(output, /فاتورة/);
});
