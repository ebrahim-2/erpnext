import { drawActivity } from "./timeline.js";
import { outputActions } from "./printing.js";
import { accountDelta, active, entries, money, titles, tradeAmount, units, withCurrency } from "./ledger.js";

import { projectedCosts } from "./valuation.js";
import { masterName } from "./masters.js";

const accountsOf = (data) => [
	...(data.books?.accounts || []),
	...(data.fx?.accounts || []),
	...(data.settlement?.accounts || []),
];

const vouchers = {
	"Sales Invoice": "فاتورة بيع",
	"Purchase Invoice": "فاتورة شراء",
	"Journal Entry": "قيد يومية",
	"Payment Entry": "سند قبض أو دفع",
	"Stock Entry": "حركة مخزون",
	"Stock Reconciliation": "جرد وتسوية",
	"Delivery Note": "إذن تسليم",
	"Purchase Receipt": "استلام مشتريات",
	"POS Invoice": "فاتورة نقطة بيع",
};

export function setupReports({ vault, currency, row, el, today }) {
	const root = el("ledger");
	root.replaceChildren();
	function add(parent, tag, text = "") {
		const node = document.createElement(tag);
		node.textContent = text;
		parent.append(node);
		return node;
	}
	function field(label, type) {
		const control = add(add(root, "label", label), type === "select" ? "select" : "input");
		if (type !== "select") control.type = type;
		control.addEventListener(type === "search" ? "input" : "change", draw);
		return control;
	}

	add(root, "h2", "دفتر الأستاذ");
	const note = add(root, "p");
	const view = field("التقرير", "select");
	view.add(new Option("حركة الحسابات", "activity"));
	view.add(new Option("ملخص اليوم", "day"));
	view.add(new Option("أرصدة الحسابات", "balances"));
	view.add(new Option("الصناديق والبنوك", "cash"));
	view.add(new Option("سجل النشاط المالي", "timeline"));
	view.add(new Option("توقعات التحصيل والسداد", "forecast"));
	const account = field("الحساب", "select");
	const date = field("التاريخ", "date");
	const party = field("العميل أو المورّد", "search");
	party.placeholder = "ابحث باسم الطرف أو رقمه";
	const clear = add(root, "button", "مسح الفلاتر");
	clear.type = "button";
	clear.onclick = () => {
		account.value = party.value = date.value = "";
		draw();
	};
	const output = add(root, "div");
	const exportPanel = outputActions(
		root,
		() => ({
			title: view.selectedOptions[0].text,
			company: vault.state.data.company,
			date: vault.state.data.books.as_of,
			reference: [
				!account.parentElement.hidden && account.value,
				!date.parentElement.hidden && date.value,
				!party.parentElement.hidden && party.value,
			]
				.filter(Boolean)
				.join(" · "),
			status: [
				note.textContent,
				...Array.from(output.querySelectorAll(":scope > small,:scope > p"), (e) => e.textContent),
			].join(" · "),
			rows: Array.from(output.querySelectorAll(".entry"), (item) =>
				Array.from(item.querySelectorAll("strong,small"), (e) => e.textContent)
			),
		}),
		"طباعة التقرير وتصديره"
	);

	function draw() {
		const { data, queue } = vault.state;
		const books = data.books;
		output.replaceChildren();
		exportPanel.hidden = !books?.can_read_ledger;
		if (!books?.can_read_ledger) {
			note.textContent = "لا تتوفر نسخة من دفتر الأستاذ. تحقّق من صلاحياتك ثم زامن البيانات.";
			for (const control of [view, account, date, party]) control.parentElement.hidden = true;
			clear.hidden = true;
			return;
		}
		const movements = view.value === "activity";
		const cash = view.value === "cash";
		view.parentElement.hidden = clear.hidden = false;
		const timeline = view.value === "timeline";
		const forecast = view.value === "forecast";
		date.parentElement.hidden = !(movements || timeline);
		party.parentElement.hidden = !(movements || timeline || forecast);
		party.parentElement.firstChild.textContent = timeline ? "بحث في النشاط" : "العميل أو المورّد";
		party.placeholder = timeline ? "الطرف أو المستند أو الحالة" : "ابحث باسم الطرف أو رقمه";
		account.parentElement.hidden = cash || view.value === "day" || timeline || forecast;
		if (timeline || forecast) {
			const day = forecast ? today() : date.value;
			note.textContent = forecast
				? "مواعيد استحقاق الفواتير المتاحة في " +
				  day +
				  " بعد الحركات المحلية. لا تعني تحصيلًا أو سدادًا فعليًا."
				: "آخر ١٥ مستندًا لك من كل نوع عند المزامنة، مع التغييرات المتاحة وطلبات الموافقة والعمل المحلي.";
			drawActivity({
				state: vault.state,
				output,
				row,
				add,
				date: day,
				query: party.value,
				currency,
				forecast,
			});
			return;
		}
		const fmt = (value) => money(value, books.precision);
		const accounts = new Map(accountsOf(data).map((a) => [a.name, a]));
		const costs = projectedCosts(vault.state);
		const eligible = queue.filter(
			(q) =>
				active(q) ||
				((q.body.task === "inventory" || (q.body.task === "order" && q.body.stock)) &&
					!q.included &&
					!q.review &&
					!q.resolved &&
					!q.blocked &&
					!q.hold &&
					costs.has(q.body.operation))
		);
		const linesFor = (body) => [
			...(["order", "inventory"].includes(body.task) ? [] : entries(body)),
			...(costs.get(body.operation) || []),
		];
		const local = eligible.filter(
			({ body }) =>
				(body.fx?.base_currency || body.currency) === books.currency &&
				linesFor(body).every((r) => {
					const accountCurrency =
						r.account_currency ||
						(r.account === body.control && body.fx ? body.fx.account_currency : books.currency);
					return accounts.get(r.account)?.account_currency === accountCurrency;
				})
		);
		const display = (amount, code) =>
			withCurrency(fmt(amount), currency[code] || code || "عملة غير محددة");
		const label = currency[books.currency] || books.currency;
		note.textContent = [
			"عملة الشركة " + label + " · الحسابات النشطة المتاحة حتى " + books.as_of,
			(data.fx?.accounts.length || data.settlement?.accounts.length) && "يظهر كل رصيد بعملة حسابه",
			local.length !== eligible.length && "استُبعدت قيود محلية بعملة أو حساب غير متاح",
			costs.size && "تقييم المخزون وتكلفة المبيعات تقديريّان حتى المزامنة",
			books.partial && "البيانات جزئية حسب صلاحياتك",
			local.length && "تشمل التعديلات المحلية غير المثبتة في هذه النسخة",
			queue.some(
				(q) =>
					(q.review || q.blocked) &&
					!q.resolved &&
					!q.invoice &&
					(q.body.kind || q.body.task === "return")
			) && "العمليات قيد المراجعة مستبعدة",
		]
			.filter(Boolean)
			.join(" · ");

		if (view.value === "day") {
			const sections = {
				sales: ["sale", "المبيعات"],
				purchases: ["purchase", "المشتريات"],
				receipts: ["collection", "المقبوضات"],
				payments: ["payment", "المدفوعات"],
			};
			add(
				output,
				"small",
				"إجماليات الفواتير والسندات بتاريخ آخر تحديث مع التغييرات المحلية للتاريخ نفسه. لا تشمل قيود اليومية أو التحويلات الداخلية."
			);
			const originals = new Map(queue.map((q) => [q.body.operation, q.body]));
			for (const [key, rows] of Object.entries(books.day || {})) {
				if (!Object.hasOwn(sections, key)) continue;
				const [kind, title] = sections[key];
				const totals = new Map(rows.map((r) => [r.currency, r.amount]));
				const changes = new Map();
				for (const q of local) {
					const b = q.body.original ? originals.get(q.body.original) : q.body;
					if (!b || b.task === "order" || b.settlement || b.date !== books.as_of) continue;
					if (b.cash && kind === (b.task === "return" ? "payment" : "collection")) {
						changes.set(b.currency, (changes.get(b.currency) || 0n) + tradeAmount(b));
						if (!totals.has(b.currency)) totals.set(b.currency, "0");
						continue;
					}
					if ((b.kind || b.trade) !== kind) continue;
					const amount = ["sale", "purchase"].includes(kind) ? tradeAmount(b) : units(b.amount);
					const delta = q.body.original || q.body.task === "return" ? -amount : amount;
					changes.set(b.currency, (changes.get(b.currency) || 0n) + delta);
					if (!totals.has(b.currency)) totals.set(b.currency, "0");
				}
				if (!totals.size) totals.set(books.currency, "0");
				for (const [code, total] of totals) {
					const delta = changes.get(code) || 0n;
					const value = delta ? fmt(units(total) + delta) : total;
					row(
						output,
						title,
						delta ? "التغيّر المحلي " + fmt(delta) : books.as_of,
						withCurrency(value, currency[code] || code || "عملة غير محددة")
					);
				}
			}
			if (!books.day) add(output, "p", "زامن البيانات لتنزيل ملخص اليوم.");
			if (books.profit) {
				const today = local.filter((q) => q.body.date === books.as_of);
				const profit = profitSummary(
					books.profit,
					today.flatMap((q) => linesFor(q.body)),
					accounts
				);
				const base = (v) => display(v, books.currency);
				const missing =
					books.perpetual &&
					today.some(
						({ body: b }) => b.stock && (b.kind || b.trade) === "sale" && !costs.has(b.operation)
					);
				row(
					output,
					"نتيجة اليوم التقديرية",
					"إيرادات " + base(profit.income) + " · مصروفات " + base(profit.expenses),
					missing ? "تكلفة المبيعات غير مكتملة" : base(profit.income - profit.expenses)
				);
				for (const [account, amount] of profit.byAccount)
					if (amount) row(output, account, "مصروفات حسب الحساب", base(amount));
			}
			return;
		}

		// The server balances already contain all recent lines. Only layer outstanding changes once.
		const pending = local.flatMap((q) =>
			linesFor(q.body).map((line) => ({
				...line,
				delta: accountDelta(q.body, line),
				date: q.body.date,
				description: [
					["order", "inventory"].includes(q.body.task)
						? "حركة مخزون"
						: q.body.task === "return"
						? "مرتجع " + titles[q.body.trade]
						: q.body.original
						? "عكس قيد"
						: titles[q.body.kind],
					q.invoice || q.body.operation.slice(0, 8),
					q.invoice ? "تمت المزامنة" : "محلي",
				].join(" · "),
			}))
		);
		const totals = new Map();
		function accumulate(code, value) {
			const current = totals.get(code) || { debit: 0n, credit: 0n };
			if (value >= 0n) current.debit += value;
			else current.credit -= value;
			totals.set(code, current);
		}
		const rows = document.createElement("div");
		if (movements) {
			if (books.recent_limited || data.fx?.recent_limited || data.settlement?.recent_limited)
				add(
					output,
					"p",
					"المتاح آخر " +
						books.recent_limit +
						" حركة لكل من حسابات عملة الشركة وحسابات العملات الأخرى، مع الحركات المحلية. الإجماليات تخص النتائج المعروضة فقط."
				);
			const query = party.value.trim().toLowerCase();
			const names = new Map();
			for (const c of data.customers || []) names.set("Customer:" + c.name, c.customer_name);
			for (const s of books.suppliers || []) names.set("Supplier:" + s.name, s.supplier_name);
			const partyName = (line) =>
				names.get(line.party_type + ":" + line.party) || masterName(vault.state, line.party);
			const visible = [
				...pending.reverse(),
				...books.recent,
				...(data.fx?.recent || []),
				...(data.settlement?.recent || []),
			]
				.filter(
					(line) =>
						(!date.value || line.date === date.value) &&
						(!account.value || line.account === account.value) &&
						(!query || [line.party, partyName(line)].join(" ").toLowerCase().includes(query))
				)
				.sort((a, b) => b.date.localeCompare(a.date));
			for (const line of visible) {
				const delta = line.delta ?? units(line.debit) - units(line.credit);
				const code = accounts.get(line.account)?.account_currency || books.currency;
				accumulate(code, delta);
				const description =
					line.description || (vouchers[line.voucher_type] || "مستند") + " · " + line.voucher_no;
				row(
					rows,
					line.account,
					[line.date, description, partyName(line)].filter(Boolean).join(" · "),
					(delta < 0n ? "دائن " : "مدين ") + display(delta < 0n ? -delta : delta, code)
				);
			}
		} else {
			const deltas = new Map();
			for (const line of pending)
				deltas.set(line.account, (deltas.get(line.account) || 0n) + line.delta);
			for (const a of accounts.values()) {
				if (
					cash
						? !["Bank", "Cash"].includes(a.account_type)
						: account.value && a.name !== account.value
				)
					continue;
				const change = deltas.get(a.name) || 0n;
				const balance = units(a.balance) + change;
				accumulate(a.account_currency, balance);
				const direction = balance < 0n ? "دائن " : balance > 0n ? "مدين " : "";
				row(
					rows,
					a.name,
					change
						? "رصيد النظام " + fmt(units(a.balance)) + " · التغيّر " + fmt(change)
						: "حسب آخر تحديث",
					direction + display(balance < 0n ? -balance : balance, a.account_currency)
				);
			}
		}
		if (!rows.childElementCount) {
			add(output, "p", "لا توجد نتائج مطابقة في البيانات المحفوظة.");
			return;
		}
		for (const [code, { debit, credit }] of totals)
			row(
				output,
				cash
					? "صافي الصناديق والبنوك"
					: movements
					? "إجمالي الحركة المعروضة"
					: "مجموع الأرصدة المعروضة",
				"مدين " + fmt(debit) + " · دائن " + fmt(credit),
				"الصافي " + display(debit - credit, code)
			);
		output.append(rows);
	}

	return function refresh() {
		const current = account.value;
		account.replaceChildren(new Option("كل الحسابات", ""));
		for (const a of accountsOf(vault.state.data))
			account.add(new Option(a.name, a.name, false, a.name === current));
		draw();
	};
}

export function profitSummary(confirmed, local, accounts) {
	let income = 0n,
		expenses = 0n;
	const byAccount = new Map();
	function book(account, root, delta) {
		if (root === "Income") income -= delta;
		if (root === "Expense") {
			expenses += delta;
			byAccount.set(account, (byAccount.get(account) || 0n) + delta);
		}
	}
	for (const r of confirmed) book(r.account, r.root, units(r.balance));
	for (const l of local)
		book(l.account, accounts.get(l.account)?.root_type, units(l.debit) - units(l.credit));
	return { income, expenses, byAccount };
}
