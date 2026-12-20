// Offline directory records share the encrypted outbox with their dependent documents.
const labels = { customer: "عميل", supplier: "مورّد", item: "صنف" };
const common = ["task", "action", "operation", "actor", "date", "company", "currency", "group", "title"];
const fields = {
	customer: ["type", "mobile", "territory"],
	supplier: ["type", "mobile"],
	item: ["code", "barcode", "unit", "tracked"],
};
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const prefix = "محلي-";
const temporary = (name) =>
	typeof name === "string" && name.startsWith(prefix) && uuid.test(name.slice(prefix.length));
const types = [
	{ name: "Individual", label: "فرد" },
	{ name: "Company", label: "شركة" },
	{ name: "Partnership", label: "شراكة" },
];

function check(ok, message = "راجع بيانات السجل الجديد.") {
	if (!ok) throw new RangeError(message);
}
function text(value) {
	return (
		typeof value === "string" &&
		value.trim() === value &&
		value.length <= 140 &&
		![...value].some((c) => c < " " || c === "<" || c === ">" || c.charCodeAt(0) === 127)
	);
}

export function validateMaster(body) {
	check(body?.task === "master" && Object.hasOwn(fields, body.action));
	const keys = [...common, ...fields[body.action]];
	check(Object.keys(body).length === keys.length && keys.every((k) => Object.hasOwn(body, k)));
	check(common.every((k) => body[k] && text(body[k])));
	check(uuid.test(body.operation) && /^\d{4}-\d{2}-\d{2}$/.test(body.date));
	if (body.action === "item") {
		check(text(body.code) && text(body.unit) && body.unit && typeof body.tracked === "boolean");
		check(
			typeof body.barcode === "string" && /^[A-Za-z0-9_.+/-]{0,140}$/.test(body.barcode),
			"راجع الباركود وأدخله دون مسافات."
		);
	} else {
		check(types.some((v) => v.name === body.type));
		check(
			typeof body.mobile === "string" && (!body.mobile || /^\+?[0-9]{6,15}$/.test(body.mobile)),
			"أدخل رقم جوال صحيحًا أو اتركه فارغًا."
		);
		if (body.action === "customer") check(text(body.territory));
	}
	return true;
}

export function masterLabel(body) {
	return ["إضافة " + labels[body.action], body.title, body.code, body.barcode].filter(Boolean).join(" · ");
}

// A recovered form may still point to a master accepted since its last edit.
export function translatedMasterRef({ data, queue }, value) {
	if (!temporary(value)) return value;
	const parent = queue.find(
		({ body }) =>
			body.task === "master" &&
			body.actor === data.user &&
			body.company === data.company &&
			body.currency === data.currency &&
			prefix + body.operation === value
	);
	return parent?.invoice || value;
}

export function masterName(state, value) {
	if (!temporary(value)) return value;
	const parent = state.queue.find((q) => q.body.task === "master" && prefix + q.body.operation === value);
	return parent ? parent.body.title + " (محلي)" : "سجل محلي غير متوفر";
}

// Never edit the server snapshot, whose version hash drives incremental downloads.
// Acknowledged rows remain selectable during the gap before the next successful download.
export function masterDirectory({ data, queue }) {
	const customers = [],
		suppliers = [],
		items = [];
	for (const q of queue) {
		const b = q.body;
		if (b.task !== "master" || q.review || q.resolved || q.included || !data.masters?.[b.action])
			continue;
		const name = q.invoice || prefix + b.operation;
		const record = { name, local: !q.invoice };
		if (b.action === "item") {
			const unit = data.masters.item.units.find((u) => u.name === b.unit);
			items.push({
				...record,
				item_name: b.title,
				stock_uom: b.unit,
				unit: unit?.label || b.unit,
				is_stock_item: b.tracked,
				barcode: b.barcode,
				code: b.code,
			});
		} else if (b.action === "customer") customers.push({ ...record, customer_name: b.title });
		else suppliers.push({ ...record, supplier_name: b.title });
	}
	const edits = new Map();
	const prices = new Map();
	for (const { body: b, review, resolved, included, blocked } of queue) {
		if (b.task !== "operation" || review || resolved || included || blocked) continue;
		const field = { customerEdit: "customer_name", supplierEdit: "supplier_name", itemEdit: "item_name" }[
			b.mode
		];
		if (field) edits.set(field + b.target, b.value);
		if (b.mode === "priceEdit") {
			const r = data.operations?.priceEdit?.find((p) => p.name === b.target);
			if (!r) continue;
			if (!prices.has(r.item)) prices.set(r.item, new Map());
			prices.get(r.item).set(r.name, { unit: r.unit, value: b.value });
		}
	}
	const merge = (local, remote = [], field) => {
		const selling = field === "item_name" && remote === data.items;
		if (edits.size || (selling && prices.size))
			remote = remote.map((r) => {
				const name = edits.get(field + r.name);
				const pending = selling && prices.get(r.name);
				if (!name && !pending) return r;
				const row = { ...r };
				if (name) row[field] = name;
				if (!pending) return row;
				if (r.prices?.length) {
					// Match the precise Item Price row, preserving other lists and customer prices.
					row.prices = r.prices.map((p) => {
						const edit = pending.get(p.name);
						if (!edit || edit.unit !== p.uom) return p;
						if (p.uom === r.stock_uom && p.default && !p.customer) row.reference = edit.value;
						return { ...p, rate: edit.value };
					});
				} else {
					// Older snapshots only carried the default stock-unit reference.
					for (const edit of pending.values())
						if (edit.unit === r.stock_uom) row.reference = edit.value;
				}
				return row;
			});
		if (!local.length) return remote;
		const known = new Set(remote.map((r) => r.name));
		return [...local.filter((r) => !known.has(r.name)), ...remote];
	};
	return {
		customers: merge(customers, data.customers, "customer_name"),
		suppliers: merge(suppliers, data.books?.suppliers, "supplier_name"),
		items: merge(items, data.items, "item_name"),
		buy_items: merge(items, data.books?.buy_items, "item_name"),
	};
}

// Resolve only typed fields of the same user's pending documents. Never match on display names.
function references(body, queue, visit) {
	if (body.task && !["return", "inventory", "order"].includes(body.task)) return;
	function match(row, key, type) {
		if (!temporary(row[key])) return;
		const operation = row[key].slice(prefix.length);
		const parent = queue.find(
			({ body: b }) =>
				b.operation === operation &&
				b.task === "master" &&
				b.action === type &&
				b.actor === body.actor &&
				b.company === body.company &&
				b.currency === (body.fx?.base_currency || body.currency)
		);
		visit(parent, row, key);
	}
	if (body.task === "inventory") return match(body, "item", "item");
	match(body, "customer", "customer");
	match(body, "supplier", "supplier");
	match(body, "party", (body.kind || body.trade) === "purchase" ? "supplier" : "customer");
	for (const row of body.lines || body.reversing || []) {
		match(row, "code", "item");
		match(row, "party", row.party_type === "Supplier" ? "supplier" : "customer");
	}
}
export function resolveMasterRefs(state, body) {
	references(body, state.queue, (parent, row, key) => {
		if (!parent?.invoice) return;
		if (key === "code" && body.stock?.before && Object.hasOwn(body.stock.before, row.code)) {
			body.stock.before = Object.fromEntries(
				Object.entries(body.stock.before).map(([name, value]) => [
					name === row.code ? parent.invoice : name,
					value,
				])
			);
		}
		row[key] = parent.invoice;
	});
}
export function masterDependency(body, queue) {
	let pending = null;
	references(body, queue, (parent) => {
		if (!parent || parent.invoice) pending = { review: true };
		else if (!pending || parent.review || parent.resolved) pending = parent;
	});
	return pending;
}

function verify(state, b) {
	validateMaster(b);
	const { data, queue } = state;
	const option = data.masters?.[b.action];
	check(
		b.actor === data.user &&
			b.company === data.company &&
			b.currency === data.currency &&
			option?.groups.some((g) => g.name === b.group),
		"تغيّرت المجموعات أو الصلاحيات. أعد اختيار المجموعة."
	);
	const same = (a, v) => a && v && a.toLowerCase() === v.toLowerCase();
	const duplicates = queue.filter(
		(q) => q.body.task === "master" && q.body.action === b.action && !q.resolved && !q.included
	);
	if (b.action === "item") {
		check(
			Boolean(b.code) !== option.auto_code && option.units.some((u) => u.name === b.unit),
			"راجع رمز الصنف ووحدة القياس."
		);
		const known = [...data.items, ...(data.books?.buy_items || []), ...(data.inventory?.items || [])];
		check(
			!duplicates.some(({ body: v }) => same(v.code, b.code) || same(v.barcode, b.barcode)) &&
				!known.some(
					(v) => same(v.name, b.code) || v.barcodes?.some((r) => same(r.barcode, b.barcode))
				),
			"رمز الصنف أو الباركود مستخدم من قبل. راجع الدليل."
		);
	} else {
		check(!b.mobile || data.masters.mobile, "راجع صلاحية إضافة جهة اتصال.");
		if (b.territory)
			check(
				option.territories.some((r) => r.name === b.territory),
				"أعد اختيار المنطقة."
			);
		const parties = b.action === "customer" ? data.customers : data.books?.suppliers || [];
		check(
			!duplicates.some(({ body: v }) => same(v.title, b.title)) &&
				!parties.some((v) => same(v.customer_name || v.supplier_name, b.title)),
			"الاسم مسجّل من قبل. راجع الدليل لتجنّب تكرار الطرف."
		);
	}
}

function add(parent, tag, text = "") {
	const node = document.createElement(tag);
	node.textContent = text;
	parent.append(node);
	return node;
}
function field(parent, name, label, options, required = true) {
	const input = add(add(parent, "label", label), options ? "select" : "input");
	input.name = name;
	input.required = required;
	input.autocomplete = "off";
	if (options) {
		input.add(new Option(required ? "اختر" : "دون تحديد", ""));
		for (const opt of options) input.add(new Option(opt.label, opt.name));
		if (required && options.length === 1) input.value = options[0].name;
	} else input.maxLength = 140;
	return input;
}

export function setupMasters({ vault, el, today, number, notice, render, sync, expired, tab }) {
	const panel = el("masters");
	add(panel, "h2", "إضافة إلى الدليل");
	const form = add(panel, "form");
	form.id = "masterForm";
	const action = field(form, "action", "نوع السجل", []);
	const options = add(form, "div");
	add(
		form,
		"p",
		"يمكنك استخدام السجل في الفواتير على هذا الجهاز. عند الاتصال، يراجع النظام السجل أولًا ثم يرسل الفواتير المرتبطة به."
	);
	const submit = add(form, "button", "حفظ على الجهاز");
	submit.className = "primary";
	const error = add(form, "p");
	error.setAttribute("role", "alert");
	let signature = "";
	function clear() {
		error.textContent = "";
		options.replaceChildren();
		const kind = action.value,
			source = vault.state.data.masters,
			settings = source?.[kind];
		if (!settings) return;
		field(options, "title", "اسم ال" + labels[kind]);
		field(options, "group", "المجموعة", settings.groups);
		if (kind === "item") {
			if (settings.auto_code) add(options, "small", "سيُحدّد النظام رمز الصنف عند المزامنة.");
			else field(options, "code", "رمز الصنف");
			field(options, "tracked", "نوع الصنف", [
				{ name: "yes", label: "صنف مخزني" },
				{ name: "no", label: "خدمة أو صنف غير مخزني" },
			]);
			field(options, "unit", "وحدة القياس", settings.units);
			field(options, "barcode", "الباركود (اختياري)", null, false).dir = "ltr";
		} else {
			field(options, "type", "نوع ال" + labels[kind], types);
			if (settings.territories?.length)
				field(options, "territory", "المنطقة (اختياري)", settings.territories, false);
			if (source.mobile) {
				const mobile = field(options, "mobile", "رقم الجوال (اختياري)", null, false);
				mobile.type = "tel";
				mobile.dir = "ltr";
				mobile.maxLength = 24;
			}
		}
	}
	action.onchange = clear;
	function refresh() {
		const source = vault.state.data.masters;
		const actions = Object.keys(labels).filter((k) => source?.[k]);
		document.querySelector('[data-tab="masters"]').hidden = !actions.length;
		if (!actions.length && !panel.hidden) tab("history");
		const next = JSON.stringify(source || {});
		if (next === signature) return;
		signature = next;
		const previous = new FormData(form);
		action.replaceChildren(...actions.map((v) => new Option(labels[v], v)));
		const restore = actions.includes(previous.get("action"));
		if (restore) action.value = previous.get("action");
		clear();
		if (restore)
			for (const [name, value] of previous) {
				const input = form.elements.namedItem(name);
				if (input) input.value = value;
			}
	}
	form.onsubmit = async (event) => {
		event.preventDefault();
		if (expired() || submit.disabled) return;
		const { data } = vault.state;
		const values = new FormData(form);
		const value = (k) => (values.get(k) || "").trim();
		const body = {
			task: "master",
			action: action.value,
			actor: data.user,
			company: data.company,
			currency: data.currency,
			date: today(),
			operation: crypto.randomUUID(),
			title: value("title"),
			group: value("group"),
		};
		if (body.action === "item")
			Object.assign(body, {
				code: value("code"),
				barcode: number(value("barcode")),
				tracked: value("tracked") === "yes",
				unit: value("unit"),
			});
		else {
			body.type = value("type");
			body.mobile = number(value("mobile")).replace(/[\s()-]/g, "");
			if (body.action === "customer") body.territory = value("territory");
		}
		error.textContent = "";
		submit.disabled = true;
		try {
			await vault.commit((state) => {
				verify(state, body);
				state.queue.push({ body, created: Date.now() });
				delete state.forms?.masters;
			}, true);
		} catch (err) {
			error.textContent =
				err instanceof RangeError
					? err.message
					: "تعذّر الحفظ. تأكّد من مساحة التخزين وأعد المحاولة.";
			return;
		} finally {
			submit.disabled = false;
		}
		clear();
		render();
		tab("history");
		notice("حُفظ السجل على الجهاز. تابع حالة المزامنة هنا.");
		sync();
	};
	return { render: refresh, clear };
}
