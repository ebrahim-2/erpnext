import { money, tradeLines, units } from "./ledger.js";

const scale = 1000000n;
const lower = (s) => s.toLowerCase();

const batchPrefix = "دفعة-";
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const validDate = (v) =>
	/^\d{4}-\d\d-\d\d$/.test(v) &&
	Number.isFinite(Date.parse(v)) &&
	new Date(v).toISOString().slice(0, 10) === v;
const format = (n) => money(n).replace(/\.?0+$/, "");

export function validateBatch(b) {
	const keys = ["actor", "operation", "company", "currency", "item", "label", "date"];
	if (
		b?.task !== "batch" ||
		Object.keys(b).length !== keys.length + 2 ||
		!keys.every((k) => typeof b[k] === "string" && b[k].trim() && b[k].length <= 255) ||
		!uuid.test(b.operation) ||
		!/^[A-Z]{3}$/.test(b.currency) ||
		b.label.trim() !== b.label ||
		b.label.length > 140 ||
		/[<>\x00-\x1f\x7f]/.test(b.label) ||
		typeof b.expiry !== "string" ||
		!validDate(b.date) ||
		(b.expiry && (!validDate(b.expiry) || b.expiry < b.date))
	)
		throw new RangeError("راجع رقم الدفعة وتاريخ الإنتاج وانتهاء الصلاحية.");
	return true;
}
export function batchLabel(b) {
	return ["إنشاء دفعة", b.item, b.label, "تاريخ الإنتاج " + b.date, b.expiry && "تنتهي في " + b.expiry]
		.filter(Boolean)
		.join(" · ");
}
export function localBatch(q) {
	return q.invoice || batchPrefix + q.body.operation;
}

function parentBatch(ref, queue, actor, company, item) {
	return queue.find(
		({ body: b }) =>
			b.task === "batch" &&
			b.actor === actor &&
			b.company === company &&
			(!item || b.item === item) &&
			batchPrefix + b.operation === ref
	);
}
export function translatedBatchRef({ data, queue }, value) {
	if (!value?.startsWith(batchPrefix)) return value;
	return parentBatch(value, queue, data.user, data.company)?.invoice || value;
}
function references(b, queue, visit) {
	const picks =
		b.task === "inventory" && b.tracking
			? [[b.item, b.tracking]]
			: Object.entries(b.stock?.tracking || {});
	for (const [item, pick] of picks) {
		if (!pick.batch.startsWith(batchPrefix) || !uuid.test(pick.batch.slice(batchPrefix.length))) continue;
		visit(parentBatch(pick.batch, queue, b.actor, b.company, item), pick);
	}
}
export function resolveBatchRefs(state, body) {
	references(body, state.queue, (parent, pick) => {
		if (parent?.invoice) pick.batch = parent.invoice;
	});
}
export function batchDependency(body, queue) {
	let missing = null;
	references(body, queue, (parent) => {
		if (!parent || parent.invoice) missing = { review: true };
		else if (!missing || parent.blocked || parent.review || parent.resolved) missing = parent;
	});
	return missing;
}

// Single-line inputs otherwise concatenate serials pasted from a spreadsheet.
export function acceptSerialList(input) {
	input.addEventListener("paste", (event) => {
		const raw = event.clipboardData?.getData("text/plain");
		if (!raw || !/[\r\n\t]/.test(raw)) return;
		event.preventDefault();
		input.setRangeText(
			raw.trim().replace(/[\r\n\t]+/g, ","),
			input.selectionStart,
			input.selectionEnd,
			"end"
		);
		input.dispatchEvent(new Event("input", { bubbles: true }));
	});
}

export function tracked(item) {
	return Boolean(item?.has_batch_no || item?.has_serial_no);
}
export function validateTracking(pick, qty, count = false) {
	if (
		!pick ||
		Object.keys(pick).length !== 2 ||
		typeof pick.batch !== "string" ||
		pick.batch.length > 140 ||
		!Array.isArray(pick.serials) ||
		(!pick.batch && !pick.serials.length && !(count && qty === 0n))
	)
		throw new RangeError("اختر الدفعة أو أدخل الأرقام التسلسلية.");
	const numbers = pick.serials;
	if (numbers.length && (BigInt(numbers.length) * scale !== qty || numbers.length > 500))
		throw new RangeError("أدخل رقمًا تسلسليًا لكل وحدة، حتى ٥٠٠ وحدة.");
	if (
		numbers.some(
			(s) =>
				typeof s !== "string" ||
				!s ||
				s !== s.trim() ||
				s.length > 140 ||
				/[<>,،\x00-\x1f\x7f]/.test(s)
		) ||
		new Set(numbers.map(lower)).size !== numbers.length
	)
		throw new RangeError("تحقّق من الأرقام التسلسلية واحذف المكرّر.");
}

// Project batch balances and serial locations across receipts, transfers,
// invoices and notes that have not yet reached the current snapshot.
function position(state, item, warehouse, batch) {
	const serials = new Map((item.serials || []).map((r) => [lower(r.serial), r]));
	let qty = units(item.batches?.find((b) => b.batch === batch && b.warehouse === warehouse)?.qty || "0");
	for (const q of state.queue) {
		if (q.included || q.resolved || q.hold || q.review || q.blocked) continue;
		const b = q.body;
		const pick =
			b.stock?.tracking && Object.hasOwn(b.stock.tracking, item.name)
				? b.stock.tracking[item.name]
				: b.task === "inventory" && b.item === item.name
				? b.tracking
				: null;
		if (!pick) continue;
		const inward = b.stock
			? ((b.kind || b.trade) === "purchase") !== (b.task === "return")
			: ["receipt", "count"].includes(b.action);
		const location = b.stock?.warehouse || b.warehouse;
		const amount = b.stock ? units(tradeLines(b).find((l) => l.code === item.name).qty) : units(b.qty);
		if (b.count_before) {
			for (const serial of b.count_before.serials)
				serials.set(lower(serial), { serial, warehouse: "", batch: pick.batch });
		}
		if (batch && pick.batch === batch) {
			if (location === warehouse && b.count_before) qty -= units(b.before);
			if (location === warehouse) qty += inward ? amount : -amount;
			if (b.target === warehouse) qty += amount;
		}
		for (const serial of pick.serials)
			serials.set(lower(serial), {
				serial,
				warehouse: inward ? location : b.target || "",
				batch: pick.batch,
			});
	}
	return { qty, serials };
}
export function countBefore(state, item, warehouse, batch) {
	const { qty, serials } = position(state, item, warehouse, batch);
	const active = [...serials.values()]
		.filter((r) => r.warehouse === warehouse && (r.batch || "") === batch)
		.map((r) => r.serial)
		.sort();
	return { qty: format(batch ? qty : BigInt(active.length) * scale), serials: active };
}
export function counted(b) {
	return units(b.qty) - units(b.before) + units(b.count_before.qty);
}
export function validateCount(b) {
	const prior = b.count_before;
	if (
		!prior ||
		Object.keys(prior).length !== 2 ||
		typeof prior.qty !== "string" ||
		!/^\d{1,12}(?:\.\d{1,6})?$/.test(prior.qty) ||
		units(prior.qty) > units(b.before) ||
		counted(b) < 0n ||
		(!b.tracking.batch && units(prior.qty) !== units(b.before))
	)
		throw new RangeError("راجع كمية الدفعة ورصيد المستودع.");
	validateTracking(b.tracking, counted(b), true);
	validateTracking({ batch: b.tracking.batch, serials: prior.serials }, units(prior.qty), true);
	const old = new Set(prior.serials.map(lower));
	if (
		units(b.before) === units(b.qty) &&
		old.size === b.tracking.serials.length &&
		b.tracking.serials.every((s) => old.has(lower(s)))
	)
		throw new RangeError("الكمية والأرقام مطابقة للرصيد. لا حاجة للتسوية.");
}
export function checkTracking(state, item, warehouse, pick, qty, mode, date, prior) {
	const count = mode === "count";
	if (!tracked(item) && !pick) return;
	if (
		!tracked(item) ||
		!pick ||
		(count && !prior) ||
		Boolean(item.has_serial_no && qty) !== Boolean(pick.serials?.length) ||
		Boolean(item.has_batch_no) !== Boolean(pick.batch)
	)
		throw new RangeError("راجع بيانات التتبّع للصنف " + item.item_name);
	validateTracking(pick, qty, count);
	if (count) {
		const expected = countBefore(state, item, warehouse, pick.batch);
		if (
			units(expected.qty) !== units(prior.qty) ||
			(item.has_serial_no && BigInt(expected.serials.length) * scale !== units(expected.qty)) ||
			JSON.stringify(expected.serials) !== JSON.stringify(prior.serials)
		)
			throw new RangeError("تغيّر رصيد الدفعة أو الأرقام التسلسلية. حدّث البيانات وراجع الجرد.");
	}
	const { qty: available, serials } = position(state, item, warehouse, pick.batch);
	const receiving = mode === "receipt" || mode === "sale_return";
	if (pick.batch) {
		const batch = item.batches.find((r) => r.batch === pick.batch);
		if (!batch || (batch.expiry && batch.expiry < date && mode !== "issue"))
			throw new RangeError("الدفعة غير متاحة أو منتهية الصلاحية.");
		if (!receiving && !count && qty > available)
			throw new RangeError("الكمية أكبر من رصيد الدفعة في المستودع.");
	}
	for (const num of pick.serials) {
		const r = serials.get(lower(num));
		if (
			count
				? r && (r.warehouse !== warehouse || (r.batch || "") !== pick.batch)
				: receiving
				? mode === "receipt"
					? r
					: r?.warehouse
				: !r || r.warehouse !== warehouse || (r.batch || "") !== pick.batch
		)
			throw new RangeError("راجع الرقم التسلسلي وموقعه في المستودع · " + num);
	}
}

function add(parent, tag, text = "") {
	const node = document.createElement(tag);
	node.textContent = text;
	parent.append(node);
	return node;
}
// Stable field names allow the encrypted draft to reconstruct each invoice line.
export function trackingFields(parent, getState, onBatchChange) {
	const container = add(parent, "div");
	let batch, serial, info, current;
	function show(item, warehouse, mode) {
		const code = tracked(item) ? item.name : null;
		if (code !== current) {
			current = code;
			container.replaceChildren();
			batch = serial = info = null;
			if (code) {
				if (item.has_batch_no) {
					batch = add(add(container, "label", "الدفعة"), "select");
					batch.name = "batch";
				}
				if (item.has_serial_no) {
					serial = add(add(container, "label", "الأرقام التسلسلية"), "input");
					serial.name = "serials";
					acceptSerialList(serial);
					serial.dir = "ltr";
					serial.autocomplete = "off";
					serial.placeholder = "افصل بين الأرقام بفاصلة";
				}
				info = add(container, "small");
			}
		}
		if (batch) {
			const selected = translatedBatchRef(getState(), batch.value);
			const list = [new Option("اختر", "")];
			for (const [id, b] of new Map(item.batches.map((r) => [r.batch, r])))
				list.push(new Option([b.label, b.expiry].filter(Boolean).join(" · "), id));
			batch.replaceChildren(...list);
			batch.value = selected;
			if (batch.selectedIndex < 0) batch.value = "";
		}
		container.hidden = !code || !warehouse || !mode || mode === "batch";
		for (const field of [serial, batch].filter(Boolean)) {
			field.disabled = container.hidden;
			field.required = !container.hidden && (field !== serial || mode !== "count");
		}
		if (container.hidden) return;
		function refresh() {
			const id = batch?.value || "";
			const { qty, serials } = position(getState(), item, warehouse, id);
			const options = [...serials.values()]
				.filter((r) => r.warehouse === warehouse && (r.batch || "") === id)
				.map((r) => r.serial);
			info.textContent = [
				id && "رصيد الدفعة " + format(qty),
				serial &&
					mode === "count" &&
					"أدخل جميع الأرقام الموجودة بعد الجرد. اتركها فارغة إذا كانت الكمية صفرًا.",
				serial &&
					(mode === "receipt"
						? "أدخل أرقامًا جديدة لكل وحدة."
						: options.length
						? "الأرقام المتاحة · " +
						  options.slice(0, 25).join("، ") +
						  (options.length > 25 ? " …" : "")
						: "لا توجد أرقام متاحة لهذا الاختيار."),
			]
				.filter(Boolean)
				.join(" · ");
		}
		if (batch) batch.onchange = onBatchChange || refresh;
		refresh();
	}
	function read() {
		if (container.hidden) return;
		return {
			batch: batch?.value || "",
			serials: serial?.value.trim() ? serial.value.split(/[,،\n]/).map((n) => n.trim()) : [],
		};
	}
	return { show, read };
}

export function trackingLabel(pick, item) {
	if (!pick) return "";
	const label = item?.batches?.find((r) => r.batch === pick.batch)?.label;
	return [label && "الدفعة " + label, pick.serials.length && "الأرقام التسلسلية " + pick.serials.join("، ")]
		.filter(Boolean)
		.join(" · ");
}
