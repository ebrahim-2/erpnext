import { active, entries, money, titles, units, withCurrency } from "./ledger.js";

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

export function setupReports({ vault, currency, row, el }) {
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

	function draw() {
		const { data, queue } = vault.state;
		const books = data.books;
		output.replaceChildren();
		if (!books?.can_read_ledger) {
			note.textContent = "لا تتوفر نسخة من دفتر الأستاذ. تحقّق من صلاحياتك ثم زامن البيانات.";
			for (const control of [view, account, date, party]) control.parentElement.hidden = true;
			clear.hidden = true;
			return;
		}
		const movements = view.value === "activity";
		const cash = view.value === "cash";
		view.parentElement.hidden = clear.hidden = false;
		date.parentElement.hidden = party.parentElement.hidden = !movements;
		account.parentElement.hidden = cash || view.value === "day";
		const fmt = (value) => money(value, books.precision);
		const accounts = new Set(books.accounts.map((a) => a.name));
		const eligible = queue.filter(active);
		const local = eligible.filter(
			(q) => q.body.currency === books.currency && entries(q.body).every((r) => accounts.has(r.account))
		);
		const label = currency[books.currency] || books.currency;
		note.textContent = [
			label + " · الحسابات النشطة المتاحة حتى " + books.as_of,
			local.length !== eligible.length && "استُبعدت قيود محلية بعملة أو حساب غير متاح",
			books.perpetual &&
				queue.some(
					(q) =>
						!q.included &&
						!q.review &&
						!q.resolved &&
						!q.blocked &&
						(q.body.task === "inventory" || (q.body.stock && q.body.kind === "sale"))
				) &&
				"تظهر قيود تقييم المخزون وتكلفة المبيعات بعد المزامنة",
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
				let change = 0n;
				for (const q of local) {
					const b = q.body.original ? originals.get(q.body.original) : q.body;
					if (!b || (b.kind || b.trade) !== kind || b.date !== books.as_of) continue;
					change +=
						(q.body.original || q.body.task === "return" ? -1n : 1n) * units(b.total || b.amount);
				}
				if (!totals.size || change) totals.set(books.currency, totals.get(books.currency) || "0");
				for (const [code, total] of totals) {
					const delta = code === books.currency ? change : 0n;
					const value = code === books.currency ? fmt(units(total) + delta) : total;
					row(
						output,
						title,
						delta ? "التغيّر المحلي " + fmt(delta) : books.as_of,
						withCurrency(value, currency[code] || code || "عملة غير محددة")
					);
				}
			}
			if (!books.day) add(output, "p", "زامن البيانات لتنزيل ملخص اليوم.");
			return;
		}

		// The server balances already contain all recent lines. Only layer outstanding changes once.
		const pending = local.flatMap((q) =>
			entries(q.body).map((line) => ({
				...line,
				date: q.body.date,
				description: [
					q.body.task === "return"
						? "مرتجع " + titles[q.body.trade]
						: q.body.original
						? "عكس قيد"
						: titles[q.body.kind],
					q.invoice || q.body.operation.slice(0, 8),
					q.invoice ? "تمت المزامنة" : "محلي",
				].join(" · "),
			}))
		);
		let debit = 0n,
			credit = 0n;
		const rows = document.createElement("div");
		if (movements) {
			if (books.recent_limited)
				add(
					output,
					"p",
					"المتاح آخر " +
						books.recent_limit +
						" حركة من النظام مع الحركات المحلية. الإجماليات تخص النتائج المعروضة فقط."
				);
			const query = party.value.trim().toLowerCase();
			const names = new Map();
			for (const c of data.customers || []) names.set("Customer:" + c.name, c.customer_name);
			for (const s of books.suppliers || []) names.set("Supplier:" + s.name, s.supplier_name);
			const partyName = (line) => names.get(line.party_type + ":" + line.party) || line.party;
			const visible = [...pending.reverse(), ...books.recent]
				.filter(
					(line) =>
						(!date.value || line.date === date.value) &&
						(!account.value || line.account === account.value) &&
						(!query || [line.party, partyName(line)].join(" ").toLowerCase().includes(query))
				)
				.sort((a, b) => b.date.localeCompare(a.date));
			for (const line of visible) {
				const dr = units(line.debit),
					cr = units(line.credit);
				debit += dr;
				credit += cr;
				const description =
					line.description || (vouchers[line.voucher_type] || "مستند") + " · " + line.voucher_no;
				row(
					rows,
					line.account,
					[line.date, description, partyName(line)].filter(Boolean).join(" · "),
					[dr && "مدين " + fmt(dr), cr && "دائن " + fmt(cr)].filter(Boolean).join(" · ")
				);
			}
		} else {
			const deltas = new Map();
			for (const line of pending)
				deltas.set(
					line.account,
					(deltas.get(line.account) || 0n) + units(line.debit) - units(line.credit)
				);
			for (const a of books.accounts) {
				if (
					cash
						? !["Bank", "Cash"].includes(a.account_type)
						: account.value && a.name !== account.value
				)
					continue;
				const change = deltas.get(a.name) || 0n;
				const balance = units(a.balance) + change;
				if (balance > 0n) debit += balance;
				else credit -= balance;
				const direction = balance < 0n ? "دائن " : balance > 0n ? "مدين " : "";
				row(
					rows,
					a.name,
					change
						? "رصيد النظام " + fmt(units(a.balance)) + " · التغيّر " + fmt(change)
						: "حسب آخر تحديث",
					direction + fmt(balance < 0n ? -balance : balance)
				);
			}
		}
		if (!rows.childElementCount) {
			add(output, "p", "لا توجد نتائج مطابقة في البيانات المحفوظة.");
			return;
		}
		row(
			output,
			cash ? "صافي الصناديق والبنوك" : movements ? "إجمالي الحركة المعروضة" : "مجموع الأرصدة المعروضة",
			"مدين " + fmt(debit) + " · دائن " + fmt(credit),
			"الصافي " + fmt(debit - credit)
		);
		output.append(rows);
	}

	return function refresh() {
		const current = account.value;
		account.replaceChildren(new Option("كل الحسابات", ""));
		for (const a of vault.state.data.books?.accounts || [])
			account.add(new Option(a.name, a.name, false, a.name === current));
		draw();
	};
}
