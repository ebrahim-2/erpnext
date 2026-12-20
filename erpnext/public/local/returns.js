import { cashboxes, cashInputs, verifyCash } from "./pos.js";
import { ruleFor } from "./approval.js";
import { isReceiptPhoto } from "./operations.js";
import { estimatedMovement } from "./valuation.js";
import {
	enqueue,
	money,
	units,
	validate,
	withCurrency,
	tradeAmount,
	tradeLines,
	controlAmount,
	converted,
} from "./ledger.js";
import { masterDirectory, masterName } from "./masters.js";
import { invoiceStock, stockCatalog } from "./inventory.js";
import { acceptSerialList, trackingLabel } from "./tracking.js";

const fields = [
	"task",
	"actor",
	"operation",
	"date",
	"currency",
	"company",
	"source",
	"trade",
	"total",
	"party",
	"control",
	"lines",
];
const lineFields = ["code", "unit", "qty", "rate", "account"];
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const short = (n) => money(n).replace(/\.?0+$/, "");
function exact(row, keys) {
	return (
		row &&
		Object.keys(row).length === keys.length &&
		keys.every((k) => Object.hasOwn(row, k) && (k === "lines" || typeof row[k] === "string"))
	);
}
export function validateReturn(body, precision = 6) {
	const common = { ...body };
	for (const key of ["cash", "stock", "fx", "quantities", "adjustment", "workflow"]) delete common[key];
	if (
		!exact(common, fields) ||
		body.task !== "return" ||
		!["sale", "purchase"].includes(body.trade) ||
		!uuid.test(body.source) ||
		body.operation === body.source ||
		!/^\d{4}-\d\d-\d\d$/.test(body.date) ||
		!Number.isFinite(Date.parse(body.date)) ||
		new Date(body.date).toISOString().slice(0, 10) !== body.date ||
		!/^[A-Z]{3}$/.test(body.currency) ||
		!Array.isArray(body.lines) ||
		body.lines.length > 100 ||
		!body.lines.every((r) => exact(r, lineFields))
	)
		throw new RangeError("راجع بيانات المرتجع والفاتورة الأصلية.");
	return validate({ ...body, kind: body.trade }, precision);
}

// Keep per-line and per-serial limits even after earlier notes reach the server.
// The confirmed balance already includes those notes and any cash settlements.
export function returnAvailability(q, { data, queue }, date) {
	if (!q || q.review || q.blocked || q.resolved) return;
	const b = q.body,
		books = data.books;
	if (
		q.hold ||
		b.original ||
		!["sale", "purchase"].includes(b.kind) ||
		!books?.can_read_ledger ||
		!books.permissions[b.kind] ||
		(b.stock && !(data.inventory?.can_invoice ?? data.inventory?.can_move)) ||
		b.actor !== data.user ||
		b.company !== data.company ||
		(b.fx?.base_currency || b.currency) !== books.currency ||
		date < b.date ||
		!books.from_date ||
		date < books.from_date ||
		date > books.to_date ||
		books.closed.some((c) => c.kind === b.kind && date >= c.from_date && date <= c.to_date)
	)
		return;
	const sale = b.kind === "sale";
	let balance = controlAmount(b);
	const payments = queue.filter(
		(r) =>
			!r.resolved &&
			!r.hold &&
			!r.blocked &&
			!r.review &&
			r.body.kind === "collection" &&
			!r.body.original &&
			(r.body.source === b.operation || (q.invoice && r.body.against === q.invoice)) &&
			!queue.some((rev) => !rev.resolved && rev.body.original === r.body.operation)
	);
	const paid =
		sale && !b.fx && (b.cash || payments.reduce((n, r) => n + units(r.body.amount), 0n) === balance);
	if (paid && !cashboxes({ data }).length) return;
	const refund = paid ? b.cash?.account || books.defaults.cash || cashboxes({ data })[0].name : null;
	if (q.included && !refund) {
		if (!q.invoice) return;
		const due = (data.open_invoices || (sale ? data.collections?.due : data.payables))?.find(
			(r) =>
				r.name === q.invoice &&
				(sale ? r.customer : r.supplier) === b.party &&
				(sale ? r.debit_to : r.credit_to) === b.control
		);
		if (
			!due ||
			due.currency !== b.currency ||
			(due.party_account_currency || due.currency) !== (b.fx?.account_currency || b.currency)
		)
			return;
		balance = units(due.outstanding_amount);
	}
	const remaining = b.lines.map((l) => units(l.qty));
	const used = new Set();
	for (const r of queue) {
		const note = r.body;
		if (r.resolved || note.task === "schedule" || isReceiptPhoto(note)) continue;
		if (note.original === b.operation) return;
		if (
			note.source !== b.operation &&
			!(
				q.invoice &&
				note.against === q.invoice &&
				(sale ? note.kind !== "payment" : note.kind === "payment")
			)
		)
			continue;
		if (!note.kind && !note.task) {
			if (r.invoice) continue;
			return;
		}
		if (r.hold || r.review || r.blocked) return;
		if (note.task === "return") {
			note.lines.forEach((l, i) => {
				remaining[i] -= units(note.quantities?.[i] ?? l.qty);
			});
			for (const pick of Object.values(note.stock?.tracking || {}))
				for (const s of pick.serials) used.add(s.toLowerCase());
			if (refund || !r.included) balance -= controlAmount(note);
		} else if (!refund && !r.included) balance -= units(note.amount);
	}
	if (balance <= 0n || !remaining.some((n) => n > 0n)) return;
	return {
		balance,
		remaining,
		used,
		refund,
		full: balance === controlAmount(b) && remaining.every((n, i) => n === units(b.lines[i].qty)),
	};
}

export function returnPayload(state, q, date, operation, selection, cash) {
	const limit = returnAvailability(q, state, date);
	if (!limit || Boolean(limit.refund) !== Boolean(cash) || (!selection && !limit.full))
		throw new RangeError("تغيّرت الفاتورة أو رصيدها. راجع السجل وأعد المحاولة.");
	const b = q.body;
	const body = {
		task: "return",
		actor: b.actor,
		operation,
		date,
		currency: b.currency,
		company: b.company,
		source: b.operation,
		trade: b.kind,
		total: b.total,
		party: b.party,
		control: b.control,
		// Return the stock units that were actually invoiced, even if the
		// packaging has since changed or the customer returns just one unit.
		lines: b.lines.map((line) => Object.fromEntries(lineFields.map((k) => [k, line[k]]))),
	};
	if (cash) {
		body.cash = cash;
		verifyCash(state, body);
	}
	if (b.adjustment) body.adjustment = structuredClone(b.adjustment);
	if (b.fx) body.fx = structuredClone(b.fx);
	if (selection) body.quantities = selection.map((r) => r.qty);
	const lines = tradeLines(body);
	if (controlAmount(body) > limit.balance)
		throw new RangeError("قيمة المرتجع أكبر من الرصيد المستحق للفاتورة.");
	const picks = new Map();
	b.lines.forEach((line, i) => {
		const qty = units(body.quantities?.[i] ?? line.qty);
		if (qty > limit.remaining[i]) throw new RangeError("الكمية أكبر من المتبقي من الصنف.");
		const pick = b.stock?.tracking?.[line.code];
		if (!pick || !qty) return;
		const serials = selection ? selection[i].serials : pick.serials;
		if (serials.some((s) => !pick.serials.includes(s) || limit.used.has(s.toLowerCase())))
			throw new RangeError("اختر رقمًا تسلسليًا من الفاتورة لم يسبق إرجاعه.");
		picks.set(line.code, { batch: pick.batch, serials });
	});
	if (b.stock) {
		body.stock = invoiceStock(
			state,
			b.kind,
			b.stock.warehouse,
			lines,
			Object.fromEntries(picks),
			true,
			date
		);
		if (b.stock.account !== body.stock.account)
			throw new RangeError("تغيّر حساب المستودع. راجع الفاتورة.");
	}
	validateReturn(body, state.data.books.precision);
	const accounts = new Set(
		[...state.data.books.accounts, ...(state.data.fx?.accounts || [])].map((a) => a.name)
	);
	if (!accounts.has(b.control) || lines.some((l) => !accounts.has(l.account)))
		throw new RangeError("راجع حسابات الفاتورة وصلاحياتك قبل تسجيل المرتجع.");
	return body;
}
function add(parent, tag, text = "") {
	const node = document.createElement(tag);
	node.textContent = text;
	parent.append(node);
	return node;
}

export function setupReturns({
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
	currency,
}) {
	const dialog = add(el("workspace"), "dialog");
	dialog.id = "confirmReturn";
	const title = add(dialog, "h2");
	title.id = "returnTitle";
	title.tabIndex = -1;
	dialog.setAttribute("aria-labelledby", title.id);
	const details = add(dialog, "div");
	const total = add(dialog, "strong");
	total.setAttribute("aria-live", "polite");
	const explanation = add(dialog, "p");
	const standard =
		"تُخصم قيمة المرتجع من رصيد الفاتورة دون دفعة نقدية. يُحفظ المرتجع على الجهاز ويُعتمد بعد التحقّق عند المزامنة.";
	const error = add(dialog, "p");
	error.id = "returnError";
	error.setAttribute("role", "alert");
	const save = add(dialog, "button", "تأكيد المرتجع");
	save.type = "button";
	save.className = "primary";
	save.id = "saveReturn";
	const back = add(dialog, "button", "رجوع");
	back.type = "button";
	back.id = "backFromReturn";
	back.onclick = () => dialog.close();
	dialog.oncancel = (e) => {
		if (back.disabled) e.preventDefault();
	};
	let candidate;
	dialog.onclose = () => {
		candidate = null;
		details.replaceChildren();
	};
	function preview(q, partial) {
		if (expired()) return;
		const b = q.body,
			sale = b.kind === "sale";
		const limit = returnAvailability(q, vault.state, today());
		if (!limit) return;
		const directory = masterDirectory(vault.state);
		const items = sale ? directory.items : directory.buy_items;
		const catalog = stockCatalog(vault.state);
		const precision = vault.state.data.books.precision;
		const display = (n, code = b.currency) => withCurrency(money(n, precision), currency[code] || code);
		title.textContent = (sale ? "مرتجع مبيعات" : "مرتجع مشتريات") + (partial ? " جزئي" : " كامل");
		details.replaceChildren();
		add(details, "p", b.company + " · تاريخ الإرجاع " + today());
		row(
			details,
			masterName(vault.state, b.party),
			"الفاتورة " + (q.invoice || "المحلية " + b.operation.slice(0, 8)) + " · " + b.date,
			"المتبقي " + display(limit.balance, b.fx?.account_currency || b.currency)
		);
		if (b.stock) add(details, "p", (sale ? "استلام في " : "صرف من ") + b.stock.warehouse);
		const fields = b.lines.map((line, i) => {
			const item = items.find((r) => r.name === line.code);
			const tracked = catalog?.items.find((r) => r.name === line.code);
			const unit = item?.unit || tracked?.units.find((u) => u.unit === line.unit)?.label || line.unit;
			const label = item?.item_name || masterName(vault.state, line.code);
			const pick = b.stock?.tracking?.[line.code];
			const left = short(limit.remaining[i]);
			row(details, label, "متاح للإرجاع " + left + " " + unit, display(units(line.rate)));
			if (pick)
				add(
					details,
					"small",
					trackingLabel(
						{ ...pick, serials: pick.serials.filter((s) => !limit.used.has(s.toLowerCase())) },
						tracked
					)
				);
			if (!partial || !limit.remaining[i]) return {};
			const qty = add(add(details, "label", "كمية الإرجاع · " + label), "input");
			qty.inputMode = "decimal";
			qty.maxLength = 16;
			qty.name = "returnQty";
			qty.value = "0";
			let serials;
			if (pick?.serials.length) {
				serials = add(add(details, "label", "الأرقام التسلسلية المرتجعة"), "input");
				serials.name = "returnSerials";
				acceptSerialList(serials);
				serials.dir = "ltr";
			}
			return { qty, serials };
		});
		const operation = crypto.randomUUID();
		explanation.textContent = limit.refund
			? "ستُرد قيمة المرتجع نقدًا ويُحفظ سند الصرف مع المرتجع عند المزامنة."
			: standard;
		function field(parent, label, name, items, initial) {
			const el = add(add(parent, "label", label), items ? "select" : "input");
			el.name = name;
			if (items) for (const a of items) el.add(new Option(a.name, a.name));
			el.value = initial || "";
			return el;
		}
		const readRefund = limit.refund
			? cashInputs(details, vault, field, number, true, limit.refund)
			: null;
		function review() {
			const selection = partial
				? fields.map((f) => ({
						qty: number(f.qty?.value || "0"),
						serials: f.serials?.value.trim()
							? f.serials.value.split(/[,،]/).map((s) => s.trim())
							: [],
				  }))
				: null;
			candidate = null;
			total.textContent = error.textContent = "";
			try {
				const body = returnPayload(vault.state, q, today(), operation, selection, readRefund?.());
				const amount = tradeAmount(body);
				total.textContent =
					"قيمة المرتجع " +
					display(amount) +
					(b.fx ? " · " + display(converted(amount, b.fx), b.fx.base_currency) : "");
				const reviewedRule = ruleFor(body, vault.state.data) ?? null;
				if (body.stock) {
					const estimate = estimatedMovement(vault.state, body, currency);
					if (estimate) total.textContent += " · " + estimate;
				}
				if (reviewedRule) total.textContent += " · بانتظار الموافقة قبل تعديل الأرصدة";
				candidate = { body, selection, reviewedRule };
			} catch (err) {
				error.textContent = err instanceof RangeError ? err.message : "راجع بيانات المرتجع.";
			}
			save.disabled = !candidate;
		}
		details.oninput = review;
		review();
		dialog.showModal();
		title.focus();
		dialog.scrollTop = 0;
	}
	save.onclick = async () => {
		if (save.disabled || !candidate || expired()) return;
		const { body, selection, reviewedRule } = candidate;
		details.inert = back.disabled = save.disabled = true;
		try {
			await vault.commit((s) => {
				const q = s.queue.find((r) => r.body.operation === body.source);
				const fresh = returnPayload(s, q, today(), body.operation, selection, body.cash);
				if (JSON.stringify(fresh) !== JSON.stringify(body))
					throw new RangeError("تغيّرت بيانات الفاتورة أو المخزون. راجع المرتجع.");
				enqueue(s, body, null, reviewedRule);
			}, true);
		} catch (err) {
			error.textContent =
				err instanceof RangeError ? err.message : "تعذّر حفظ المرتجع. تحقّق من المساحة المتاحة.";
			return;
		} finally {
			details.inert = back.disabled = save.disabled = false;
		}
		dialog.close();
		render();
		tab("history");
		notice("سُجّل المرتجع على الجهاز. تابع اعتماده في السجل.");
		sync();
	};
	function offer(q, actions) {
		const limit = returnAvailability(q, vault.state, today());
		if (!limit) return;
		for (const partial of limit.full ? [false, true] : [true]) {
			const button = add(
				actions,
				"button",
				limit.refund
					? partial
						? "رد نقدي جزئي"
						: "رد نقدي كامل"
					: partial
					? "إرجاع جزئي"
					: "إرجاع كامل"
			);
			button.type = "button";
			button.onclick = () => preview(q, partial);
		}
	}
	return { offer };
}
