import { validateExchange } from "./operations.js";
import { beginCash, validateCash } from "./pos.js";
import { ruleFor } from "./approval.js";
import { divided, taxAmounts, taxTotal } from "./taxes.js";
import { settlementEntries, validateSettlement } from "./settlement.js";
import { batchDependency, resolveBatchRefs } from "./tracking.js";
import { validateTracking } from "./tracking.js";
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
// Keep the complete source invoice for server matching. Only selected quantities
// affect the journal, stock and outstanding balances of a credit/debit note.
export function tradeLines(body) {
	if (!Object.hasOwn(body, "quantities")) return body.lines;
	check(
		body.task === "return" &&
			Array.isArray(body.quantities) &&
			body.quantities.length === body.lines.length
	);
	const selected = body.lines
		.map((line, index) => {
			const qty = body.quantities[index];
			check(
				typeof qty === "string" &&
					/^\d{1,9}(?:\.\d{1,6})?$/.test(qty) &&
					units(qty) <= units(line.qty),
				"راجع الكمية المراد إرجاعها."
			);
			return { ...line, qty };
		})
		.filter((l) => units(l.qty) > 0n);
	check(selected.length, "أدخل الكمية المراد إرجاعها لصنف واحد على الأقل.");
	return selected;
}
export function tradeAmount(body, precision = 6) {
	return taxTotal(tradeLines(body), body.adjustment, precision);
}
export function converted(n, fx, precision = 6) {
	if (!fx) return n;
	check(
		typeof fx.rate === "string" && /^\d{1,9}(?:\.\d{1,9})?$/.test(fx.rate),
		"أدخل سعر صرف صحيحًا حتى ٩ منازل عشرية."
	);
	const [whole, part = ""] = fx.rate.split(".");
	const rate = BigInt(whole + part.padEnd(9, "0"));
	check(rate > 0n, "أدخل سعر صرف أكبر من صفر.");
	const scaled = n * rate,
		result = scaled / 1000000000n;
	check(
		scaled % 1000000000n === 0n && validPrecision(result, precision),
		"يتجاوز المبلغ بعد التحويل دقة العملة. راجع الكمية وسعر الصرف."
	);
	return result;
}
export function controlAmount(body) {
	const amount = tradeAmount(body);
	return body.fx?.account_currency === body.currency ? amount : converted(amount, body.fx);
}
export function accountDelta(body, line) {
	if ((body.settlement || body.exchange) && line.account_amount)
		return (units(line.debit) > 0n ? 1n : -1n) * units(line.account_amount);
	if (body.fx && line.account === body.control)
		return (units(line.debit) > 0n ? 1n : -1n) * controlAmount(body);
	return units(line.debit) - units(line.credit);
}
export function entries(body, precision = 6) {
	if (body.settlement) return settlementEntries(body);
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
	const sale = (body.kind || body.trade) === "sale";
	const total = money(converted(tradeAmount(body), body.fx));
	const lines = tradeLines(body);
	const { net, taxes } = taxAmounts(lines, body.adjustment);
	const variances = [];
	const rows = lines.map((item, i) => {
		const amount = money(converted(net[i], body.fx));
		// A perpetual purchase updating stock debits the warehouse asset directly.
		const account = (!sale && body.stock?.account) || item.account;
		const rate = body.stock?.standard_rates?.[item.code];
		if (!sale && body.stock?.account && rate) {
			const standard = product(item.qty, rate, 6);
			const delta = units(amount) - standard;
			if (delta) {
				const variance = body.stock.variance_accounts?.[item.code];
				if (body.fx) divided(standard, body.fx, precision);
				check(variance, "راجع حساب فرق سعر الشراء وعملة الفاتورة.");
				variances.push(
					line(variance, delta > 0n ? money(delta) : "0", delta < 0n ? money(-delta) : "0")
				);
			}
			return line(account, money(standard), "0");
		}
		return line(account, sale ? "0" : amount, sale ? amount : "0");
	});
	rows.push(...variances);
	for (const tax of taxes) {
		const amount = money(converted(tax.amount, body.fx));
		if (tax.amount) rows.push(line(tax.account, sale ? "0" : amount, sale ? amount : "0"));
	}
	rows.unshift(
		line(body.control, sale ? total : "0", sale ? "0" : total, sale ? "Customer" : "Supplier", body.party)
	);
	if (body.cash)
		rows.push(
			line(body.cash.account, total, "0"),
			line(body.control, "0", total, "Customer", body.party)
		);
	return body.task === "return" ? rows.map((r) => ({ ...r, debit: r.credit, credit: r.debit })) : rows;
}

// Revalidate stored quantities independently of today's catalog. A restored
// invoice must carry exactly one original balance per line, in the base unit.
export function invoiceMovements(body) {
	const { stock } = body,
		kind = body.kind || body.trade,
		lines = tradeLines(body);
	const incoming = (kind === "purchase") !== (body.task === "return");
	const tracked = stock && Object.hasOwn(stock, "tracking");
	if (tracked)
		check(
			stock.tracking &&
				typeof stock.tracking === "object" &&
				!Array.isArray(stock.tracking) &&
				Object.keys(stock.tracking).length > 0 &&
				Object.keys(stock.tracking).every((code) => lines.some((l) => l.code === code))
		);
	const text = (v) => typeof v === "string" && v.trim() && v.length <= 255;
	const asset = stock && Object.hasOwn(stock, "account");
	const standard = stock && Object.hasOwn(stock, "standard_rates");
	const variance = stock && Object.hasOwn(stock, "variance_accounts");
	const validMap = (map, validate) =>
		map &&
		typeof map === "object" &&
		!Array.isArray(map) &&
		Object.keys(map).length > 0 &&
		Object.entries(map).every(
			([code, value]) => lines.some((l) => l.code === code) && validate(code, value)
		);
	if (standard) check(validMap(stock.standard_rates, (_, value) => positive(value) > 0n));
	if (variance)
		check(
			standard &&
				validMap(
					stock.variance_accounts,
					(code, value) => Object.hasOwn(stock.standard_rates, code) && text(value)
				)
		);
	check(
		["sale", "purchase"].includes(kind) &&
			!body.original &&
			(!body.task || body.task === "return" || body.task === "order") &&
			text(stock?.warehouse) &&
			Object.keys(stock).length ===
				(asset ? 3 : 2) + Number(tracked) + Number(standard) + Number(variance) &&
			(!asset || (kind === "purchase" && text(stock.account))) &&
			stock.before &&
			typeof stock.before === "object" &&
			!Array.isArray(stock.before) &&
			Array.isArray(lines) &&
			lines.length > 0 &&
			lines.length <= 100 &&
			Object.keys(stock.before).length === lines.length,
		"راجع المستودع وأرصدة أصناف الفاتورة."
	);
	const seen = new Set();
	return lines.map(({ code, qty }) => {
		check(text(code) && !seen.has(code), "أدخل كل صنف مرة واحدة في الفاتورة.");
		seen.add(code);
		const balance = stock.before[code];
		check(
			Object.hasOwn(stock.before, code) &&
				typeof balance === "string" &&
				/^\d{1,12}(?:\.\d{1,6})?$/.test(balance),
			"راجع رصيد الصنف في المستودع."
		);
		check(
			typeof qty === "string" && /^\d{1,9}(?:\.\d{1,6})?$/.test(qty) && units(qty) > 0n,
			"تحقّق من كمية الصنف."
		);
		const before = units(balance);
		if (tracked && Object.hasOwn(stock.tracking, code))
			validateTracking(stock.tracking[code], units(qty));
		const after = before + (incoming ? units(qty) : -units(qty));
		check(after >= 0n, "الكمية أكبر من رصيد الصنف في المستودع.");
		check(after < 10n ** 12n * scale, "الرصيد بعد الحركة كبير جدًا.");
		return { item: code, warehouse: stock.warehouse, before, after };
	});
}

export function validate(body, precision = 6) {
	check(Object.hasOwn(titles, body.kind) && id.test(body.operation) && /^\d{4}-\d\d-\d\d$/.test(body.date));
	const text = (v) => typeof v === "string" && v.trim() && v.length <= 255;
	check([body.actor, body.company, body.currency].every(text));
	if (Object.hasOwn(body, "opening"))
		check(
			body.opening === true &&
				body.kind === "journal" &&
				!body.settlement &&
				body.lines.some((r) => r.party_type)
		);
	if (Object.hasOwn(body, "cash")) validateCash(body, precision);
	if (body.exchange) validateExchange(body, precision);
	if (body.settlement) return validateSettlement(body, precision);
	if (Object.hasOwn(body, "fx")) {
		const fx = body.fx;
		check(
			fx &&
				["sale", "purchase"].includes(body.kind) &&
				Object.keys(fx).length === 4 &&
				/^[A-Z]{3}$/.test(fx.base_currency) &&
				fx.base_currency !== body.currency &&
				["YER", "YRN", "USD", "SAR"].includes(body.currency) &&
				[body.currency, fx.base_currency].includes(fx.account_currency) &&
				positive(fx.base_total) === converted(positive(body.total), fx, precision),
			"راجع الإجمالي وسعر الصرف وعملة الحساب."
		);
	}
	if (body.fx && body.original) {
		const source = { ...body, original: undefined };
		validate(source, precision);
		check(JSON.stringify(entries(source)) === JSON.stringify(body.reversing));
	}
	if (Object.hasOwn(body, "stock")) invoiceMovements(body);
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
		check(
			taxTotal(body.lines, body.adjustment, precision, true) === units(body.total),
			"راجع إجمالي الفاتورة."
		);
		tradeAmount(body, precision);
		for (const r of body.lines) {
			if (Object.hasOwn(r, "pack_unit") || Object.hasOwn(r, "pack_factor"))
				check(
					text(r.pack_unit) && r.pack_unit !== r.unit && positive(r.pack_factor),
					"راجع وحدة العبوة ومعامل التحويل."
				);
			check(
				text(r.unit) &&
					text(r.code) &&
					text(r.account) &&
					typeof r.qty === "string" &&
					converted(product(r.qty, r.rate, precision), body.fx, precision) > 0n
			);
		}
	}
	const rows = entries(body, precision);
	check(
		rows.length >= 2 &&
			rows.length <=
				101 +
					(body.cash ? 2 : 0) +
					Object.keys(body.stock?.variance_accounts || {}).length +
					(body.adjustment?.rows?.length || 0)
	);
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
	return body.cash ? debit / 2n : debit;
}
export function active(q) {
	return Boolean(
		(q.body.kind || q.body.task === "return") &&
			!q.hold &&
			!q.included &&
			!q.review &&
			!q.resolved &&
			!q.blocked
	);
}
// Whitelist the method and arguments even for locally restored requests.
export function request(body) {
	if (body.exchange) return ["erpnext.accounts.local_operations.record", { payload: body }];
	if (body.settlement) return ["erpnext.accounts.local_settlement.post", { payload: body }];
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
			{
				...base,
				currency,
				kind,
				lines,
				control,
				party: body.party,
				total: body.total,
				...(body.cash ? { cash: body.cash } : {}),
				...(body.fx ? { fx: body.fx } : {}),
				...(body.adjustment ? { adjustment: body.adjustment } : {}),
				...(body.stock ? { stock: body.stock } : {}),
			},
		];
	if (kind === "journal")
		return [
			module + "post",
			{ ...base, currency, lines, remark: body.remark, ...(body.opening ? { opening: true } : {}) },
		];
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
export function enqueue(state, body, form, reviewedRule = ruleFor(body, state.data) ?? null) {
	const queued = structuredClone(body);
	resolveMasterRefs(state, queued);
	resolveBatchRefs(state, queued);
	const rule = ruleFor(queued, state.data);
	check((rule ?? null) === reviewedRule, "تغيّر مسار الموافقة. راجع العملية قبل تأكيدها.");
	if (rule) queued.workflow = rule;
	if (body.cash) beginCash(state, body);
	state.queue.push({ body: queued, created: Date.now(), ...(rule ? { hold: true } : {}) });
	if (form) delete state.forms?.[form];
	setDependencies(state.queue);
}

// Chain adjustments that rely on the same invoice balance even if they
// affect different stock bins, including a payment after a partial credit.
function dependenciesFor(body, queue) {
	const keys = bins(body);
	if (
		body.task === "schedule" ||
		body.task === "return" ||
		body.kind === "payment" ||
		body.kind === "collection"
	) {
		const origin =
			body.source ||
			(body.against &&
				queue.find(
					(q) =>
						q.invoice === body.against &&
						q.body.kind === (body.kind === "payment" || body.payable ? "purchase" : "sale")
				)?.body.operation);
		if (origin) keys.push("invoice:" + origin);
		else if (body.against)
			keys.push(
				JSON.stringify([
					"against",
					body.task === "schedule" ? (body.payable ? "payment" : "collection") : body.kind,
					body.against,
				])
			);
	}
	return keys;
}
function bins(body) {
	// Reservations depend on earlier receipts and constrain later issues, without changing on-hand stock.
	if (body.task === "order" && body.reserve)
		return body.lines.map((r) => JSON.stringify([r.code, body.warehouse]));
	if (body.stock) return tradeLines(body).map((r) => JSON.stringify([r.code, body.stock.warehouse]));
	if (body.task !== "inventory") return [];
	const keys = [JSON.stringify([body.item, body.warehouse])];
	if (body.target) keys.push(JSON.stringify([body.item, body.target]));
	return keys;
}
const needsReview = (q) => q && (q.hold || q.review || q.resolved || q.blocked);

// Both kinds of stock voucher change the same bins. Only serialize overlapping
// movements. A failed prerequisite takes precedence over an unrelated pending one.
export function dependency(q, queue, priorBins) {
	const master = masterDependency(q.body, queue) || batchDependency(q.body, queue);
	const affected = dependenciesFor(q.body, queue);
	const ref = q.body.original || q.body.source;
	const source = ref && queue.find((r) => r.body.operation === ref && (!r.invoice || r.hold));
	if (affected.length) {
		const prior = priorBins || new Map();
		if (!priorBins) {
			for (const r of queue) {
				if (r.body.operation === q.body.operation) break;
				if ((!r.invoice || r.hold) && !r.resolved)
					for (const key of dependenciesFor(r.body, queue)) prior.set(key, r);
			}
		}
		const parents = [source, ...affected.map((key) => prior.get(key))];
		if (priorBins) for (const key of affected) prior.set(key, q);
		return parents.find(needsReview) || master || parents.find(Boolean);
	}
	if (master) return master;
	if (q.body.task === "master") return null;
	if (q.body.task === "cash_count")
		return queue.find((r) => !r.invoice && q.body.depends.includes(r.body.operation));
	// Parents already acknowledged on another device may be absent after a restore.
	return source;
}
export function setDependencies(queue) {
	const priorBins = new Map();
	for (const q of queue) {
		if ((q.invoice && !q.hold) || q.resolved) continue;
		q.blocked = Boolean(needsReview(dependency(q, queue, priorBins)));
	}
}
export function updateSnapshot(state, data) {
	const confirmed = new Set(data.confirmed || []);
	for (const q of state.queue) {
		if (q.body.kind || q.body.task) q.included = Boolean(q.invoice || confirmed.has(q.body.operation));
		if (q.hold && q.invoice) {
			const status = data.approvals?.statuses[q.body.operation];
			if (status === 1 || status === 2) q.hold = false;
			if (status === 2 || status === "closed") {
				q.hold = false;
				q.resolved = true;
				q.closed = true;
			}
		}
	}
	setDependencies(state.queue);
	state.data = data;
	state.updated = Date.now();
}
