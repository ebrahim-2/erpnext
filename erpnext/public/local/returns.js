import { enqueue, money, product, units, validate, withCurrency } from "./ledger.js";
import { masterDirectory, masterName } from "./masters.js";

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

function exact(row, keys) {
	return (
		row &&
		Object.keys(row).length === keys.length &&
		keys.every((k) => Object.hasOwn(row, k) && (k === "lines" || typeof row[k] === "string"))
	);
}

export function validateReturn(body, precision = 6) {
	if (
		!exact(body, fields) ||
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

// An acknowledged invoice needs a matching open balance. Missing from a partial
// snapshot is not evidence that it is still unpaid.
function available(q, { data, queue }, date) {
	if (!q || q.review || q.blocked || q.resolved) return false;
	const b = q.body,
		books = data.books;
	if (
		b.original ||
		b.stock ||
		!["sale", "purchase"].includes(b.kind) ||
		!books?.can_read_ledger ||
		!books.permissions[b.kind] ||
		b.actor !== data.user ||
		b.company !== data.company ||
		b.currency !== data.currency ||
		b.currency !== books.currency ||
		date < b.date ||
		!books.from_date ||
		date < books.from_date ||
		date > books.to_date ||
		books.closed.some((c) => c.kind === b.kind && date >= c.from_date && date <= c.to_date)
	)
		return false;
	const sale = b.kind === "sale";
	if (
		queue.some(
			({ body: r, resolved }) =>
				!resolved &&
				(r.original === b.operation ||
					r.source === b.operation ||
					(q.invoice &&
						r.against === q.invoice &&
						(sale ? r.kind !== "payment" : r.kind === "payment")))
		)
	)
		return false;
	if (!q.invoice) return !q.included;
	const due = (sale ? data.collections?.due : data.payables)?.find((r) => r.name === q.invoice);
	if (
		!due ||
		due.currency !== b.currency ||
		(sale ? due.customer : due.supplier) !== b.party ||
		(sale ? due.debit_to : due.credit_to) !== b.control
	)
		return false;
	try {
		return units(due.outstanding_amount) === units(b.total);
	} catch {
		return false;
	}
}

function payload(b, date, operation) {
	return {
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
		lines: structuredClone(b.lines),
	};
}

function add(parent, tag, text = "") {
	const node = document.createElement(tag);
	node.textContent = text;
	parent.append(node);
	return node;
}

export function setupReturns({ vault, el, row, today, notice, render, sync, expired, tab, currency }) {
	const dialog = add(el("workspace"), "dialog");
	dialog.id = "confirmReturn";
	const title = add(dialog, "h2");
	title.id = "returnTitle";
	title.tabIndex = -1;
	dialog.setAttribute("aria-labelledby", title.id);
	const details = add(dialog, "div");
	add(
		dialog,
		"p",
		"يخصم المرتجع كامل المبلغ من رصيد الفاتورة. تبقى الفاتورة الأصلية في السجل. لا تتغير كميات المخزون ولا تُسجّل دفعة نقدية."
	);
	add(
		dialog,
		"p",
		"يُسجّل المرتجع على هذا الجهاز أولًا. عند المزامنة يتحقّق النظام من الفاتورة ورصيدها قبل الاعتماد."
	);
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
	dialog.oncancel = (event) => {
		if (save.disabled) event.preventDefault();
	};
	let candidate;
	dialog.onclose = () => {
		candidate = null;
	};

	function verify(state, b) {
		const q = state.queue.find((r) => r.body.operation === b.source);
		if (
			!available(q, state, today()) ||
			b.date !== today() ||
			JSON.stringify(payload(q.body, b.date, b.operation)) !== JSON.stringify(b)
		)
			throw new RangeError("تغيّرت الفاتورة أو رصيدها أو صلاحياتك. راجع السجل وأعد المحاولة.");
		validateReturn(b, state.data.books.precision);
		const accounts = new Set(state.data.books.accounts.map((a) => a.name));
		if (!accounts.has(b.control) || b.lines.some((r) => !accounts.has(r.account)))
			throw new RangeError("راجع حسابات الفاتورة وصلاحياتك قبل تسجيل المرتجع.");
	}

	function preview(q) {
		if (expired()) return;
		const b = payload(q.body, today(), crypto.randomUUID());
		verify(vault.state, b);
		const sale = b.trade === "sale";
		const directory = masterDirectory(vault.state);
		const party = (sale ? directory.customers : directory.suppliers).find((p) => p.name === b.party);
		const items = sale ? directory.items : directory.buy_items;
		const precision = vault.state.data.books.precision;
		const display = (value) => withCurrency(value, currency[b.currency] || b.currency);
		title.textContent = sale ? "مرتجع مبيعات كامل" : "مرتجع مشتريات كامل";
		details.replaceChildren();
		add(details, "p", b.company + " · تاريخ الإرجاع " + b.date);
		row(
			details,
			(sale ? "العميل " : "المورّد ") +
				(party?.customer_name || party?.supplier_name || masterName(vault.state, b.party)),
			"الفاتورة " + (q.invoice || "المحلية " + b.source.slice(0, 8)) + " · " + q.body.date,
			display(b.total)
		);
		for (const line of b.lines) {
			const item = items.find((i) => i.name === line.code);
			const unit =
				(item?.stock_uom === line.unit && item.unit) ||
				vault.state.data.masters?.item?.units.find((u) => u.name === line.unit)?.label ||
				vault.state.data.inventory?.items
					.find((i) => i.name === line.code)
					?.units.find((u) => u.unit === line.unit)?.label ||
				line.unit;
			row(
				details,
				item && !item.local && item.item_name !== item.name
					? item.item_name + " · " + item.name
					: masterName(vault.state, line.code),
				line.qty + " " + unit + " × " + display(line.rate),
				display(money(product(line.qty, line.rate, precision), precision))
			);
		}
		error.textContent = "";
		candidate = b;
		dialog.showModal();
		title.focus();
		dialog.scrollTop = 0;
	}
	save.onclick = async () => {
		if (save.disabled || !candidate || expired()) return;
		const body = candidate;
		back.disabled = save.disabled = true;
		try {
			await vault.commit((s) => {
				verify(s, body);
				enqueue(s, body);
			}, true);
		} catch (err) {
			error.textContent =
				err instanceof RangeError ? err.message : "تعذّر حفظ المرتجع. تحقّق من المساحة المتاحة.";
			return;
		} finally {
			back.disabled = save.disabled = false;
		}
		candidate = null;
		dialog.close();
		render();
		tab("history");
		notice("سُجّل المرتجع على الجهاز. تابع اعتماده في السجل.");
		sync();
	};
	function offer(q, actions) {
		if (!available(q, vault.state, today())) return;
		const button = add(actions, "button", "إرجاع كامل");
		button.type = "button";
		button.onclick = () => {
			try {
				preview(q);
			} catch (err) {
				notice(err instanceof RangeError ? err.message : "راجع الفاتورة قبل تسجيل المرتجع.");
			}
		};
	}
	return { offer };
}
