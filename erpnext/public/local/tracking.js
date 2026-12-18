import { money, tradeLines, units } from "./ledger.js";

const scale = 1000000n;
const lower = (s) => s.toLowerCase();
export function tracked(item) {
	return Boolean(item?.has_batch_no || item?.has_serial_no);
}
export function validateTracking(pick, qty) {
	if (
		!pick ||
		Object.keys(pick).length !== 2 ||
		typeof pick.batch !== "string" ||
		pick.batch.length > 140 ||
		!Array.isArray(pick.serials) ||
		(!pick.batch && !pick.serials.length)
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
		if (q.included || q.resolved || q.review || q.blocked) continue;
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
			: b.action === "receipt";
		const location = b.stock?.warehouse || b.warehouse;
		const amount = b.stock ? units(tradeLines(b).find((l) => l.code === item.name).qty) : units(b.qty);
		if (batch && pick.batch === batch) {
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
export function checkTracking(state, item, warehouse, pick, qty, mode, date) {
	if (!tracked(item) && !pick) return;
	if (
		!tracked(item) ||
		!pick ||
		mode === "count" ||
		Boolean(item.has_serial_no) !== Boolean(pick.serials?.length) ||
		Boolean(item.has_batch_no) !== Boolean(pick.batch)
	)
		throw new RangeError(
			mode === "count"
				? "استخدم جرد النظام للأصناف ذات الدفعات أو الأرقام التسلسلية."
				: "راجع بيانات التتبّع للصنف " + item.item_name
		);
	validateTracking(pick, qty);
	const { qty: available, serials } = position(state, item, warehouse, pick.batch);
	const receiving = mode === "receipt" || mode === "sale_return";
	if (pick.batch) {
		const batch = item.batches.find((r) => r.batch === pick.batch);
		if (!batch || (batch.expiry && batch.expiry < date && mode !== "issue"))
			throw new RangeError("الدفعة غير متاحة أو منتهية الصلاحية.");
		if (!receiving && qty > available) throw new RangeError("الكمية أكبر من رصيد الدفعة في المستودع.");
	}
	for (const num of pick.serials) {
		const r = serials.get(lower(num));
		if (
			receiving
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
export function trackingFields(parent, getState) {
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
					batch.add(new Option("اختر", ""));
					for (const [id, b] of new Map(item.batches.map((r) => [r.batch, r])))
						batch.add(new Option([b.label, b.expiry].filter(Boolean).join(" · "), id));
				}
				if (item.has_serial_no) {
					serial = add(add(container, "label", "الأرقام التسلسلية"), "input");
					serial.name = "serials";
					serial.dir = "ltr";
					serial.autocomplete = "off";
					serial.placeholder = "افصل بين الأرقام بفاصلة";
				}
				info = add(container, "small");
			}
		}
		container.hidden = !code || !warehouse || !mode || mode === "count";
		for (const field of [serial, batch].filter(Boolean)) {
			field.disabled = container.hidden;
			field.required = !container.hidden;
		}
		if (container.hidden) return;
		function refresh() {
			const id = batch?.value || "";
			const { qty, serials } = position(getState(), item, warehouse, id);
			const options = [...serials.values()]
				.filter((r) => r.warehouse === warehouse && (r.batch || "") === id)
				.map((r) => r.serial);
			info.textContent = [
				id && "رصيد الدفعة " + money(qty).replace(/\.?0+$/, ""),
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
		if (batch) batch.onchange = refresh;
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
