import assert from "node:assert/strict";
import { test } from "node:test";
import {
  projectedCosts,
  estimatedMovement,
} from "../../public/local/valuation.js";
import {
  enqueue,
  active,
  updateSnapshot,
  units,
} from "../../public/local/ledger.js";
import { ruleFor } from "../../public/local/approval.js";

function state(method = "FIFO") {
  return {
    data: {
      books: {
        can_read_ledger: true,
        precision: 2,
        currency: "YER",
        perpetual: true,
        warehouse_accounts: { A: "Asset", B: "Branch" },
        defaults: { expense: "COGS", adjustment: "Adjustment" },
      },
      inventory: {
        items: [{ name: "Paper", valuation_method: method }],
        balances: [
          {
            item: "Paper",
            warehouse: "A",
            qty: "4",
            value: "60",
            ...(method === "Moving Average"
              ? {}
              : {
                  layers: [
                    ["2", "10"],
                    ["2", "20"],
                  ],
                }),
          },
        ],
      },
    },
    queue: [],
  };
}
function sale(operation = "sale", before = "4", qty = "1") {
  return {
    kind: "sale",
    operation,
    lines: [{ code: "Paper", rate: "35", qty }],
    stock: { warehouse: "A", before: { Paper: before } },
  };
}
function checkCosts(result, key, account, debit, credit = "0") {
  const rows = result.get(key);
  assert.ok(rows);
  assert.equal(
    rows.reduce((amount, r) => amount + units(r.debit) - units(r.credit), 0n),
    0n
  );
  const row = rows.find((r) => r.account === account);
  assert.equal(units(row.debit), units(debit));
  assert.equal(units(row.credit), units(credit));
}

test("partial issues consume the appropriate layers; confirmed snapshots replace estimates", () => {
  for (const [method, first, rest] of [
    ["FIFO", "10", "50"],
    ["LIFO", "20", "40"],
    ["Moving Average", "15", "45"],
  ]) {
    const s = state(method);
    enqueue(s, sale());
    enqueue(s, sale("rest", "3", "3"));
    const costs = projectedCosts(s);
    checkCosts(costs, "sale", "COGS", first);
    checkCosts(costs, "rest", "Asset", "0", rest);
    assert.equal(s.data.inventory.balances[0].qty, "4");
    updateSnapshot(s, { ...s.data, confirmed: ["sale", "rest"] });
    assert.equal(projectedCosts(s).size, 0);
  }
});
test("a transfer carries the issue value into the target warehouse before a count", () => {
  const s = state();
  const move = {
    task: "inventory",
    operation: "move",
    action: "transfer",
    item: "Paper",
    warehouse: "A",
    before: "4",
    target: "B",
    target_before: "0",
    qty: "2",
    factor: "1",
  };
  enqueue(s, move);
  enqueue(s, {
    task: "inventory",
    operation: "count",
    action: "count",
    item: "Paper",
    warehouse: "B",
    before: "2",
    qty: "1",
    factor: "1",
  });
  const costs = projectedCosts(s);
  checkCosts(costs, "move", "Branch", "20");
  checkCosts(costs, "count", "Adjustment", "10");
});
test("partial sales returns reuse the cost of the source sale, including after sync", () => {
  const s = state();
  enqueue(s, sale("source", "4", "3"));
  const note = {
    ...sale("note", "1", "3"),
    task: "return",
    source: "source",
    trade: "sale",
    quantities: ["1"],
  };
  delete note.kind;
  enqueue(s, note);
  checkCosts(projectedCosts(s), "note", "Asset", "13.33");
  s.queue[0].included = true;
  s.queue[0].invoice = "S1";
  s.data.inventory.balances = [
    { item: "Paper", warehouse: "A", qty: "1", value: "20" },
  ];
  s.data.inventory.sale_costs = { S1: { Paper: { qty: "3", value: "40" } } };
  checkCosts(projectedCosts(s), "note", "Asset", "13.33");
});
test("missing cost data is not treated as a zero cost or a one-sided posting", () => {
  const s = state();
  delete s.data.inventory.balances[0].value;
  assert.match(estimatedMovement(s, sale(), {}), /لا تتوفر/);
  enqueue(s, sale());
  assert.equal(projectedCosts(s).size, 0);
  const hidden = state();
  delete hidden.data.books.defaults.expense;
  enqueue(hidden, sale());
  assert.equal(projectedCosts(hidden).size, 0);
});
test("workflow requests affect neither stock nor ledger until confirmed; rejection closes a request", () => {
  const s = state();
  s.data.approvals = {
    rules: { sale: "s", journal: "j", payment: "p", count: "c" },
  };
  assert.equal(ruleFor({ kind: "payment", settlement: {} }, s.data), "j");
  assert.equal(ruleFor({ kind: "collection" }, s.data), "p");
  assert.equal(ruleFor({ task: "inventory", action: "count" }, s.data), "c");
  enqueue(s, sale());
  assert.equal(s.queue[0].body.workflow, "s");
  assert.equal(active(s.queue[0]), false);
  assert.equal(projectedCosts(s).size, 0);
  const q = s.queue[0];
  q.invoice = "S1";
  enqueue(s, {
    task: "inventory",
    operation: "count",
    action: "count",
    item: "Paper",
    warehouse: "A",
    before: "4",
    qty: "1",
    factor: "1",
  });
  assert.ok(s.queue[1].blocked);
  updateSnapshot(s, { ...s.data, approvals: { statuses: { sale: "closed" } } });
  assert.ok(q.resolved && q.closed && !q.hold);
  assert.equal(s.queue[1].blocked, false);
});

test("a workflow changed between preview and confirmation cannot silently post", () => {
  const s = state();
  s.data.approvals = { rules: { sale: "new" } };
  assert.throws(() => enqueue(s, sale(), null, "old"), /مسار الموافقة/);
  assert.throws(() => enqueue(s, sale(), null, null), /مسار الموافقة/);
  assert.equal(s.queue.length, 0);
});
