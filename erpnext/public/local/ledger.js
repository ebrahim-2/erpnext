import { masterDependency, resolveMasterRefs } from "./masters.js";
// Device journal. Keep decimal strings in storage and integer millionths in memory.
// Never use browser floating point for debit/credit arithmetic.
export const titles = {
	sale: "فاتورة بيع",
	purchase: "فاتورة شراء",
	journal: "قيد يومية",
	collection: "سند قبض",
	payment: "سند دفع",
};
export const routes = {
	sale: "sales-invoice",
	purchase: "purchase-invoice",
	journal: "journal-entry",
	collection: "payment-entry",
	payment: "payment-entry",
};
const scale = 1000000n;
const id = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
function check(ok, reason = "تحقّق من بيانات القيد.") {
	if (!ok) throw new RangeError(reason);
}
export function units(value) {
	const [whole, fraction = ""] = String(value).split(".");
	check(/^-?[0-9]+(?:\.[0-9]{1,6})?$/.test(String(value)), "أدخل مبلغًا صحيحًا دون فواصل الآلاف.");
	return BigInt(whole + fraction.padEnd(6, "0"));
}
// The offline page runs without Desk. Match its Arabic currency isolation in display text only.
export function withCurrency(amount, label) {
	return "\u2067\u200e" + amount + "\u200f\u00a0" + label + "\u2069";
}
export function money(n, precision = 6) {
	const abs = n < 0n ? -n : n;
	const fraction = String(abs % scale)
		.padStart(6, "0")
		.slice(0, precision);
	return (n < 0n ? "-" : "") + String(abs / scale) + (fraction ? "." + fraction : "");
}
export function product(qty, rate, precision) {
	check(/^[0-9]{1,9}(\.\d{1,6})?$/.test(qty) && units(qty) > 0n, "تحقّق من كمية الصنف.");
	const n = units(qty) * positive(rate);
	check(
		n % scale === 0n && validPrecision(n / scale, precision),
		"يتجاوز إجمالي الصنف دقة العملة. راجع الكمية والسعر."
	);
	return n / scale;
}
function validPrecision(amount, p) {
	return Number.isInteger(p) && p >= 0 && p <= 6 && amount % 10n ** BigInt(6 - p) === 0n;
}
function positive(amount) {
	check(
		typeof amount === "string" && /^\d{1,12}(\.\d{1,6})?$/.test(amount) && units(amount) > 0n,
		"أدخل مبلغًا أكبر من صفر."
	);
	return units(amount);
}
function line(account, debit, credit, party_type = "", party = "") {
	return { account, debit, credit, party_type, party };
}
export function entries(body) {
	if (body.task === "return") {
		return entries({ ...body, task: undefined, kind: body.trade }).map((r) => ({
			...r,
			debit: r.credit,
			credit: r.debit,
		}));
	}
	if (body.original) return body.reversing.map((r) => ({ ...r, debit: r.credit, credit: r.debit }));
	if (body.kind === "journal") return body.lines;
	if (body.kind === "collection")
		return [
			line(body.account, body.amount, "0"),
			line(body.control, "0", body.amount, "Customer", body.customer),
		];
	if (body.kind === "payment")
		return [
			line(body.control, body.amount, "0", "Supplier", body.supplier),
			line(body.account, "0", body.amount),
		];
	const sale = body.kind === "sale";
	const rows = body.lines.map((item) => {
		const amount = money(product(item.qty, item.rate, 6));
		return line(item.account, sale ? "0" : amount, sale ? amount : "0");
	});
	rows.unshift(
		line(
			body.control,
			sale ? body.total : "0",
			sale ? "0" : body.total,
			sale ? "Customer" : "Supplier",
			body.party
		)
	);
	return rows;
}
export function validate(body, precision = 6) {
	check(Object.hasOwn(titles, body.kind) && id.test(body.operation) && /^\d{4}-\d\d-\d\d$/.test(body.date));
	const text = (v) => typeof v === "string" && v.trim() && v.length <= 255;
	check([body.actor, body.company, body.currency].every(text));
	if (body.original) check(id.test(body.original) && body.original !== body.operation);
	else if (["collection", "payment"].includes(body.kind)) {
		check(
			text(body.kind === "payment" ? body.supplier : body.customer) &&
				positive(body.outstanding) >= positive(body.amount) &&
				((text(body.against) && body.source === "") || (body.against === "" && id.test(body.source))),
			"راجع الرصيد المتبقي."
		);
	} else if (body.kind === "journal") {
		check(
			typeof body.remark === "string" &&
				body.remark.trim() &&
				body.remark.length <= 500 &&
				!/[<>]/.test(body.remark),
			"أدخل بيان القيد دون وسوم."
		);
		check(body.lines.length <= 100);
	} else {
		check(text(body.party) && positive(body.total) && body.lines.length <= 100);
		for (const r of body.lines)
			check(
				text(r.unit) &&
					text(r.code) &&
					typeof r.qty === "string" &&
					product(r.qty, r.rate, precision) > 0n
			);
	}
	const rows = entries(body);
	check(rows.length >= 2 && rows.length <= 101);
	let debit = 0n,
		credit = 0n;
	const seen = new Set();
	for (const r of rows) {
		check(text(r.account) && typeof r.party_type === "string" && typeof r.party === "string");
		check(r.party_type ? ["Customer", "Supplier"].includes(r.party_type) && text(r.party) : !r.party);
		const d = r.debit === "0" ? 0n : positive(r.debit),
			c = r.credit === "0" ? 0n : positive(r.credit);
		check(
			d > 0n !== c > 0n && validPrecision(d + c, precision),
			"لكل سطر مبلغ واحد فقط وضمن دقة العملة."
		);
		const key = JSON.stringify([r.account, r.party_type, r.party]);
		if (body.kind === "journal") check(!seen.has(key), "اجمع مبالغ الحساب والطرف نفسيهما في سطر واحد.");
		seen.add(key);
		debit += d;
		credit += c;
	}
	check(debit > 0n && debit === credit, "يجب أن يتساوى المدين والدائن.");
	return debit;
}
export function active(q) {
	return Boolean(
		(q.body.kind || q.body.task === "return") && !q.included && !q.review && !q.resolved && !q.blocked
	);
}
// Whitelist the method and arguments even for locally restored requests.
export function request(body) {
	const { actor, company, operation, date, currency, kind, original, lines, control } = body;
	const base = { actor, company, operation, date };
	const trade = kind === "sale" || kind === "purchase";
	const module =
		kind === "payment"
			? "erpnext.accounts.local_payment."
			: trade
			? "erpnext.accounts.local_trade."
			: "erpnext.accounts.local_journal.";
	if (original) {
		const args = { ...base, original };
		if (trade) args.kind = kind;
		return [kind === "collection" ? "reverse_collection" : module + "reverse", args];
	}
	if (trade)
		return [
			module + "post",
			{ ...base, currency, kind, lines, control, party: body.party, total: body.total },
		];
	if (kind === "journal") return [module + "post", { ...base, currency, lines, remark: body.remark }];
	if (kind === "payment") {
		const { account, amount, supplier, against, outstanding, source } = body;
		return [
			module + "post",
			{ ...base, currency, account, amount, supplier, against, outstanding, source, control },
		];
	}
	if (kind === "collection") {
		const { account, amount, customer, against, outstanding, source } = body;
		return [
			"post_collection",
			{ ...base, currency, account, amount, customer, against, outstanding, source, control },
		];
	}
	throw new Error("kind");
}
export function enqueue(state, body, form) {
	const queued = structuredClone(body);
	resolveMasterRefs(state, queued);
	state.queue.push({ body: queued, created: Date.now() });
	if (form) delete state.forms?.[form];
	setDependencies(state.queue);
}

export function dependency(q, queue) {
	const master = masterDependency(q.body, queue);
	if (master) return master;
	if (q.body.task === "inventory") {
		// Preserve ordering only where two operations affect the same bin.
		const { warehouse, target, item } = q.body;
		const affected = new Set([warehouse]);
		if (target) affected.add(target);
		for (const r of queue) {
			if (r.body.operation === q.body.operation) break;
			if (r.invoice || r.resolved || r.body.task !== "inventory" || r.body.item !== item) continue;
			if (affected.has(r.body.warehouse) || affected.has(r.body.target)) return r;
		}
		return null;
	}
	if (q.body.task === "master") return null;
	if (q.body.task === "cash_count")
		return queue.find((r) => !r.invoice && q.body.depends.includes(r.body.operation));
	const ref = q.body.original || q.body.source;
	// Parents already acknowledged on another device may be absent after a restore.
	return ref && queue.find((r) => r.body.operation === ref && !r.invoice);
}
export function setDependencies(queue) {
	for (const q of queue) {
		if (q.invoice || q.resolved) continue;
		const parent = dependency(q, queue);
		q.blocked = Boolean(parent && (parent.review || parent.resolved || parent.blocked));
	}
}
export function updateSnapshot(state, data) {
	const confirmed = new Set(data.confirmed || []);
	for (const q of state.queue)
		if (q.body.kind || q.body.task) q.included = Boolean(q.invoice || confirmed.has(q.body.operation));
	state.data = data;
	state.updated = Date.now();
}
