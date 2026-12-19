import { attachScanner } from "./barcode.js";
import {
	tracked,
	trackingLabel,
	validateTracking,
	checkTracking,
	trackingFields,
	validateBatch,
	batchLabel,
	localBatch,
	countBefore,
	counted,
	validateCount,
} from "./tracking.js";
import { ruleFor } from "./approval.js";
import { estimatedMovement } from "./valuation.js";
import { translatedMasterRef } from "./masters.js";
import { enqueue, invoiceMovements, tradeLines, money, units, withCurrency } from "./ledger.js";

const actions = {
	transfer: "تحويل بين مستودعين",
	receipt: "إضافة للمخزون",
	issue: "صرف أو إتلاف",
	count: "جرد وتسوية",
	batch: "إنشاء دفعة",
};
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const decimal = /^\d{1,12}(?:\.\d{1,6})?$/;
const scale = 1000000n;
const format = (n) => money(n).replace(/\.?0+$/, "");
const needsRate = (action, before) => action === "receipt" || (action === "count" && before === 0n);
const title = (item) =>
	item.local
		? [item.item_name, item.code, "محلي"].filter(Boolean).join(" · ")
		: item.item_name === item.name
		? item.name
		: item.item_name + " · " + item.name;
const unitName = (item, name) => item?.units.find((r) => r.unit === name)?.label || name;
const key = (item, warehouse) => JSON.stringify([item, warehouse]);

function check(ok, reason = "راجع بيانات حركة المخزون.") {
	if (!ok) throw new RangeError(reason);
}

// Stock stays in the item's base unit. Refuse a conversion that would silently round the result.
function quantity(b) {
	const raw = units(b.qty) * units(b.factor);
	check(raw % scale === 0n, "تحتاج هذه الكمية إلى تقريب. أدخل الكمية بوحدة المخزون.");
	return raw / scale;
}

export function validateInventory(b) {
	check(b?.task === "inventory" && b.action !== "batch" && Object.hasOwn(actions, b.action));
	const fields = [
		"task",
		"action",
		"actor",
		"company",
		"currency",
		"operation",
		"date",
		"item",
		"warehouse",
		"unit",
		"qty",
		"factor",
		"before",
	];
	if (b.action === "transfer") fields.push("target", "target_before");
	if (Object.hasOwn(b, "recorded_time")) {
		fields.push("recorded_time");
		check(/^(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(b.recorded_time));
	}
	check(typeof b.before === "string" && decimal.test(b.before), "راجع رصيد المستودع.");
	const before = units(b.before);
	const scoped = b.action === "count" && Object.hasOwn(b, "tracking");
	check(scoped === Object.hasOwn(b, "count_before"));
	if (scoped) validateCount(b);
	if (needsRate(b.action, scoped ? units(b.count_before.qty) : before)) fields.push("rate");
	if (Object.hasOwn(b, "reason")) fields.push("reason");
	if (Object.hasOwn(b, "standard_rate")) {
		fields.push("standard_rate");
		check(
			decimal.test(b.standard_rate) &&
				units(b.standard_rate) > 0n &&
				(!b.rate || units(b.rate) === units(b.standard_rate)),
			"استخدم التكلفة المعيارية المعتمدة للصنف."
		);
	}
	check(
		Object.keys(b).length === fields.length + Number(Object.hasOwn(b, "tracking")) + Number(scoped) &&
			fields.every((k) => typeof b[k] === "string" && b[k].trim() && b[k].length <= 255)
	);
	check(uuid.test(b.operation) && /^\d{4}-\d\d-\d\d$/.test(b.date) && /^[A-Z]{3}$/.test(b.currency));
	check(!b.reason || (b.reason.length <= 240 && !/[<>]/.test(b.reason)), "اكتب البيان دون وسوم.");
	check(
		decimal.test(b.factor) && units(b.factor) > 0n && decimal.test(b.qty),
		"أدخل كمية صحيحة دون فواصل الآلاف."
	);
	const qty = quantity(b);
	if (Object.hasOwn(b, "tracking")) {
		check(units(b.factor) === scale);
		if (!scoped) validateTracking(b.tracking, qty);
	}
	check(decimal.test(format(qty)), "الكمية كبيرة جدًا.");
	if (b.action === "count") {
		check(units(b.factor) === scale, "أدخل الجرد بوحدة المخزون.");
		check(scoped || before !== qty, "الكمية الفعلية مطابقة للرصيد. لا حاجة للتسوية.");
	} else check(qty > 0n, "أدخل كمية أكبر من صفر.");
	if (b.action === "transfer")
		check(b.target !== b.warehouse && decimal.test(b.target_before), "اختر مستودعًا آخر.");
	if (b.action === "issue" || b.action === "transfer")
		check(qty <= before, "الكمية أكبر من رصيد المستودع.");
	if (b.action === "receipt" || b.action === "transfer")
		check(
			decimal.test(format(qty + (b.action === "transfer" ? units(b.target_before) : before))),
			"الرصيد بعد الحركة كبير جدًا."
		);
	if (b.rate) check(decimal.test(b.rate) && units(b.rate) > 0n, "أدخل تكلفة وحدة المخزون.");
	return true;
}

export function inventoryLabel(b, inventory) {
	const first = b.stock ? tradeLines(b)[0] : b;
	const code = b.stock ? first.code : b.item;
	const item = inventory?.items.find((i) => i.name === code);
	const action = b.stock
		? b.task === "order"
			? b.trade === "sale"
				? "إذن تسليم"
				: "إيصال استلام مشتريات"
			: b.task === "return"
			? b.trade === "sale"
				? "استلام مرتجع مبيعات"
				: "صرف مرتجع مشتريات"
			: b.kind === "sale"
			? "صرف لفاتورة بيع"
			: "استلام لفاتورة شراء"
		: actions[b.action];
	return [
		action,
		item ? title(item) : code,
		(b.count_before ? format(counted(b)) : first.qty) + " " + unitName(item, first.unit),
		b.stock && tradeLines(b).length > 1 && "وأصناف أخرى",
		b.stock?.warehouse || b.warehouse,
		b.target && "إلى " + b.target,
		trackingLabel(b.stock?.tracking?.[code] || b.tracking, item),
		b.reason,
	]
		.filter(Boolean)
		.join(" · ");
}

export function movements(b) {
	if (b.stock) return invoiceMovements(b);
	const qty = quantity(b),
		before = units(b.before);
	const after = b.action === "count" ? qty : b.action === "receipt" ? before + qty : before - qty;
	const rows = [{ item: b.item, warehouse: b.warehouse, before, after }];
	if (b.action === "transfer") {
		const target = units(b.target_before);
		rows.push({ item: b.item, warehouse: b.target, before: target, after: target + qty });
	}
	return rows;
}

// Keep acknowledged moves in the projection until the corresponding snapshot arrives.
// Never apply a count or an issue on top of a balance different from the one reviewed.
function projection({ data, queue }) {
	const result = new Map();
	for (const r of data.inventory.balances) {
		const exact = decimal.test(r.qty);
		const qty = exact ? units(r.qty) : 0n;
		result.set(key(r.item, r.warehouse), {
			confirmed: qty,
			qty,
			reserved: units(r.reserved || "0"),
			conflict: !exact,
		});
	}
	const get = (item, warehouse) => result.get(key(item, warehouse)) || { confirmed: 0n, qty: 0n };
	for (const q of queue) {
		if ((!q.body.stock && q.body.task !== "inventory") || q.included || q.resolved || q.hold) continue;
		const rows = movements(q.body);
		const conflict =
			q.review ||
			q.blocked ||
			rows.some((r) => {
				const current = get(r.item, r.warehouse);
				return current.conflict || current.qty !== r.before;
			});
		for (const r of rows) {
			const current = get(r.item, r.warehouse);
			result.set(
				key(r.item, r.warehouse),
				conflict ? { ...current, conflict } : { ...current, qty: r.after, pending: true }
			);
		}
	}
	return get;
}

// Reservation requests reduce availability without changing physical stock.
export function availableToReserve(state, code, warehouse, current = projection(state)(code, warehouse)) {
	if (!state.data.inventory) return 0n;

	if (current.conflict) return 0n;
	const active = state.queue.filter(
		(q) =>
			q.body.task === "order" &&
			!q.review &&
			!q.blocked &&
			!q.resolved &&
			!q.hold &&
			q.body.warehouse === warehouse
	);
	const reserved = new Set(active.filter((q) => q.body.reserve).map((q) => q.body.operation));
	let available = current.qty - (current.reserved || 0n);
	for (const { body: b, included } of active) {
		if (included) continue;
		const qty = units(b.lines.find((l) => l.code === code)?.qty || "0");
		if (b.reserve) available -= qty;
		else if (b.mode === "deliveryNote" && reserved.has(b.source)) available += qty;
	}
	return available > current.qty ? current.qty : available;
}

export function stockAlerts(state, item, warehouse, date, current = projection(state)(item.name, warehouse)) {
	if (current.conflict) return [];
	const alerts = [];
	const available = availableToReserve(state, item.name, warehouse, current);
	if (available < current.qty) alerts.push("المتاح بعد الحجز " + format(available));
	const threshold = item.reorder?.[warehouse];
	if (available <= 0n) alerts.push("نفد المخزون المتاح");
	else if (threshold && Object.hasOwn(item.reorder, warehouse) && available <= units(threshold))
		alerts.push("مخزون منخفض · حد إعادة الطلب " + format(units(threshold)));
	if (item.has_batch_no && current.qty > 0n) {
		const until = new Date(Date.parse(date) + 30 * 86400000).toISOString().slice(0, 10);
		const lots = new Map(
			item.batches.filter((r) => r.expiry && r.expiry <= until).map((r) => [r.batch, r])
		);
		const expiring = [...lots.values()]
			.filter((r) => units(countBefore(state, item, warehouse, r.batch).qty) > 0n)
			.sort((a, b) => a.expiry.localeCompare(b.expiry));
		for (const lot of expiring.slice(0, 3))
			alerts.push(
				(lot.label || lot.batch) +
					(lot.expiry < date ? " · انتهت الصلاحية " : " · تنتهي الصلاحية ") +
					lot.expiry
			);
		if (expiring.length > 3) alerts.push("دفعات أخرى: " + (expiring.length - 3));
	}
	return alerts;
}

// A tracked item created here starts at zero. Hold its moves behind its
// creation receipt and keep server-provided snapshot hashes intact.
export function stockCatalog({ data, queue }) {
	const stock = data.inventory;
	if (!stock) return stock;
	const added = [];
	const batches = new Map();
	for (const q of queue) {
		const b = q.body;
		if (q.included || q.resolved || q.review || q.blocked || q.hold) continue;
		if (b.task === "batch") {
			if (!batches.has(b.item)) batches.set(b.item, []);
			batches.get(b.item).push({
				batch: localBatch(q),
				label: b.label,
				warehouse: "",
				qty: "0",
				expiry: b.expiry,
			});
			continue;
		}
		if (b.task !== "master" || b.action !== "item" || !b.tracked) continue;
		const unit = data.masters?.item?.units.find((r) => r.name === b.unit);
		if (!unit) continue;
		const name = q.invoice || "محلي-" + b.operation;
		if (stock.items.some((i) => i.name === name)) continue;
		added.push({
			name,
			item_name: b.title,
			local: !q.invoice,
			code: b.code,
			stock_uom: b.unit,
			units: [{ unit: b.unit, label: unit.label, factor: "1", whole: unit.whole ?? true }],
			barcodes: b.barcode ? [{ barcode: b.barcode, unit: b.unit }] : [],
		});
	}
	if (!batches.size && !added.length) return stock;
	const items = [...added, ...stock.items].map((item) => {
		if (!item.has_batch_no || !batches.has(item.name)) return item;
		const known = new Set(item.batches.map((r) => r.batch));
		const fresh = batches.get(item.name).filter((r) => !known.has(r.batch));
		return { ...item, batches: [...fresh, ...item.batches] };
	});
	return { ...stock, items };
}

// Capture the reviewed bin quantities in the same transaction as the invoice.
// A receipt, transfer or earlier invoice on this device is already reflected here.
export function invoiceStock(state, kind, warehouse, lines, tracking = {}, returning = false, date) {
	const catalog = stockCatalog(state);
	const books = state.data.books;
	check(
		["sale", "purchase"].includes(kind) &&
			books?.can_read_ledger &&
			books.permissions[kind] &&
			(catalog?.can_invoice ?? catalog?.can_move),
		"تحقّق من صلاحيات الفاتورة وحركات المخزون."
	);
	check(catalog.warehouses.includes(warehouse), "اختر مستودعًا متاحًا.");
	check(Array.isArray(lines) && lines.length > 0 && lines.length <= 100, "راجع أصناف الفاتورة.");
	check(
		Number.isInteger(catalog.precision) && catalog.precision >= 0 && catalog.precision <= 6,
		"دقّة المخزون غير متاحة على هذا الجهاز."
	);
	const get = projection(state);
	const items = new Map(catalog.items.map((r) => [r.name, r]));
	const step = 10n ** BigInt(6 - catalog.precision);
	const before = new Map();
	const standard = new Map();
	const variance = new Map();
	for (const { code, unit, qty } of lines) {
		const item = items.get(code);
		const base = item?.units.find((r) => r.unit === item.stock_uom);
		check(
			base && unit === item.stock_uom && units(base.factor) === scale,
			"اختر صنفًا متاحًا في المخزون وأدخل الكمية بوحدة المخزون."
		);
		check(!before.has(code), "أدخل كل صنف مرة واحدة في الفاتورة.");
		check(
			typeof qty === "string" &&
				decimal.test(qty) &&
				units(qty) > 0n &&
				units(qty) % step === 0n &&
				(!base.whole || units(qty) % scale === 0n),
			"راجع الكمية ودقّة وحدة المخزون للصنف " + title(item)
		);
		const inward = kind === "purchase";
		const mode = returning ? kind + "_return" : inward ? "receipt" : "sale";
		checkTracking(
			state,
			item,
			warehouse,
			Object.hasOwn(tracking, code) ? tracking[code] : null,
			units(qty),
			mode,
			date
		);
		const current = get(code, warehouse);
		check(!current.conflict, "راجع حركات المخزون المعلّقة للصنف " + title(item));
		before.set(code, format(current.qty));
		if (item.standard_rate) standard.set(code, item.standard_rate);
		if (books.perpetual && kind === "purchase" && item.variance_account)
			variance.set(code, item.variance_account);
	}
	const stock = { warehouse, before: Object.fromEntries(before) };
	if (standard.size) stock.standard_rates = Object.fromEntries(standard);
	if (variance.size) stock.variance_accounts = Object.fromEntries(variance);
	if (Object.keys(tracking).length) {
		check(
			Object.values(tracking).reduce((n, r) => n + r.serials.length, 0) <= 500,
			"الحد الأقصى ٥٠٠ رقم تسلسلي للفاتورة."
		);
		stock.tracking = tracking;
	}
	if (books.perpetual) {
		const accounts = books.warehouse_accounts;
		check(
			accounts && Object.hasOwn(accounts, warehouse) && accounts[warehouse],
			"راجع حساب المخزون المرتبط بهذا المستودع ثم زامن البيانات."
		);
		if (kind === "purchase") stock.account = accounts[warehouse];
	}
	invoiceMovements({ stock, kind, lines, task: returning ? "return" : undefined });
	return stock;
}

export function verifyInvoiceStock(state, b) {
	if (!Object.hasOwn(b, "stock")) return;
	const rows = invoiceMovements(b);
	const expected = invoiceStock(
		state,
		b.kind || b.trade,
		b.stock.warehouse,
		tradeLines(b),
		b.stock.tracking,
		b.task === "return",
		b.date
	);
	check(
		expected.account === b.stock.account &&
			(!expected.account || b.lines.every((l) => l.account === state.data.books.defaults.expense)) &&
			rows.every(
				(r) =>
					units(expected.before[r.item]) === r.before &&
					expected.standard_rates?.[r.item] === b.stock.standard_rates?.[r.item] &&
					expected.variance_accounts?.[r.item] === b.stock.variance_accounts?.[r.item]
			),
		"تغيّر رصيد المخزون أو حساب المستودع. راجع الفاتورة من جديد."
	);
}

function allowed(stock) {
	if (!stock) return [];
	const options = [];
	if (stock.can_move) {
		if (stock.warehouses.length > 1) options.push("transfer");
		options.push("receipt", "issue");
	}
	if (stock.can_count) options.push("count");
	if (stock.can_batch) options.push("batch");
	return options;
}

function verify(state, b, today) {
	const { data } = state,
		stock = stockCatalog(state);
	if (b.task === "batch") {
		validateBatch(b);
		const item = stock?.items.find((r) => r.name === b.item);
		check(
			stock?.can_batch &&
				item?.has_batch_no &&
				data.user === b.actor &&
				data.company === b.company &&
				data.currency === b.currency,
			"راجع صلاحية إضافة دفعة لهذا الصنف."
		);
		check(
			b.date <= today() && (!item.has_expiry_date || b.expiry) && (!b.expiry || b.expiry >= today()),
			"راجع تاريخ الإنتاج وانتهاء الصلاحية."
		);
		check(
			!item.batches.some((r) => r.label.toLowerCase() === b.label.toLowerCase()),
			"رقم الدفعة مستخدم من قبل لهذا الصنف."
		);
		return;
	}
	validateInventory(b);
	check(
		allowed(stock).includes(b.action) &&
			b.date === today() &&
			data.currency === b.currency &&
			b.company === data.company &&
			b.actor === data.user,
		"تحقّق من التاريخ والصلاحيات والعملة."
	);
	const item = stock.items.find((r) => r.name === b.item);
	const unit = item?.units.find((r) => r.unit === b.unit);
	check(
		unit && units(unit.factor) === units(b.factor) && (b.action !== "count" || b.unit === item.stock_uom),
		"تغيّرت وحدة الصنف. أعد اختياره."
	);
	check(item.standard_rate === b.standard_rate, "تغيّرت التكلفة المعيارية. راجع الحركة.");
	const qty = quantity(b);
	check(!tracked(item) || b.unit === item.stock_uom, "اختر وحدة المخزون للصنف المتتبّع.");
	checkTracking(
		state,
		item,
		b.warehouse,
		b.tracking,
		b.count_before ? counted(b) : qty,
		b.action,
		b.date,
		b.count_before
	);
	check(
		!(unit.whole && units(b.qty) % scale) &&
			!(item.units.find((r) => r.unit === item.stock_uom)?.whole && qty % scale),
		"تتطلب هذه الوحدة عددًا صحيحًا."
	);
	const step = 10n ** BigInt(Math.max(0, 6 - (stock.precision ?? 6)));
	check(qty % step === 0n && units(b.qty) % step === 0n, "عدد المنازل العشرية أكبر من دقة المخزون.");
	const get = projection(state);
	for (const r of movements(b)) {
		const current = get(b.item, r.warehouse);
		check(!current.conflict, "راجع رصيد هذا الصنف في السجل والنظام قبل تسجيل حركة جديدة.");
		check(
			stock.warehouses.includes(r.warehouse) && r.before === current.qty,
			"تغيّر الرصيد. راجع الحركة من جديد."
		);
	}
}

function add(parent, tag, text = "") {
	const node = document.createElement(tag);
	node.textContent = text;
	parent.append(node);
	return node;
}
function field(parent, label, name, tag = "input") {
	const control = add(add(parent, "label", label), tag);
	control.name = name;
	control.autocomplete = "off";
	control.required = true;
	return control;
}
function show(field, visible) {
	field.disabled = field.parentNode.hidden = !visible;
}
function options(field, values, initial = "", prompt = "اختر") {
	const list = [new Option(prompt, "")];
	for (const value of values)
		list.push(Array.isArray(value) ? new Option(value[1], value[0]) : new Option(value, value));
	field.replaceChildren(...list);
	field.value = initial;
	if (field.selectedIndex < 0) field.value = "";
}

export function setupInventory({
	vault,
	el,
	row,
	today,
	number,
	notice,
	render,
	sync,
	expired,
	tab,
	currency = {},
}) {
	const panel = el("inventory");
	const link = document.querySelector('[data-tab="inventory"]');
	add(panel, "h2", "رصيد المخزون وحركاته");
	const info = add(panel, "p");
	const form = add(panel, "form");
	const warehouse = field(form, "المستودع", "warehouse", "select");
	const item = field(form, "الصنف", "item");
	item.placeholder = "الاسم أو الرمز أو الباركود";
	item.maxLength = 255;
	item.enterKeyHint = "search";
	attachScanner(item);

	const results = add(form, "div");
	results.setAttribute("aria-live", "polite");
	const action = field(form, "الحركة", "action", "select");
	const target = field(form, "إلى مستودع", "target", "select");
	const dest = add(form, "small");
	const unit = field(form, "الوحدة", "unit", "select");
	const conversion = add(form, "small");
	const qty = field(form, "الكمية", "qty");
	const rate = field(form, "التكلفة", "rate");
	for (const field of [qty, rate]) {
		field.inputMode = "decimal";
		field.maxLength = 19;
	}
	const tracking = trackingFields(form, () => vault.state, updateFields);
	const reason = field(form, "البيان", "reason");
	reason.maxLength = 240;
	const lotLabel = field(form, "رقم الدفعة", "batchLabel");
	lotLabel.maxLength = 140;
	const lotDate = field(form, "تاريخ الإنتاج", "batchDate");
	const expiry = field(form, "تاريخ انتهاء الصلاحية", "batchExpiry");
	lotDate.type = expiry.type = "date";
	reason.setAttribute("list", "inventoryReasons");
	const reasons = add(form, "datalist");
	reasons.id = "inventoryReasons";
	for (const text of ["تالف", "منتهي الصلاحية", "استخدام داخلي", "عينات مجانية", "كمية ترويجية مجانية"])
		reasons.append(new Option(text, text));
	const promo = add(form, "details");
	add(promo, "summary", "حساب كمية ترويجية مجانية");
	const inputs = ["الكمية المباعة", "لكل كمية", "الكمية المجانية"].map((label, i) => {
		const input = field(promo, label, "promo" + i);
		input.required = false;
		input.inputMode = "numeric";
		return input;
	});
	const calculate = add(promo, "button", "حساب كمية الصرف");
	calculate.type = "button";
	calculate.onclick = () => {
		const numbers = inputs.map((input) => number(input.value));
		if (!numbers.every((n) => /^[1-9]\d{0,8}$/.test(n))) {
			error.textContent = "أدخل أعدادًا صحيحة موجبة.";
			return;
		}
		const [sold, each, free] = numbers.map(BigInt);
		const amount = (sold / each) * free;
		if (!amount || amount > 999999999n) {
			error.textContent = "راجع كمية العرض.";
			return;
		}
		qty.value = String(amount);
		reason.value = "كمية ترويجية مجانية · " + free + " لكل " + each + " · المباع " + sold;
		qty.dispatchEvent(new Event("input", { bubbles: true }));
	};
	const warning = add(form, "p");
	const review = add(form, "button", "مراجعة الحركة");
	review.className = "primary";
	const preview = add(form, "div");
	preview.hidden = true;
	const details = add(preview, "div");
	const save = add(preview, "button", "تأكيد الحركة");
	save.type = "button";
	save.className = "primary";
	const error = add(form, "p");
	error.setAttribute("role", "alert");
	const recent = add(panel, "div");
	let get, selected, candidate, reviewedRule;
	const inventory = () => stockCatalog(vault.state);
	const label = () => unitName(selected, selected.stock_uom);
	const currencyName = () => currency[vault.state.data.currency] || vault.state.data.currency;

	function resetReview() {
		candidate = null;
		error.textContent = "";
		preview.hidden = true;
		review.hidden = action.disabled || !action.value;
	}

	function position(r, location) {
		const current = get(r.name, location);
		const uom = " " + unitName(r, r.stock_uom);
		if (current.conflict) return "الرصيد يحتاج إلى مراجعة";
		return (
			"الرصيد " +
			format(current.qty) +
			uom +
			(current.pending ? " · آخر رصيد مؤكد " + format(current.confirmed) + uom : "") +
			stockAlerts(vault.state, r, location, today(), current)
				.map((text) => " · " + text)
				.join("")
		);
	}

	function choose(r) {
		item.value = r.local ? r.code || r.barcode || r.item_name : r.name;
		item.dispatchEvent(new Event("input", { bubbles: true }));
		if (!action.disabled) action.focus();
	}

	function lookup() {
		const stock = inventory();
		const query = item.value.trim();
		const barcode = number(query);
		const exact = query
			? stock.items.filter(
					(r) =>
						r.name === query ||
						r.code === query ||
						r.item_name === query ||
						r.barcodes.some((b) => b.barcode === barcode)
			  )
			: [];
		const previous = selected;
		selected = exact.length === 1 ? exact[0] : null;
		results.replaceChildren();
		if (!warehouse.value) {
			results.textContent = "اختر المستودع لعرض الرصيد.";
			return;
		}
		if (exact.length > 1)
			add(results, "small", "تطابق البحث مع أكثر من صنف. استخدم رمزًا فريدًا أو باركودًا آخر.");
		const term = query.toLowerCase();
		const matches = selected
			? [selected]
			: stock.items.filter(
					(r) =>
						title(r).toLowerCase().includes(term) ||
						r.barcodes.some((b) => b.barcode.includes(barcode))
			  );
		if (!selected)
			matches.sort(
				(a, b) =>
					Number(get(b.name, warehouse.value).qty > 0n) -
					Number(get(a.name, warehouse.value).qty > 0n)
			);
		for (const r of matches.slice(0, 10)) {
			const entry = row(results, title(r), position(r, warehouse.value));
			const pick = add(entry, "button", selected ? "تغيير" : "اختيار");
			pick.type = "button";
			pick.dataset.inventoryPick = "";
			pick.onclick = () => {
				if (!selected) return choose(r);
				item.value = "";
				item.dispatchEvent(new Event("input", { bubbles: true }));
				item.focus();
			};
		}
		if (!matches.length) add(results, "small", "لم نجد هذا الصنف في النسخة المحلية.");
		if (matches.length > 10) add(results, "small", "تظهر أول ١٠ نتائج. اكتب لتضييق البحث.");
		if (translatedMasterRef(vault.state, previous?.name) !== selected?.name) {
			qty.value = rate.value = reason.value = "";
			lotLabel.value = lotDate.value = expiry.value = "";
		}
		const modes = allowed(stock);
		show(action, Boolean(selected && modes.length));
		if (!action.disabled && selected) {
			const barcodeUnit = selected.barcodes.find((r) => r.barcode === barcode)?.unit;
			const preferred =
				(translatedMasterRef(vault.state, previous?.name) === selected.name && unit.value) ||
				barcodeUnit ||
				selected.stock_uom;
			options(
				unit,
				selected.units
					.filter((r) => !tracked(selected) || r.unit === selected.stock_uom)
					.map((r) => [r.unit, r.label || r.unit]),
				tracked(selected) ? selected.stock_uom : preferred
			);
		}
	}
	function updateFields() {
		const location = warehouse.value;
		show(action, Boolean(selected && location && allowed(inventory()).length));
		const create = Array.from(action.options).find((o) => o.value === "batch");
		if (create) create.disabled = create.hidden = !selected?.has_batch_no;
		if (action.value === "batch" && !selected?.has_batch_no) action.value = "";
		const mode = !action.disabled && action.value;
		const count = mode === "count";
		const batch = mode === "batch";
		for (const control of [lotLabel, lotDate, expiry]) show(control, batch);
		if (batch) {
			lotDate.max = expiry.min = today();
			if (!lotDate.value) lotDate.value = today();
			expiry.required = Boolean(selected.has_expiry_date);
		}
		show(target, mode === "transfer");
		dest.textContent = !target.disabled && target.value ? position(selected, target.value) : "";
		tracking.show(selected, location, mode);
		const scope =
			count && selected.has_batch_no
				? units(countBefore(vault.state, selected, location, tracking.read().batch).qty)
				: mode && get(selected.name, location).qty;
		show(unit, mode && !count && !batch);
		show(qty, mode && !batch);
		show(rate, mode && needsRate(mode, scope));
		rate.readOnly = Boolean(selected?.standard_rate);
		if (rate.readOnly) rate.value = selected.standard_rate;
		show(reason, mode && !batch);
		reason.required = mode === "issue";
		promo.hidden = !reason.required;
		reason.placeholder = reason.required ? "سبب الصرف، مثل تالف أو منتهي الصلاحية" : "اختياري";
		conversion.textContent = warning.textContent = "";
		if (!mode || batch) return;
		const chosen = selected.units.find((r) => r.unit === unit.value);
		if (!count && chosen && chosen.unit !== selected.stock_uom)
			conversion.textContent =
				"كل " + (chosen.label || chosen.unit) + " = " + chosen.factor + " " + label();
		qty.parentNode.firstChild.textContent = count
			? "الكمية الفعلية بعد الجرد (" + label() + ")"
			: "الكمية";
		rate.parentNode.firstChild.textContent = "تكلفة الوحدة (" + label() + ") · " + currencyName();
		warning.textContent = count
			? selected.has_batch_no
				? "أدخل الكمية الفعلية للدفعة المختارة فقط."
				: "أدخل كامل الكمية الموجودة، لا الفرق."
			: "هذه حركة مخزون مستقلة. لا تسجّلها مرة أخرى في فاتورة تحدّث المخزون.";
	}
	function refresh() {
		const stock = inventory();
		link.hidden = !stock;
		if (!stock) {
			if (!panel.hidden) tab("history");
			return;
		}
		get = projection(vault.state);
		info.textContent =
			"تشمل الأرصدة حركات هذا الجهاز بانتظار الاعتماد، وقد تشمل كميات محجوزة." +
			(stock.limited ? " النسخة المحلية لا تشمل كل الأصناف أو المستودعات." : "");
		const list = stock.warehouses;
		options(warehouse, list, warehouse.value || (list.length === 1 ? list[0] : ""));
		options(
			target,
			list.filter((w) => w !== warehouse.value),
			target.value
		);
		options(
			action,
			allowed(stock).map((k) => [k, actions[k]]),
			action.value
		);
		lookup();
		updateFields();
		if (candidate) {
			try {
				verify(vault.state, candidate, today);
			} catch (err) {
				resetReview();
				error.textContent = err.message;
			}
		} else review.hidden = action.disabled || !action.value;
		recent.replaceChildren();
		const history = vault.state.queue
			.filter((q) => ["inventory", "batch"].includes(q.body.task) || q.body.stock)
			.slice(-5)
			.reverse();
		if (history.length) add(recent, "h2", "آخر الحركات على هذا الجهاز");
		for (const q of history) {
			const status = q.resolved
				? "عولجت يدويًا"
				: q.review || q.blocked
				? "راجع السجل"
				: q.hold
				? "بانتظار الموافقة"
				: q.invoice
				? "معتمدة"
				: "بانتظار المزامنة";
			row(
				recent,
				q.body.task === "batch" ? batchLabel(q.body) : inventoryLabel(q.body, stock),
				q.body.date + " · " + (q.invoice || q.body.operation.slice(0, 8)),
				status,
				q.hold ? "pending" : q.invoice ? "accepted" : q.review || q.blocked ? "review" : "pending"
			);
		}
	}
	function clear() {
		const current = warehouse.value;
		form.reset();
		warehouse.value = current;
		resetReview();
		refresh();
	}

	warehouse.onchange = () => {
		options(
			target,
			inventory().warehouses.filter((w) => w !== warehouse.value)
		);
		lookup();
		updateFields();
	};
	item.oninput = () => {
		unit.value = "";
		lookup();
		updateFields();
	};
	item.onkeydown = (event) => {
		if (event.key !== "Enter") return;
		event.preventDefault();
		if (selected && !action.disabled) action.focus();
		else if (!warehouse.value) warehouse.focus();
	};
	action.onchange = () => {
		qty.value = rate.value = reason.value = "";
		lotLabel.value = lotDate.value = expiry.value = "";
		updateFields();
	};
	unit.onchange = target.onchange = updateFields;
	form.oninput = form.onchange = resetReview;

	function readMovement(data) {
		if (action.value === "batch")
			return {
				task: "batch",
				operation: crypto.randomUUID(),
				actor: data.user,
				company: data.company,
				currency: data.currency,
				item: selected.name,
				label: lotLabel.value.trim(),
				date: lotDate.value,
				expiry: expiry.value,
			};
		const chosen = selected.units.find(
			(r) => r.unit === (action.value === "count" ? selected.stock_uom : unit.value)
		);
		check(chosen, "اختر الوحدة.");
		const b = {
			task: "inventory",
			action: action.value,
			operation: crypto.randomUUID(),
			actor: data.user,
			company: data.company,
			currency: data.currency,
			date: today(),
			recorded_time: new Intl.DateTimeFormat("en-GB", {
				timeZone: data.time_zone || "Asia/Aden",
				timeStyle: "medium",
				hourCycle: "h23",
			}).format(new Date()),
			item: selected.name,
			warehouse: warehouse.value,
			before: format(get(selected.name, warehouse.value).qty),
			unit: chosen.unit,
			factor: String(chosen.factor),
			qty: number(qty.value),
		};
		if (!target.disabled) {
			b.target = target.value;
			b.target_before = format(get(selected.name, target.value).qty);
		}
		if (tracked(selected)) {
			b.tracking = tracking.read();
			if (b.action === "count") {
				check(decimal.test(b.qty), "أدخل الكمية الفعلية بعد الجرد.");
				b.count_before = countBefore(vault.state, selected, b.warehouse, b.tracking.batch);
				b.qty = format(units(b.before) - units(b.count_before.qty) + units(b.qty));
			}
		}
		if (selected.standard_rate) b.standard_rate = selected.standard_rate;
		if (!rate.disabled) b.rate = number(rate.value);
		if (reason.required || reason.value.trim()) b.reason = reason.value.trim();
		return b;
	}
	function describe(b) {
		if (b.task === "batch") {
			add(details, "p", batchLabel(b));
			add(
				details,
				"p",
				"يمكن اختيار الدفعة على الجهاز فور تأكيدها. سجّل الكمية بحركة مخزون أو فاتورة."
			);
			return;
		}
		add(details, "p", inventoryLabel(b, inventory()));
		for (const r of movements(b)) {
			row(
				details,
				r.warehouse,
				"قبل الحركة " + format(r.before) + " " + label(),
				"بعد الحركة " + format(r.after) + " " + label()
			);
		}
		if (b.rate) add(details, "p", "تكلفة الوحدة " + withCurrency(b.rate, currencyName()));
		const estimate = estimatedMovement(vault.state, b, currency);
		if (estimate) add(details, "p", estimate);
		add(
			details,
			"p",
			ruleFor(b, vault.state.data)
				? "تُرسل الحركة للموافقة عند المزامنة. لا تُعتمد في المخزون حتى الموافقة عليها."
				: "يتغيّر الرصيد المحلي عند التأكيد. تُعتمد الحركة في النظام عند المزامنة بعد التحقّق من الرصيد والصلاحيات."
		);
	}
	form.onsubmit = (event) => {
		event.preventDefault();
		if (review.hidden || expired()) return;
		try {
			const { data } = vault.state;
			const b = readMovement(data);
			verify(vault.state, b, today);
			details.replaceChildren();
			add(details, "h2", "مراجعة الحركة");
			describe(b);
			error.textContent = "";
			candidate = b;
			reviewedRule = ruleFor(b, vault.state.data) ?? null;
			review.hidden = true;
			preview.hidden = false;
			details.scrollIntoView({ block: "nearest" });
		} catch (err) {
			error.textContent = err instanceof RangeError ? err.message : "راجع بيانات الحركة.";
		}
	};
	save.onclick = async () => {
		if (!candidate || form.inert || expired()) return;
		const body = candidate;
		form.inert = true;
		try {
			await vault.commit((s) => {
				verify(s, body, today);
				enqueue(s, body, "inventory", reviewedRule);
			}, true);
		} catch (err) {
			resetReview();
			error.textContent =
				err instanceof RangeError ? err.message : "تعذّر الحفظ على الجهاز. تحقّق من المساحة المتاحة.";
			return;
		} finally {
			form.inert = false;
		}
		clear();
		render();
		notice("حُفظت الحركة على الجهاز. تابع الاعتماد في السجل.");
		item.focus();
		sync();
	};
	return { render: refresh, clear };
}
