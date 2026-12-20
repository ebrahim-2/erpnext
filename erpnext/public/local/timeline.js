import { invoices } from "./debts.js";
import { titles, money, withCurrency } from "./ledger.js";
import { orderModes } from "./orders.js";
import { operationModes } from "./operations.js";

const vouchers = {
	"Sales Invoice": titles.sale,
	"Purchase Invoice": titles.purchase,
	"Payment Entry": "سند قبض أو دفع",
	"Journal Entry": titles.journal,
	Quotation: "عرض سعر",
	"Sales Order": "أمر بيع",
	"Purchase Order": "أمر شراء",
	"Delivery Note": "إذن تسليم",
	"Purchase Receipt": "استلام مشتريات",
	"Stock Entry": "حركة مخزون",
	"Stock Reconciliation": "جرد وتسوية",
	"Remittance Record": "حوالة",
	"Cashbox Close": "جرد الصندوق",
};
const fields = {
	docstatus: "حالة المستند",
	status: "الحالة",
	workflow_state: "الموافقة",
	posting_date: "تاريخ الترحيل",
	transaction_date: "تاريخ العملية",
	due_date: "تاريخ الاستحقاق",
	received_on: "تاريخ الاستلام",
	follow_up_date: "موعد المتابعة",
	base_grand_total: "الإجمالي بعملة الشركة",
	base_paid_amount: "المبلغ المسدّد بعملة الشركة",
	total_debit: "إجمالي المدين بعملة الشركة",
	total_incoming_value: "قيمة المخزون الوارد بعملة الشركة",
	difference_amount: "فرق التسوية بعملة الشركة",
};
const statuses = {
	0: "مسودة",
	1: "معتمد",
	2: "ملغى",
	Approved: "معتمد",
	Rejected: "مرفوض",
	Pending: "قيد المراجعة",
	Submitted: "معتمد",
	Draft: "مسودة",
	Cancelled: "ملغى",
	Unpaid: "غير مسدد",
	Paid: "مسدد",
	Overdue: "متأخر",
	"Partly Paid": "مسدد جزئيًا",
};
const label = (s) => (Object.hasOwn(statuses, s) ? statuses[s] : s ?? "—");
const join = (...parts) => parts.filter(Boolean).join(" · ");
const stamp = (v) => String(v || "").slice(0, 19);
const localTitle = (b) => {
	if (b.task === "order") return orderModes[b.mode];
	if (b.task === "operation") return operationModes[b.mode] || "مرفق";
	if (b.task === "return") return "مرتجع " + titles[b.trade];
	if (b.task === "approval") return "قرار الموافقة";
	if (b.task === "inventory") return "حركة مخزون";
	if (b.task === "cash_count") return "جرد الصندوق";
	if (b.task === "schedule") return "خطة سداد";
	if (b.task) return "إضافة للدليل";
	if (b.original) return "عكس قيد";
	return titles[b.kind] || (b.against ? "مسودة قبض" : "مسودة بيع");
};

export function activity({ data, queue }, date = "", query = "") {
	if (!data.books?.can_read_ledger) return [];
	const events = [];
	const local = queue.filter((q) => q.body.actor === data.user && q.body.company === data.company);
	const lookup = new Map(local.map((q) => [q.body.operation, q.invoice || q.body.operation.slice(0, 8)]));
	const waiting = new Set();
	for (const q of local) {
		if (q.resolved) continue;
		const b = q.body;
		if (b.task === "approval" && q.invoice) {
			// The decision is ours, but a document may no longer be visible after approval.
			// Only identify it when included in the current authorized snapshot.
			const visible = data.timeline?.some((doc) => doc.doctype === b.doctype && doc.name === b.name);
			events.push({
				at: b.date,
				title: join("قرار الموافقة", visible && b.name),
				detail: join(vouchers[b.doctype], label(b.state) + " ← " + label(b.target)),
				state: "تمت المزامنة",
			});
			continue;
		}
		if (q.invoice && !q.hold) continue;
		if (b.task === "approval") waiting.add(JSON.stringify([b.doctype, b.name]));
		const ref = lookup.get(b.original || b.source) || b.against;
		events.push({
			at: b.date,
			title: join(localTitle(b), b.name || lookup.get(b.operation)),
			detail: join(b.party || b.customer || b.supplier, ref && "مرتبط بـ " + ref),
			state:
				q.review || q.blocked ? "تحتاج إلى مراجعة" : q.hold ? "بانتظار الموافقة" : "بانتظار المزامنة",
		});
	}
	for (const item of data.approvals?.items || []) {
		if (waiting.has(JSON.stringify([item.doctype, item.name]))) continue;
		events.push({
			at: stamp(item.modified || item.date),
			title: join(vouchers[item.doctype], item.name),
			state: "بانتظار قرارك",
			detail: label(item.state),
		});
	}
	for (const doc of data.timeline || []) {
		if (!Object.hasOwn(vouchers, doc.doctype)) continue;
		const title = join(vouchers[doc.doctype], doc.name);
		const links = doc.links.map(([dt, name]) => join(vouchers[dt], name)).join("، ");
		events.push({
			title,
			at: stamp(doc.at),
			state: label(doc.status),
			detail: join(doc.party, links && "مرتبط بـ " + links),
			amount: doc.amount,
			currency: doc.currency,
		});
		for (const change of doc.changes) {
			const detail = change.fields
				.map(
					([field, before, after]) =>
						fields[field] + " من " + label(before) + " إلى " + label(after)
				)
				.join("، ");
			events.push({ title, at: stamp(change.at), state: "تعديل", detail: join(doc.party, detail) });
		}
	}
	const text = query.trim().toLowerCase();
	return events
		.filter(
			(e) =>
				(!date || e.at?.slice(0, 10) === date) &&
				join(e.title, e.detail, e.state).toLowerCase().includes(text)
		)
		.sort((a, b) => stamp(b.at).localeCompare(stamp(a.at)));
}

const periods = [
	"متأخر",
	"اليوم",
	"من يوم إلى ٧ أيام",
	"من ٨ إلى ٣٠ يومًا",
	"من ٣١ إلى ٩٠ يومًا",
	"بعد ٩٠ يومًا",
	"دون موعد محدد",
];

// An invoice appears in exactly one maturity bucket, in its control currency.
// These are outstanding obligations, not a projection of the actual cash balance.
export function maturities(state, asOf, search = "") {
	const warnings = new Set();
	const buckets = new Map();
	if (!state.data.books?.can_read_ledger) return { rows: [], warnings: [] };
	const query = search.trim().toLowerCase();
	const scoped = {
		data: state.data,
		queue: state.queue.filter(
			(q) => q.body.actor === state.data.user && q.body.company === state.data.company
		),
	};
	for (const payable of [false, true]) {
		const side = invoices(scoped, payable);
		for (const message of side.warnings)
			warnings.add((payable ? "المورّدون · " : "العملاء · ") + message);
		for (const invoice of side.rows) {
			if (!join(invoice.label, invoice.party, invoice.name).toLowerCase().includes(query)) continue;
			const days = (Date.parse(invoice.due) - Date.parse(asOf)) / 86400000;
			const index = !Number.isFinite(days)
				? 6
				: days < 0
				? 0
				: days === 0
				? 1
				: days <= 7
				? 2
				: days <= 30
				? 3
				: days <= 90
				? 4
				: 5;
			const code = invoice.currency;
			const key = code + ":" + index;
			const bucket = buckets.get(key) || { index, code, incoming: 0n, outgoing: 0n };
			bucket[payable ? "outgoing" : "incoming"] += invoice.remaining;
			buckets.set(key, bucket);
		}
	}
	return {
		rows: [...buckets.values()].sort((a, b) => a.index - b.index || a.code.localeCompare(b.code)),
		warnings: [...warnings],
	};
}

export function drawActivity({ state, output, row, add, date, query, currency, forecast }) {
	const display = (n, code) => withCurrency(n, currency[code] || code);
	if (forecast) {
		const { rows, warnings } = maturities(state, date, query);
		for (const message of warnings) add(output, "p", message);
		for (const { index, code, incoming, outgoing } of rows) {
			const fmt = (value) => display(money(value).replace(/\.?0+$/, ""), code);
			row(
				output,
				periods[index],
				join("لنا " + fmt(incoming), "علينا " + fmt(outgoing)),
				"الصافي " + fmt(incoming - outgoing)
			);
		}
		if (!rows.length) add(output, "p", "لا توجد مستحقات مطابقة في النسخة المحلية.");
		return;
	}
	const rows = activity(state, date, query);
	for (const e of rows.slice(0, 200)) {
		const amount = e.currency && e.amount != null ? display(e.amount, e.currency) : "";
		row(output, e.title, join(e.at, e.detail, amount), e.state);
	}
	if (!rows.length) add(output, "p", "لا توجد أنشطة مطابقة في النسخة المحلية.");
	if (rows.length > 200) add(output, "p", "تظهر آخر ٢٠٠ نتيجة. استخدم التاريخ أو البحث لتضييق النتائج.");
}
