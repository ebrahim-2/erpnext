import { invoices } from "./debts.js";
import { money, units, withCurrency } from "./ledger.js";

// A settlement values the invoice twice. Today’s approved price determines
// the required cash. The original invoice price clears its carrying value.
const currencies = ["YER", "YRN", "USD", "SAR"];
const text = (v) => typeof v === "string" && v.trim() && v.length <= 255;
const exact = (row, names) =>
	row &&
	typeof row === "object" &&
	!Array.isArray(row) &&
	Object.keys(row).length === names.length &&
	names.every((key) => Object.hasOwn(row, key));
function check(valid, reason = "راجع الفاتورة والمبالغ وأسعار الصرف.") {
	if (!valid) throw new RangeError(reason);
}
function amount(value, precision) {
	check(typeof value === "string" && /^\d{1,12}(\.\d{1,6})?$/.test(value), "أدخل مبلغًا صحيحًا.");
	const n = units(value);
	check(n > 0n && n % 10n ** BigInt(6 - precision) === 0n, "راجع قيمة المبلغ وعدد المنازل العشرية.");
	return n;
}
function value(number, rate, policy) {
	check(typeof rate === "string" && /^\d{1,12}(?:\.\d{1,9})?$/.test(rate));
	const [whole, part = ""] = rate.split(".");
	const quantum = 10n ** BigInt(6 - policy.precision);
	const denominator = quantum * 1000000000n;
	const scaled = number * BigInt(whole + part.padEnd(9, "0"));
	const floor = scaled / denominator;
	const remainder = (scaled % denominator) * 2n;
	const roundUp =
		remainder > denominator || (remainder === denominator && (!policy.round_even || floor % 2n));
	return (roundUp ? floor + 1n : floor) * quantum;
}

export function validateSettlement(b, precision = 6) {
	if (Object.hasOwn(b, "workflow")) {
		check(typeof b.workflow === "string" && /^[0-9a-f]{64}$/.test(b.workflow));
		b = { ...b };
		delete b.workflow;
	}
	const s = b.settlement;
	const sale = b.kind === "collection";
	const party = sale ? "customer" : "supplier";
	check(
		(sale || b.kind === "payment") &&
			exact(b, [
				"kind",
				"actor",
				"operation",
				"company",
				"date",
				"currency",
				party,
				"source",
				"against",
				"control",
				"amount",
				"outstanding",
				"settlement",
			]) &&
			[b.actor, b.company, b[party], b.control].every(text) &&
			currencies.includes(b.currency) &&
			((text(b.against) && b.source === "") ||
				(b.against === "" &&
					/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(b.source)))
	);
	const priceFields = ["currency", "rate", "quote", "value"];
	check(
		exact(s, [
			...priceFields,
			"original_rate",
			"total",
			"center",
			"round_even",
			"precision",
			"gain_account",
			"payments",
		]) &&
			(s.center === "" || text(s.center)) &&
			typeof s.round_even === "boolean" &&
			Number.isInteger(s.precision) &&
			s.precision >= 0 &&
			s.precision <= precision &&
			s.precision <= 6 &&
			Array.isArray(s.payments) &&
			s.payments.length >= 1 &&
			s.payments.length <= 6
	);
	const read = (v) => amount(v, s.precision);
	const validPrice = (r) =>
		currencies.includes(r.currency) &&
		(r.currency === b.currency ? r.quote === "" && r.rate === "1" : text(r.quote));
	const allocation = read(b.amount);
	check(allocation <= read(b.outstanding), "المبلغ أكبر من المتبقي على الفاتورة.");
	check(
		validPrice(s) &&
			(s.currency !== b.currency || s.original_rate === "1") &&
			value(allocation, s.original_rate, s) === read(s.value) &&
			value(allocation, s.rate, s) === read(s.total)
	);
	const accounts = new Set([b.control]);
	let paid = 0n;
	for (const r of s.payments) {
		check(exact(r, [...priceFields, "account", "amount"]) && validPrice(r) && text(r.account));
		check(!accounts.has(r.account), "اختر حسابًا مختلفًا لكل دفعة.");
		accounts.add(r.account);
		check(read(r.value) === value(read(r.amount), r.rate, s));
		paid += read(r.value);
	}
	check(paid === read(s.total), "مجموع الدفعات لا يساوي المبلغ المطلوب بعملة الشركة.");
	const nominal = read(s.value);
	check(
		paid === nominal ? s.gain_account === "" : text(s.gain_account) && !accounts.has(s.gain_account),
		"راجع حساب فروق الصرف في إعدادات الشركة."
	);
	return paid > nominal ? paid : nominal;
}

export function settlementEntries(b) {
	const sale = b.kind === "collection";
	const s = b.settlement;
	function line(account, debit, total, quantity, code, party_type = "", party = "") {
		return {
			account,
			debit: debit ? total : "0",
			credit: debit ? "0" : total,
			party_type,
			party,
			account_amount: quantity,
			account_currency: code,
		};
	}
	const rows = s.payments.map((p) => line(p.account, sale, p.value, p.amount, p.currency));
	rows.push(
		line(
			b.control,
			!sale,
			s.value,
			b.amount,
			s.currency,
			sale ? "Customer" : "Supplier",
			sale ? b.customer : b.supplier
		)
	);
	const gain = difference(b.kind, s);
	if (gain) {
		const delta = money(gain < 0n ? -gain : gain, s.precision);
		rows.push(line(s.gain_account, gain < 0n, delta, delta, b.currency));
	}
	return rows;
}
const difference = (kind, s) => (units(s.total) - units(s.value)) * (kind === "collection" ? 1n : -1n);
function gainAccount(data, kind, s) {
	const gain = difference(kind, s);
	return gain > 0n ? data.settlement.gain : gain < 0n ? data.settlement.loss : "";
}
function rate(data, kind, center, date, code) {
	if (code === data.currency) return { currency: code, rate: "1", quote: "" };
	const r = data.settlement.rates.find(
		(v) =>
			v.currency === code &&
			v.kind === kind &&
			v.center === center &&
			v.date <= date &&
			(!v.expires || date < v.expires)
	);
	check(r, "لا يوجد سعر صرف معتمد لهذه العملة في الفرع والتاريخ المحدّدين.");
	return { currency: code, rate: r.rate, quote: r.quote };
}
function cashAccounts(data) {
	return [...data.books.accounts, ...data.settlement.accounts].filter((a) =>
		["Cash", "Bank"].includes(a.account_type)
	);
}
function eligible(state, pay) {
	const { data, queue } = state;
	const controls = [...data.books.accounts, ...(data.fx?.accounts || [])];
	const excluded = new Set();
	const issued = new Map(queue.filter((q) => q.invoice).map((q) => [q.body.operation, q.invoice]));
	for (const q of queue) {
		if (q.resolved || !(q.review || q.blocked || q.hold)) continue;
		for (const name of [q.body.against, q.body.source, q.body.original]) {
			if (!name) continue;
			excluded.add(name);
			if (issued.has(name)) excluded.add(issued.get(name));
		}
	}
	return invoices(state, pay).rows.filter(
		(r) =>
			(r.source || r.against) &&
			r.original_rate &&
			r.date &&
			!excluded.has(r.source || r.against) &&
			currencies.includes(r.currency) &&
			controls.some(
				(a) =>
					a.name === r.control &&
					a.account_currency === r.currency &&
					a.account_type === (pay ? "Payable" : "Receivable")
			)
	);
}

export function verifySettlement(state, b) {
	const { data } = state;
	const s = b.settlement;
	const pay = b.kind === "payment";
	check(
		data.settlement &&
			s.precision === data.books.precision &&
			s.round_even === data.settlement.round_even &&
			data.currency === b.currency &&
			gainAccount(data, b.kind, s) === s.gain_account,
		"تغيّرت إعدادات التسوية. راجع العملية."
	);
	check(
		eligible(state, pay).some(
			(r) =>
				r.against === b.against &&
				r.source === b.source &&
				r.date <= b.date &&
				r.control === b.control &&
				r.party === (pay ? b.supplier : b.customer) &&
				r.currency === s.currency &&
				r.original_rate === s.original_rate &&
				r.remaining === units(b.outstanding)
		),
		"تغيّر الرصيد أو تاريخ الفاتورة. أعد اختيار الفاتورة."
	);
	const cash = cashAccounts(data);
	for (const p of [s, ...s.payments]) {
		const approved = rate(data, b.kind, s.center, b.date, p.currency);
		check(
			approved.quote === p.quote &&
				approved.rate === p.rate &&
				(p === s || cash.some((a) => a.name === p.account && a.account_currency === p.currency)),
			"تغيّر الحساب أو سعر الصرف. راجع الدفعات."
		);
	}
}

export function settlementForm({ panel, vault, field, button, add, number, date, currency, estimate, pay }) {
	const { data } = vault.state;
	const kind = pay ? "payment" : "collection";
	const options = eligible(vault.state, pay);
	const policy = { precision: data.books.precision, round_even: data.settlement.round_even };
	const fmt = (n, code) => withCurrency(money(n, policy.precision), currency[code] || code);
	const select = field(
		panel,
		"الفاتورة",
		"against",
		options.map((r) => ({
			name: r.source || r.against,
			label: [r.label, r.name, fmt(r.remaining, r.currency)].join(" · "),
		}))
	);
	const centers = [...new Set(data.settlement.rates.filter((r) => r.kind === kind).map((r) => r.center))];
	const choices = (centers.length ? centers : [""]).map((name) => ({
		name: name || "global",
		label: name || "السعر العام",
	}));
	const branch = field(panel, "مصدر سعر الصرف", "center", choices, choices[0].name);
	const allocation = field(panel, "المبلغ المسدّد بعملة حساب الطرف", "allocation");
	const info = add(panel, "small");
	const list = add(panel, "div");
	const cash = cashAccounts(data);
	const rows = [];
	const selected = () => options.find((r) => (r.source || r.against) === select.value);
	const center = () => (branch.value === "global" ? "" : branch.value);
	const current = (code) => rate(data, kind, center(), date.value, code);
	const describe = (r) => (currency[r.currency] || r.currency) + " · سعر الصرف " + r.rate;
	function append() {
		if (rows.length >= 6) return;
		const box = add(list, "fieldset");
		const account = field(
			box,
			"الصندوق أو البنك",
			"account",
			cash.map((a) => ({
				name: a.name,
				label: a.name + " · " + (currency[a.account_currency] || a.account_currency),
			}))
		);
		const input = field(box, pay ? "المبلغ المدفوع" : "المبلغ المقبوض", "amount");
		const hint = add(box, "small");
		const row = { account, input, hint };
		rows.push(row);
		account.onchange = () => {
			input.value = "";
			estimate();
		};
		if (rows.length > 1)
			button(box, "حذف", () => {
				rows.splice(rows.indexOf(row), 1);
				box.remove();
				estimate();
				panel.dispatchEvent(new Event("input", { bubbles: true }));
			});
	}
	append();
	button(panel, "إضافة دفعة", append).dataset.addRow = "1";
	select.onchange = () => {
		const invoice = selected();
		allocation.value = invoice ? money(invoice.remaining, policy.precision) : "";
		for (const r of rows) r.input.value = "";
		estimate();
	};
	branch.onchange = estimate;
	return () => {
		const invoice = selected();
		info.textContent = "";
		for (const row of rows) row.hint.textContent = "";
		check(invoice && branch.value, "اختر الفاتورة ومصدر سعر الصرف.");
		const price = current(invoice.currency);
		const quantity = number(allocation.value);
		const n = amount(quantity, policy.precision);
		const total = value(n, price.rate, policy);
		info.textContent = describe(price) + " · المطلوب " + fmt(total, data.currency);
		const payments = rows.map(({ account, input, hint }) => {
			const chosen = cash.find((a) => a.name === account.value);
			check(chosen, "اختر الصندوق أو البنك.");
			const quote = current(chosen.account_currency);
			hint.textContent = describe(quote);
			const paid = number(input.value);
			const subtotal = value(amount(paid, policy.precision), quote.rate, policy);
			hint.textContent += " · " + fmt(subtotal, data.currency);
			return { ...quote, account: chosen.name, amount: paid, value: money(subtotal, policy.precision) };
		});
		const s = {
			...policy,
			...price,
			center: center(),
			original_rate: invoice.original_rate,
			payments,
			total: money(total, policy.precision),
			value: money(value(n, invoice.original_rate, policy), policy.precision),
		};
		s.gain_account = gainAccount(data, kind, s);
		const paid = payments.reduce((sum, p) => sum + units(p.value), 0n);
		info.textContent += " · الفرق " + fmt(total - paid, data.currency);
		return {
			kind,
			currency: data.currency,
			[pay ? "supplier" : "customer"]: invoice.party,
			control: invoice.control,
			source: invoice.source,
			against: invoice.against,
			outstanding: money(invoice.remaining, policy.precision),
			amount: quantity,
			settlement: s,
		};
	};
}
