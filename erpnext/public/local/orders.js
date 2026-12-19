import { invoiceMovements, money, product, units, withCurrency } from "./ledger.js";
import { invoiceStock, stockCatalog, verifyInvoiceStock, availableToReserve } from "./inventory.js";
import { masterDirectory } from "./masters.js";
import { trackingFields } from "./tracking.js";

export const orderModes = {
	quotation: "عرض سعر",
	salesOrder: "أمر بيع",
	purchaseOrder: "أمر شراء",
	deliveryNote: "إذن تسليم",
	purchaseReceipt: "إيصال استلام مشتريات",
};
const previous = { salesOrder: "quotation", deliveryNote: "salesOrder", purchaseReceipt: "purchaseOrder" };
const movement = (mode) => ["deliveryNote", "purchaseReceipt"].includes(mode);
const selling = (mode) => !["purchaseOrder", "purchaseReceipt"].includes(mode);
const id = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
function check(ok, message = "راجع المستند والكميات والأسعار.") {
	if (!ok) throw new RangeError(message);
}
export function orderRoute(body) {
	return body.mode.replace(/[A-Z]/g, (c) => "-" + c.toLowerCase());
}
export function orderDetails(b) {
	const currency = { YER: "ريال يمني قديم", YRN: "ريال يمني جديد", SAR: "ريال سعودي", USD: "دولار أمريكي" };
	return [
		orderModes[b.mode],
		b.party,
		b.warehouse,
		b.reserve && "حجز المخزون",
		!movement(b.mode) && b.due,
		b.lines.map((l) => l.code + " × " + l.qty + " · " + l.rate).join("، "),
		withCurrency(b.total, currency[b.currency] || b.currency),
	]
		.filter(Boolean)
		.join(" · ");
}
function validDay(day) {
	return (
		/^\d{4}-\d\d-\d\d$/.test(day) &&
		Number.isFinite(Date.parse(day)) &&
		new Date(day).toISOString().slice(0, 10) === day
	);
}
export function validateOrder(b, precision = 6) {
	const text = (s) => typeof s === "string" && s.trim() && s.length <= 255;
	check(
		b.task === "order" &&
			[b.actor, b.company, b.party, b.operation, b.mode, b.currency, b.date, b.due].every(text) &&
			typeof b.source === "string" &&
			Object.hasOwn(orderModes, b.mode) &&
			id.test(b.operation) &&
			b.trade === (selling(b.mode) ? "sale" : "purchase") &&
			/^[A-Z]{3}$/.test(b.currency) &&
			typeof b.reserve === "boolean" &&
			(!b.reserve || b.mode === "salesOrder") &&
			(b.source === "" || (previous[b.mode] && id.test(b.source) && b.source !== b.operation)) &&
			validDay(b.date) &&
			validDay(b.due) &&
			b.due >= b.date &&
			(text(b.warehouse) || (!movement(b.mode) && !b.reserve && b.warehouse === "")) &&
			movement(b.mode) === Object.hasOwn(b, "stock") &&
			(!movement(b.mode) || (b.due === b.date && b.stock)) &&
			Array.isArray(b.lines) &&
			b.lines.length &&
			b.lines.length <= 100 &&
			new Set(b.lines.map((l) => l.code)).size === b.lines.length
	);
	const allowed = [
		"task",
		"actor",
		"company",
		"operation",
		"currency",
		"date",
		"trade",
		"party",
		"mode",
		"source",
		"warehouse",
		"due",
		"reserve",
		"lines",
		"total",
		"stock",
	];
	check(Object.keys(b).every((k) => allowed.includes(k)));
	let total = 0n;
	for (const l of b.lines) {
		check(Object.keys(l).length === 5 && [l.unit, l.code, l.account, l.qty, l.rate].every(text));
		total += product(l.qty, l.rate, precision);
	}
	check(typeof b.total === "string" && units(b.total) === total && total < 10n ** 18n);
	if (b.stock) {
		check(b.stock.warehouse === b.warehouse);
		invoiceMovements(b);
	}
	return total;
}

function remaining(state, source, code) {
	const original = source.lines.find((l) => l.code === code);
	if (!original) return 0n;
	return state.queue
		.filter((q) => q.body.task === "order" && !q.resolved && q.body.source === source.operation)
		.reduce(
			(qty, q) => qty - units(q.body.lines.find((l) => l.code === code)?.qty || "0"),
			units(original.qty)
		);
}
export function verifyOrder(state, b, today) {
	const { data, queue } = state;
	const total = validateOrder(b, data.books.precision);
	check(
		b.actor === data.user &&
			b.company === data.company &&
			b.currency === data.currency &&
			data.orders?.includes(b.mode) &&
			b.date <= today &&
			b.date >= data.books.from_date &&
			b.date <= data.books.to_date,
		"راجع تاريخ المستند وصلاحياتك."
	);
	const catalog = masterDirectory(state);
	const sale = selling(b.mode);
	check(
		(sale ? catalog.customers : catalog.suppliers).some(
			(p) => p.name === b.party && (!p.default_currency || p.default_currency === b.currency)
		),
		"اختر طرفًا بعملة الشركة."
	);
	const items = sale ? catalog.items : catalog.buy_items;
	const stock = stockCatalog(state);
	if (b.warehouse) check(stock?.warehouses.includes(b.warehouse), "اختر مستودعًا متاحًا.");
	const parent = queue.find(
		(q) =>
			q.body.operation === b.source && q.body.task === "order" && !q.review && !q.blocked && !q.resolved
	)?.body;
	if (b.source)
		check(
			parent &&
				parent.party === b.party &&
				parent.mode === previous[b.mode] &&
				parent.date <= b.date &&
				(parent.mode === "quotation"
					? parent.due >= b.date && !queue.some((q) => !q.resolved && q.body.source === b.source)
					: !parent.warehouse || parent.warehouse === b.warehouse),
			"راجع المستند الأصلي وتاريخه."
		);
	for (const line of b.lines) {
		const item = items.find((i) => i.name === line.code);
		check(item && item.stock_uom === line.unit, "راجع الصنف ووحدته.");
		const isStock = item.is_stock_item || stock?.items.some((i) => i.name === line.code);
		if (isStock && b.mode !== "quotation") check(b.warehouse, "اختر المستودع.");
		if (parent)
			check(
				remaining(state, parent, line.code) >= units(line.qty) &&
					units(parent.lines.find((l) => l.code === line.code).rate) === units(line.rate),
				"راجع الكمية المتبقية وسعر المستند الأصلي."
			);
		if (b.reserve)
			check(
				data.orders.includes("reserve") &&
					isStock &&
					availableToReserve(state, line.code, b.warehouse) >= units(line.qty),
				"الكمية المتاحة للحجز غير كافية."
			);
	}
	verifyInvoiceStock(state, b);
	return total;
}
export function orderForm({ mode, panel, vault, field, button, add, number, date, estimate }) {
	const { data, queue } = vault.state;
	const catalog = masterDirectory(vault.state),
		stock = stockCatalog(vault.state);
	const sale = selling(mode),
		moving = movement(mode);
	const parents = queue.filter(
		(q) =>
			q.body.task === "order" &&
			q.body.mode === previous[mode] &&
			!q.review &&
			!q.resolved &&
			!q.blocked &&
			q.body.lines.some((l) => remaining(vault.state, q.body, l.code) > 0n)
	);
	const source =
		previous[mode] &&
		field(
			panel,
			orderModes[previous[mode]],
			"source",
			parents.map((q) => ({
				name: q.body.operation,
				label: (q.invoice || q.body.operation.slice(0, 8)) + " · " + q.body.party,
			}))
		);
	if (source) {
		source.required = false;
		source.options[0].text = "مستند مستقل";
	}
	const party = field(
		panel,
		sale ? "العميل" : "المورّد",
		"party",
		(sale ? catalog.customers : catalog.suppliers)
			.filter((p) => !p.default_currency || p.default_currency === data.currency)
			.map((p) => ({ name: p.name, label: p.customer_name || p.supplier_name || p.name }))
	);
	const due =
		!moving &&
		field(
			panel,
			mode === "quotation" ? "صالح حتى" : sale ? "تاريخ التسليم" : "تاريخ الاستلام",
			"due",
			null,
			date.value
		);
	if (due) {
		due.type = "date";
		due.inputMode = "";
	}
	const warehouse = field(
		panel,
		"المستودع",
		"warehouse",
		(stock?.warehouses || []).map((name) => ({ name }))
	);
	warehouse.required = moving;
	warehouse.parentNode.hidden = !stock?.warehouses?.length && !moving;
	const reserve =
		mode === "salesOrder" &&
		data.orders.includes("reserve") &&
		field(
			panel,
			"حجز المخزون",
			"reserve",
			[
				{ name: "no", label: "دون حجز" },
				{ name: "yes", label: "طلب حجز الكمية عند المزامنة" },
			],
			"no"
		);
	const items = (sale ? catalog.items : catalog.buy_items).filter(
		(i) => !moving || stock?.items.some((s) => s.name === i.name)
	);
	const rows = add(panel, "div");
	function append(initial) {
		if (rows.children.length >= 100) return;
		const line = add(rows, "fieldset");
		const code = field(
			line,
			"الصنف",
			"code",
			items.map((i) => ({ name: i.name, label: i.item_name + " · " + i.name })),
			initial?.code || ""
		);
		const pair = add(line, "div");
		pair.className = "pair";
		const qty = field(pair, "الكمية", "qty", null, initial?.qty || "1"),
			rate = field(pair, "سعر الوحدة", "rate", null, initial?.rate || "");
		const unit = add(line, "small");
		const tracker = moving && trackingFields(line, () => vault.state);
		line.refresh = () => {
			const item = items.find((i) => i.name === code.value);
			unit.textContent = item?.stock_uom || "";
			if (tracker)
				tracker.show(
					stock?.items.find((i) => i.name === code.value),
					warehouse.value,
					sale ? "sale" : "receipt"
				);
		};
		code.onchange = () => {
			line.refresh();
			const item = items.find((i) => i.name === code.value);
			rate.value = sale && item?.reference != null ? String(item.reference) : "";
			estimate();
		};
		line.read = () => ({
			code: code.value,
			unit: items.find((i) => i.name === code.value)?.stock_uom,
			qty: number(qty.value),
			rate: number(rate.value),
			account: (sale ? data.books.defaults.income : data.books.defaults.expense) || "-",
		});
		line.pick = () => tracker && tracker.read();
		button(line, "حذف الصنف", () => {
			if (rows.children.length > 1) line.remove();
			estimate();
		});
		line.refresh();
	}
	append();
	button(panel, "إضافة صنف", () => append()).dataset.addRow = "1";
	warehouse.onchange = () => {
		for (const r of rows.children) r.refresh();
		estimate();
	};
	if (source)
		source.onchange = () => {
			const parent = parents.find((q) => q.body.operation === source.value)?.body;
			if (!parent) return;
			party.value = parent.party;
			warehouse.value = parent.warehouse;
			rows.replaceChildren();
			for (const l of parent.lines) {
				const qty = remaining(vault.state, parent, l.code);
				if (qty > 0n) append({ ...l, qty: money(qty).replace(/\.?0+$/, "") });
			}
			if (!rows.children.length) append();
			estimate();
		};
	add(
		panel,
		"p",
		moving
			? "تتغيّر الكمية دون تسجيل فاتورة أو دفعة."
			: "لا يغيّر هذا المستند رصيد المخزون أو حساب الطرف."
	);
	return () => {
		if (source && source.selectedIndex < 0) throw new RangeError("راجع المستند الأصلي.");
		const lines = Array.from(rows.children, (r) => r.read());
		const tracking = Object.fromEntries(
			Array.from(rows.children, (r, i) => [lines[i].code, r.pick()]).filter(([, p]) => p)
		);
		const trade = sale ? "sale" : "purchase";
		return {
			task: "order",
			mode,
			trade,
			party: party.value,
			due: due ? due.value : date.value,
			source: source?.value || "",
			warehouse: warehouse.value,
			reserve: reserve?.value === "yes",
			lines,
			total: money(
				lines.reduce((n, l) => n + product(l.qty, l.rate, data.books.precision), 0n),
				data.books.precision
			),
			...(moving
				? {
						stock: invoiceStock(
							vault.state,
							trade,
							warehouse.value,
							lines,
							tracking,
							false,
							date.value
						),
				  }
				: {}),
		};
	};
}
