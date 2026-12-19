import { enqueue, withCurrency } from "./ledger.js";
const types = {
	"Sales Invoice": "sale",
	"Purchase Invoice": "purchase",
	"Payment Entry": "payment",
	"Journal Entry": "journal",
	"Stock Entry": "inventory",
	"Stock Reconciliation": "count",
};
export function ruleFor(body, data) {
	if (body.original || body.task === "order") return;
	const kind = body.settlement
		? "journal"
		: body.kind === "collection"
		? "payment"
		: body.task === "inventory"
		? body.action === "count"
			? "count"
			: "inventory"
		: body.kind || body.trade;
	return data.approvals?.rules?.[kind];
}
export function validateDecision(b) {
	const fields = [
		"actor",
		"company",
		"operation",
		"task",
		"date",
		"currency",
		"doctype",
		"name",
		"action",
		"state",
		"target",
		"modified",
		"policy",
	];
	if (
		!Object.hasOwn(types, b.doctype) ||
		fields.length !== Object.keys(b).length ||
		!fields.every((k) => typeof b[k] === "string" && b[k] && b[k].length <= 255) ||
		!/^[0-9a-f]{64}$/.test(b.policy) ||
		!/^\d{4}-\d\d-\d\d$/.test(b.date)
	)
		throw new RangeError("راجع قرار الموافقة.");
}
export function decisionLabel(b) {
	const labels = { Approve: "موافقة", Reject: "رفض", Submit: "اعتماد", Review: "مراجعة" };
	return (labels[b.action] || b.action) + " · " + b.name;
}
function pending(state, doc) {
	return state.queue.some(
		(q) =>
			(!q.invoice || q.body.modified === doc.modified) &&
			!q.resolved &&
			q.body.task === "approval" &&
			q.body.doctype === doc.doctype &&
			q.body.name === doc.name
	);
}
export function approvals(out, { vault, row, notice, sync, render, expired, currency, today }) {
	const { data } = vault.state;
	const list = data.approvals;
	for (const item of list?.items || []) {
		if (pending(vault.state, item)) continue;
		const code = item.currency || data.currency;
		const line = row(
			out,
			item.title + " · " + item.name,
			[item.date, item.party, withCurrency(item.amount, currency[code] || code)]
				.filter(Boolean)
				.join(" · "),
			"بانتظار قرارك",
			"pending"
		);
		const details = document.createElement("details");
		line.append(details);
		const summary = document.createElement("summary");
		summary.textContent = "مراجعة المستند";
		details.append(summary);
		for (const values of item.lines) {
			const entry = document.createElement("small");
			entry.textContent = values
				.filter(Boolean)
				.map((v) => currency[v] || v)
				.join(" · ");
			details.append(entry);
		}
		for (const choice of item.actions) {
			const button = document.createElement("button");
			button.type = "button";
			button.textContent = choice.label + " · " + choice.target_label;
			details.append(button);
			button.onclick = async () => {
				if (
					expired() ||
					!window.confirm(
						item.name + " · " + button.textContent + "؟ سيُراجع النظام القرار عند المزامنة."
					)
				)
					return;
				try {
					const rule = types[item.doctype];
					const body = {
						actor: data.user,
						company: data.company,
						operation: crypto.randomUUID(),
						task: "approval",
						date: today(),
						currency: data.currency,
						doctype: item.doctype,
						name: item.name,
						modified: item.modified,
						state: item.state,
						action: choice.action,
						target: choice.target,
						policy: list.rules[rule],
					};
					validateDecision(body);
					await vault.commit((s) => {
						const fresh = s.data.approvals;
						if (
							pending(s, item) ||
							fresh?.rules[rule] !== body.policy ||
							!fresh.items.some(
								(d) =>
									d.name === body.name &&
									d.doctype === body.doctype &&
									d.modified === body.modified &&
									d.state === body.state &&
									d.actions.some(
										(a) => a.action === body.action && a.target === body.target
									)
							)
						)
							throw new RangeError("تغيّر المستند. راجع آخر نسخة قبل اتخاذ القرار.");
						enqueue(s, body);
					}, true);
					render();
					sync();
				} catch (e) {
					notice(e instanceof RangeError ? e.message : "تعذّر حفظ القرار على الجهاز.");
				}
			};
		}
	}
}
