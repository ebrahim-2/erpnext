import { orderModes } from "./orders.js";
// All output is built from the encrypted profile, without opening a network URL.
// Keep user-supplied text out of markup and spreadsheet formulas.
import { money, units, tradeLines, titles, entries, withCurrency } from "./ledger.js";
import { taxAmounts } from "./taxes.js";
import { masterName, masterDirectory } from "./masters.js";

function add(parent, tag, text = "") {
	const e = document.createElement(tag);
	e.textContent = text;
	parent.append(e);
	return e;
}
const fmt = (n) => money(n).replace(/\.?0+$/, "");
const cash = (n, code, currency) => withCurrency(fmt(n), currency[code] || code);
function name(state, key, list, field) {
	const r = list?.find((a) => a.name === key);
	return r?.[field] || masterName(state, key);
}
export function voucher(state, q, currency) {
	const b = q.body,
		kind = b.kind || b.trade;
	const title = b.opening
		? "قيد افتتاحي"
		: b.task === "order"
		? orderModes[b.mode]
		: (b.task === "return" ? "مرتجع " : "") + titles[kind];
	const rows = [];
	const amount = (n) => cash(n, b.currency, currency);
	const directory = masterDirectory(state);
	const sale = kind === "sale" || kind === "collection";
	const party = b.party || b.customer || b.supplier;
	const lookup = (ref) => state.queue.find((r) => r.body.operation === ref)?.invoice || ref?.slice(0, 8);
	if (party)
		rows.push([
			sale ? "العميل" : "المورّد",
			name(
				state,
				party,
				sale ? directory.customers : directory.suppliers,
				sale ? "customer_name" : "supplier_name"
			),
		]);
	if (b.against || b.source)
		rows.push([b.task === "order" ? "المستند المرتبط" : "مرجع الفاتورة", b.against || lookup(b.source)]);
	if (b.remark) rows.push(["البيان", b.remark]);
	if (b.due) rows.push([b.mode === "quotation" ? "صالح حتى" : "تاريخ التسليم", b.due]);
	if (b.stock || b.warehouse) rows.push(["المستودع", b.stock?.warehouse || b.warehouse]);
	if (["sale", "purchase"].includes(kind)) {
		const lines = tradeLines(b);
		const t = taxAmounts(lines, b.adjustment);
		rows.push(["الصنف", "الكمية × السعر", "الصافي"]);
		const items = sale ? directory.items : directory.buy_items;
		lines.forEach((l, i) => {
			const item = name(state, l.code, items, "item_name");
			rows.push([
				item === l.code ? item : item + " · " + masterName(state, l.code),
				l.qty + " × " + l.rate,
				fmt(t.net[i]),
			]);
		});
		if (t.discount)
			rows.push(
				["قبل الخصم", amount(t.net.reduce((s, n) => s + n, t.discount))],
				["الخصم", amount(t.discount)]
			);
		for (const tax of t.taxes) rows.push(["الضريبة", amount(tax.amount)]);
		rows.push(["الإجمالي", amount(t.total)]);
		if (b.fx) rows.push(["سعر الصرف", b.fx.rate]);
		if (b.cash) {
			rows.push(
				[b.task === "return" ? "رُدّ نقدًا" : "سُدّد نقدًا", amount(t.total)],
				["الصندوق", b.cash.account],
				["الوردية", b.cash.shift]
			);
			if (q.payment) rows.push(["السند", q.payment]);
			if (b.cash.tendered && b.task !== "return") {
				rows.push(
					["المستلم", amount(units(b.cash.tendered))],
					["الباقي", amount(units(b.cash.tendered) - t.total)]
				);
			}
		}
	} else if (kind === "journal") {
		rows.push(["الحساب", "مدين", "دائن"]);
		for (const l of entries(b))
			rows.push([
				[l.account, masterName(state, l.party)].filter(Boolean).join(" · "),
				fmt(units(l.debit)),
				fmt(units(l.credit)),
			]);
		rows.push(["الإجمالي", amount(entries(b).reduce((s, l) => s + units(l.debit), 0n))]);
	} else {
		for (const p of b.settlement?.payments || [])
			rows.push([p.account, cash(units(p.amount), p.currency, currency)]);
		if (b.account) rows.push(["الصندوق أو البنك", b.account]);
		rows.push(["المبلغ المسدّد", cash(units(b.amount), b.settlement?.currency || b.currency, currency)]);
	}
	const revoked = state.queue.some((r) => r.body.original === b.operation && r.invoice && !r.resolved);
	const status = revoked
		? "ملغى"
		: q.hold
		? "طلب بانتظار الموافقة"
		: q.review || q.blocked
		? "قيد المراجعة"
		: q.invoice
		? "تمت المزامنة"
		: "نسخة محلية غير معتمدة";
	return {
		title,
		company: b.company,
		date: b.date,
		reference: q.invoice || b.operation.slice(0, 8),
		status,
		rows,
	};
}

export function shareText(doc) {
	return [
		doc.company,
		doc.title,
		doc.reference,
		doc.date,
		doc.status,
		...doc.rows.map((r) => r.join(" · ")),
	]
		.filter(Boolean)
		.join("\n");
}

export function csv(doc) {
	const cell = (v) => {
		const raw = String(v ?? "");
		const safe = /^[\s\u200e\u200f\u2066-\u2069]*[=+@-]/.test(raw) ? "'" + raw : raw;
		return '"' + safe.replaceAll('"', '""') + '"';
	};
	return (
		"\ufeff" +
		[[doc.company, doc.title, doc.reference, doc.date, doc.status], ...doc.rows]
			.map((r) => r.map(cell).join(","))
			.join("\r\n")
	);
}
function print(doc, width) {
	const sheet = add(document.body, "article");
	sheet.id = "offline-sheet";
	sheet.hidden = true;
	sheet.dataset.paper = width;
	add(sheet, "h2", doc.company);
	add(sheet, "h3", doc.title);
	add(sheet, "p", [doc.date, doc.reference, doc.status].filter(Boolean).join(" · "));
	const table = add(sheet, "table");
	for (const cells of doc.rows) {
		const tr = add(table, "tr");
		for (const text of cells) add(tr, "td", text);
		if (cells.length < 3) tr.lastChild.colSpan = 4 - cells.length;
	}
	try {
		window.print();
	} finally {
		sheet.remove();
	}
}

export function outputActions(parent, build, label = "طباعة ومشاركة") {
	const details = add(parent, "details");
	add(details, "summary", label);
	const format = add(add(details, "label", "مقاس الورق"), "select");
	format.add(new Option("A4 · طباعة أو حفظ PDF", "A4"));
	for (const width of ["58", "80"]) format.add(new Option("حراري " + width + " مم", width));
	const action = (text, callback) => {
		const button = add(details, "button", text);
		button.type = "button";
		button.onclick = () => callback(build());
	};
	action("طباعة أو حفظ PDF", (doc) => print(doc, format.value));
	action("تنزيل CSV", (doc) => {
		const link = document.createElement("a");
		link.download = doc.title + "-" + doc.date + ".csv";
		link.href = URL.createObjectURL(new Blob([csv(doc)], { type: "text/csv;charset=utf-8" }));
		link.click();
		setTimeout(() => URL.revokeObjectURL(link.href), 1000);
	});
	action("نسخ نص لواتساب", async (doc) => {
		const text = shareText(doc);
		try {
			await navigator.clipboard.writeText(text);
			status.textContent = "نُسخ النص. راجع البيانات والمستلم قبل الإرسال.";
		} catch {
			status.textContent = text;
		}
	});
	const status = add(details, "small");
	status.setAttribute("role", "status");
	return details;
}
export function voucherActions(parent, vault, q, currency) {
	if (
		q.resolved ||
		q.body.original ||
		(!q.body.kind && q.body.task !== "return" && q.body.task !== "order")
	)
		return;
	const target = parent.querySelector("details") || parent;
	outputActions(target, () => voucher(vault.state, q, currency));
}
