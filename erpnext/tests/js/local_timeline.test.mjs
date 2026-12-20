import assert from "node:assert/strict";
import { test } from "node:test";
import {
  activity,
  maturities,
  drawActivity,
} from "../../public/local/timeline.js";

const today = "2026-12-01";
const owner = { actor: "clerk", company: "A", currency: "YER", date: today };
function profile() {
  return {
    data: {
      user: owner.actor,
      company: owner.company,
      currency: owner.currency,
      books: { can_read_ledger: true },
      collections: { due: [] },
      payables: [],
    },
    queue: [],
  };
}

test("the activity report searches linked vouchers, decisions and readable changes by their event date", () => {
  const state = profile();
  state.data.timeline = [
    {
      name: "INV-11",
      doctype: "Sales Invoice",
      at: "2026-12-02 10:22:10",
      status: 1,
      party: "عميل",
      links: [["Payment Entry", "PE-9"]],
      changes: [
        {
          at: "2026-12-01 10:22:00",
          fields: [["workflow_state", "Pending", "Approved"]],
        },
      ],
    },
  ];
  state.data.approvals = {
    items: [
      {
        doctype: "Journal Entry",
        name: "JE-1",
        state: "Pending",
        modified: "2026-12-03 12:10:00",
      },
    ],
  };
  assert.equal(activity(state)[0].state, "بانتظار قرارك");
  assert.equal(activity(state, "", "pe-9")[0].title, "فاتورة بيع · INV-11");
  assert.match(
    activity(state, today, "الموافقة")[0].detail,
    /من قيد المراجعة إلى معتمد/
  );
  state.queue.push({
    body: {
      ...owner,
      task: "approval",
      operation: "local-1",
      name: "JE-1",
      doctype: "Journal Entry",
    },
  });
  const decisions = activity(state, "", "JE-1");
  assert.equal(decisions.length, 1);
  assert.equal(decisions[0].state, "بانتظار المزامنة");
});

test("older profiles are supported and mixed actor or company requests never enter activity", () => {
  const state = profile();
  assert.deepEqual(activity(state), []);
  state.queue.push(
    { body: { ...owner, kind: "sale", operation: "old" }, invoice: "INV-01" },
    {
      body: { ...owner, kind: "collection", operation: "now", source: "old" },
      review: true,
    },
    { body: { ...owner, kind: "sale", operation: "other", actor: "stranger" } },
    { body: { ...owner, kind: "sale", operation: "foreign", company: "B" } }
  );
  const rows = activity(state);
  assert.equal(rows.length, 1);
  assert.match(rows[0].detail, /INV-01/);
  assert.match(rows[0].state, /مراجعة/);
  state.data.books.can_read_ledger = false;
  assert.deepEqual(activity(state), []);
  assert.deepEqual(maturities(state, today).rows, []);
});

test("each due date enters a single period and payables remain separate by currency", () => {
  const state = profile();
  const dates = [-1, 0, 1, 7, 8, 30, 31, 90, 91, null];
  for (const offset of dates) {
    const due =
      offset === null
        ? null
        : new Date(Date.parse(today) + offset * 86400000)
            .toISOString()
            .slice(0, 10);
    state.data.collections.due.push({
      customer: "Client",
      name: "INV-" + offset,
      currency: "YER",
      outstanding_amount: "1",
      due_date: due,
    });
  }
  state.data.payables.push({
    name: "P-1",
    supplier: "Shop",
    currency: "YRN",
    outstanding_amount: "10.25",
    due_date: today,
  });
  const { rows } = maturities(state, today);
  assert.deepEqual(
    rows.filter((r) => r.code === "YER").map((r) => r.incoming / 1000000n),
    [1n, 1n, 2n, 2n, 2n, 1n, 1n]
  );
  assert.deepEqual(maturities(state, today, "shop").rows, [
    { index: 1, code: "YRN", outgoing: 10250000n, incoming: 0n },
  ]);
});

test("pending collection affects the forecast once, and confirmed, reviewed and held amounts stay out", () => {
  const state = profile();
  const invoice = {
    customer: "Client",
    name: "INV-1",
    currency: "YER",
    outstanding_amount: "150.75",
    due_date: today,
  };
  state.data.collections.due.push(invoice);
  const receipt = {
    body: {
      ...owner,
      kind: "collection",
      operation: "local",
      against: "INV-1",
      customer: "Client",
      amount: "25.50",
      outstanding: "150.75",
    },
  };
  state.queue.push(receipt);
  const expected = () => maturities(state, today).rows[0].incoming;
  assert.equal(expected(), 125250000n);
  receipt.hold = true;
  assert.equal(expected(), 150750000n);
  receipt.hold = false;
  receipt.review = true;
  assert.equal(expected(), 150750000n);
  receipt.review = false;
  receipt.included = true;
  invoice.outstanding_amount = "125.25";
  assert.equal(expected(), 125250000n);
  let rendered;
  drawActivity({
    state,
    date: today,
    forecast: true,
    currency: { YER: "ريال يمني قديم" },
    row: (_, ...r) => {
      rendered = r;
    },
    add: () => {},
  });
  assert.match(rendered[1], /125.25/);
  assert.match(rendered[1], /ريال يمني قديم/);
});

test("a completed decision reflects the actor's action without disclosing a restricted voucher number", () => {
  const state = profile();
  state.queue.push({
    invoice: "PRIVATE-12",
    body: {
      ...owner,
      task: "approval",
      doctype: "Journal Entry",
      name: "PRIVATE-12",
      operation: "local",
      state: "Pending",
      target: "Approved",
    },
  });
  const events = activity(state);
  assert.equal(events.length, 1);
  assert.match(events[0].detail, /معتمد/);
  assert.doesNotMatch(JSON.stringify(events), /PRIVATE/);
  state.data.timeline = [
    {
      doctype: "Journal Entry",
      name: "PRIVATE-12",
      at: today,
      status: 1,
      links: [],
      changes: [],
    },
  ];
  assert.equal(activity(state, "", "private-12").length, 2);
});

test("a mixed-profile payment cannot change the selected company's forecast", () => {
  const state = profile();
  state.data.collections.due.push({
    customer: "Client",
    name: "S-1",
    due_date: today,
    currency: "YER",
    outstanding_amount: "8.5",
  });
  for (const override of [{ actor: "other" }, { company: "B" }]) {
    state.queue.push({
      body: {
        ...owner,
        ...override,
        kind: "collection",
        operation: "local",
        against: "S-1",
        customer: "Client",
        amount: "1",
        outstanding: "8.5",
      },
    });
  }
  const result = maturities(state, today);
  assert.equal(result.rows[0].incoming, 8500000n);
  assert.deepEqual(result.warnings, []);
});
