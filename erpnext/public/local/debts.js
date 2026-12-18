import { masterName } from "./masters.js";
import { active, controlAmount, money, units, withCurrency } from "./ledger.js";

// The snapshot already includes acknowledged payments. Only apply movements
// outside that snapshot, using the local operation ID until ERPNext assigns a name.
export function invoices({ data, queue }, payable) {
	const kind = payable ? "purchase" : "sale";
	const settlement = payable ? "payment" : "collection";
	const field = payable ? "supplier" : "customer";
	const source = payable ? data.payables : data.collections?.due;
	const directory = payable ? data.books?.suppliers : data.customers;
	const names = new Map((directory || []).map((r) => [r.name, r[field + "_name"]]));
	const balances = new Map();
	const history = new Map(queue.map((q) => [q.body.operation, q]));
	const changes = queue.filter(
		(q) =>
			active(q) &&
			(q.body.fx?.base_currency || q.body.currency) === data.currency &&
			[kind, settlement].includes(q.body.kind || q.body.trade)
	);
	const reversed = new Set(changes.filter((q) => q.body.original).map((q) => q.body.original));
	const warnings = new Set();
	if (!source && !data.settlement) warnings.add("لا تتوفر قائمة الفواتير المستحقة من النظام.");
	else if (
		data.settlement?.limited ||
		(payable ? data.payables_limited || source?.length >= 500 : data.collections?.limited)
	)
		warnings.add("تظهر الفواتير المحفوظة فقط بسبب حد التنزيل.");
	if (
		queue.some(
			(q) =>
				[kind, settlement].includes(q.body.kind || q.body.trade) &&
				!q.resolved &&
				(q.review || q.blocked || q.hold)
		)
	)
		warnings.add("استُبعدت عمليات بانتظار المراجعة.");
	const incomplete = () => warnings.add("تعذّرت مطابقة بعض العمليات. راجع الحساب في النظام بعد المزامنة.");
	// The payment lists cover company-currency invoices. The profile's open
	// invoices also include FX and non-cash accounts, sometimes with overlap.
	for (const r of [
		...(data.settlement?.invoices || []),
		...(source || []),
		...(data.open_invoices || []),
	]) {
		if (!r[field] || balances.has(r.name)) continue;
		try {
			balances.set(r.name, {
				name: r.name,
				party: r[field],
				against: r.name,
				source: "",
				control: payable ? r.credit_to : r.debit_to,
				original_rate:
					(r.party_account_currency || r.currency) === data.currency ? "1" : r.conversion_rate,
				label: r[field + "_name"],
				due: r.due_date,
				date: r.posting_date,
				currency: r.party_account_currency || r.currency,
				remaining: units(r.outstanding_amount),
			});
		} catch (error) {
			if (!(error instanceof RangeError)) throw error;
			incomplete();
		}
	}

	const keyFor = (q) => q.invoice || "local:" + q.body.operation;
	for (const q of changes) {
		const b = q.body;
		if (b.kind !== kind || b.original || reversed.has(b.operation)) continue;
		const key = keyFor(q);
		if (balances.has(key)) continue;
		balances.set(key, {
			name: q.invoice || "محلية · " + b.operation.slice(0, 8),
			party: b.party,
			source: q.invoice ? "" : b.operation,
			against: q.invoice || "",
			control: b.control,
			original_rate: (b.fx?.account_currency || b.currency) === data.currency ? "1" : b.fx?.rate,
			date: b.date,
			currency: b.fx?.account_currency || b.currency,
			remaining: controlAmount(b),
			local: true,
		});
	}

	// Returns and payments must consume the same balance in queue order.
	// A later payment can quote a balance already reduced by a pending return.
	for (const q of changes) {
		if (q.body.task === "return") {
			const b = q.body;
			const origin = history.get(b.source);
			const invoice = origin && balances.get(keyFor(origin));
			const credit = controlAmount(b);
			if (
				!invoice ||
				origin.body.kind !== kind ||
				invoice.party !== b.party ||
				invoice.currency !== (b.fx?.account_currency || b.currency) ||
				credit > invoice.remaining
			) {
				incomplete();
				continue;
			}
			invoice.remaining -= credit;
			invoice.local = true;
			continue;
		}
		const reverse = Boolean(q.body.original);
		const original = reverse ? history.get(q.body.original) : q;
		if (!original || original.body.kind !== q.body.kind || original.body.currency !== q.body.currency) {
			incomplete();
			continue;
		}
		const b = original.body;
		// A local entry and its local cancellation net to zero. An already
		// synchronized original must be reversed against the cached invoice.
		if (reverse ? active(original) : reversed.has(b.operation)) continue;
		if (reverse && !original.included) {
			incomplete();
			continue;
		}
		if (b.kind === kind) {
			if (reverse && !balances.delete(keyFor(original))) incomplete();
			continue;
		}
		const invoice = b.source && history.get(b.source);
		const key = b.against || (invoice && keyFor(invoice));
		let r = balances.get(key);
		const value = units(b.amount);
		if (!r && reverse && key && source) {
			// Fully paid invoices disappear from the server's outstanding list.
			// The reversal restores only the known amount, never a guessed due date.
			r = {
				name: b.against || invoice.invoice || "محلية · " + b.source.slice(0, 8),
				party: b[field],
				date: invoice?.body.date,
				currency: b.settlement?.currency || b.currency,
				remaining: 0n,
			};
			balances.set(key, r);
			warnings.add("بعض الفواتير المعاد فتحها تحتاج إلى تحديث تاريخ الاستحقاق والرصيد.");
		}
		if (
			!r ||
			r.party !== b[field] ||
			r.currency !== (b.settlement?.currency || b.currency) ||
			(!reverse && (r.remaining !== units(b.outstanding) || value > r.remaining))
		) {
			incomplete();
			continue;
		}
		r.remaining += reverse ? value : -value;
		r.local = true;
	}
	for (const r of balances.values()) r.label ||= names.get(r.party) || masterName({ data, queue }, r.party);
	return { rows: [...balances.values()].filter((r) => r.remaining > 0n), warnings: [...warnings] };
}

export function setupDebts({ vault, el, row, currency, today }) {
	const root = el("debts");
	root.replaceChildren();
	function add(parent, tag, text = "") {
		const node = document.createElement(tag);
		node.textContent = text;
		parent.append(node);
		return node;
	}
	add(root, "h2", "دفتر الديون");
	const side = add(add(root, "label", "الفواتير"), "select");
	side.add(new Option("مستحقاتنا لدى العملاء", "sale"));
	side.add(new Option("مستحقات المورّدين علينا", "purchase"));
	const age = add(add(root, "label", "مدة التأخير"), "select");
	for (const [value, label] of [
		["all", "كل الفواتير"],
		["upcoming", "لم يحل موعدها"],
		["today", "تستحق اليوم"],
		["overdue", "كل المتأخرات"],
		["to30", "متأخرة من ١ إلى ٣٠ يومًا"],
		["to60", "متأخرة من ٣١ إلى ٦٠ يومًا"],
		["to90", "متأخرة من ٦١ إلى ٩٠ يومًا"],
		["over90", "متأخرة أكثر من ٩٠ يومًا"],
		["unknown", "دون تاريخ استحقاق"],
	])
		age.add(new Option(label, value));
	age.onchange = draw;
	const search = add(add(root, "label", "بحث بالاسم أو رقم الفاتورة"), "input");
	search.type = "search";
	const output = add(root, "div");
	side.onchange = () => {
		age.value = "all";
		search.value = "";
		draw();
	};
	search.oninput = draw;

	function draw() {
		output.replaceChildren();
		const data = vault.state.data;
		const payable = side.value === "purchase";
		const { rows, warnings } = invoices(vault.state, payable);
		const date = today();
		const query = search.value.trim().toLowerCase();
		const groups = new Map();
		const totals = new Map();
		const fmt = (value, code) =>
			withCurrency(money(value, 6).replace(/\.?0+$/, ""), currency[code] || code);
		for (const r of rows) {
			const days = r.due ? (Date.parse(date) - Date.parse(r.due)) / 86400000 : NaN;
			const bucket = !Number.isFinite(days)
				? "unknown"
				: days < 0
				? "upcoming"
				: days === 0
				? "today"
				: days > 90
				? "over90"
				: "to" + Math.ceil(days / 30) * 30;
			if (age.value !== "all" && age.value !== bucket && !(age.value === "overdue" && days > 0))
				continue;
			r.days = days;
			if (query && ![r.party, r.label, r.name].join(" ").toLowerCase().includes(query)) continue;
			const key = JSON.stringify([r.party, r.currency]);
			if (!groups.has(key))
				groups.set(key, { label: r.label, currency: r.currency, rows: [], sum: 0n, late: 0n });
			if (!totals.has(r.currency)) totals.set(r.currency, { sum: 0n, late: 0n });
			const group = groups.get(key);
			const total = totals.get(r.currency);
			group.rows.push(r);
			group.sum += r.remaining;
			total.sum += r.remaining;
			if (r.due && r.due < date) {
				group.late += r.remaining;
				total.late += r.remaining;
			}
		}
		add(
			output,
			"p",
			[
				"الأرصدة المتاحة بعملة حساب العميل أو المورّد، مع العمليات المحلية. لا تشمل القيود اليدوية أو الدفعات غير المخصّصة.",
				data.books?.as_of && "آخر تحديث " + data.books.as_of + ".",
				...warnings,
			]
				.filter(Boolean)
				.join(" ")
		);
		if (!groups.size) {
			add(output, "p", "لا توجد فواتير مطابقة في البيانات المتاحة.");
			return;
		}
		for (const [code, total] of totals) {
			row(
				output,
				query || age.value !== "all" ? "مجموع نتائج البحث" : "مجموع الفواتير المعروضة",
				"منها متأخر " + fmt(total.late, code),
				fmt(total.sum, code)
			);
		}
		for (const group of [...groups.values()].sort((a, b) => Number(b.late > 0n) - Number(a.late > 0n))) {
			const details = add(output, "details");
			const heading = add(details, "summary", group.label + " · " + fmt(group.sum, group.currency));
			heading.className = "entry";
			add(
				heading,
				"small",
				"عدد الفواتير " +
					group.rows.length +
					(group.late ? " · متأخر " + fmt(group.late, group.currency) : "")
			);
			for (const r of group.rows) {
				const late = r.due && r.due < date;
				const caption = [
					r.date && "تاريخ الفاتورة " + r.date,
					r.due
						? (late ? "مدة التأخير بالأيام " + r.days + " · " : "") + "الاستحقاق " + r.due
						: "موعد الاستحقاق غير متوفر",
					r.local && "تشمل تغييرات محلية",
				]
					.filter(Boolean)
					.join(" · ");
				row(details, r.name, caption, fmt(r.remaining, r.currency), late ? "review" : "");
				if (payable || r.local || warnings.length) continue;
				const copy = add(details, "button", "نسخ تذكير بالسداد");
				copy.type = "button";
				const status = add(details, "small");
				status.setAttribute("role", "status");
				copy.onclick = async () => {
					const message =
						"السلام عليكم، نذكّركم بأن المبلغ المتبقي على الفاتورة رقم " +
						r.name +
						" لدى " +
						data.company +
						" هو " +
						fmt(r.remaining, r.currency) +
						". إذا تم السداد يرجى تجاهل الرسالة. شكرًا لكم.";
					try {
						await navigator.clipboard.writeText(message);
						status.textContent = "نُسخ التذكير. راجع الرصيد والمستلم قبل الإرسال.";
					} catch {
						status.textContent = "انسخ النص يدويًا بعد مراجعة الرصيد. " + message;
					}
				};
			}
		}
	}
	return draw;
}
