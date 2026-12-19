import { masterName } from "./masters.js";
import { outputActions } from "./printing.js";
import {
	accountDelta,
	entries,
	enqueue,
	active,
	controlAmount,
	money,
	units,
	withCurrency,
} from "./ledger.js";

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
			!q.body.cash &&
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

export function setupDebts({ vault, el, row, currency, today, notice, render, sync, number, expired }) {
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
		if (data.books?.can_read_ledger) {
			const type = payable ? "Supplier" : "Customer";
			const balances = statements(vault.state, type);
			const print = add(output, "details");
			add(print, "summary", payable ? "كشف حساب مورّد" : "كشف حساب عميل");
			const picker = add(add(print, "label", "اختر الطرف"), "select");
			picker.add(new Option("اختر", ""));
			const names = new Map(
				(payable ? data.books.suppliers || [] : data.customers || []).map((a) => [
					a.name,
					a.supplier_name || a.customer_name,
				])
			);
			for (const party of balances.keys()) {
				const label = names.get(party) || masterName(vault.state, party);
				if (!query || [label, party].join(" ").toLowerCase().includes(query))
					picker.add(new Option(label === party ? label : label + " · " + party, party));
			}
			const body = add(print, "div");
			picker.onchange = () => {
				body.replaceChildren();
				const party = picker.value;
				if (!party) return;
				const rows = [];
				for (const [code, statement] of balances.get(party)) {
					let sum = statement.total - statement.rows.reduce((t, r) => t + r.delta, 0n);
					const display = (n) =>
						fmt(n < 0n ? -n : n, code) + (n < 0n ? " دائن" : n > 0n ? " مدين" : "");
					rows.push(["الرصيد السابق للحركات المعروضة", display(sum)]);
					for (const item of statement.rows) {
						sum += item.delta;
						rows.push([item.date + " · " + item.label, display(item.delta), display(sum)]);
					}
					rows.push(["رصيد الحساب", display(sum)]);
				}
				const label = picker.selectedOptions[0].text;
				const info =
					"يشمل الحركات المتاحة فقط حتى آخر مزامنة " +
					data.books.as_of +
					" والتغييرات المحلية. راجع الرصيد قبل الإرسال.";
				add(body, "small", info);
				const limit = data.books.credit_limits;
				if (!payable && limit && Object.hasOwn(limit, party)) {
					add(
						body,
						"p",
						"حد الائتمان " +
							fmt(units(limit[party]), data.currency) +
							" · الرصيد المستخدم حسب الدفتر " +
							fmt(exposure(vault.state, party), data.currency)
					);
				}
				rows.forEach(([a, b, c]) => row(body, a, b, c));
				outputActions(body, () => ({
					title: "كشف حساب",
					company: data.company,
					reference: label,
					date,
					status: info,
					rows,
				}));
			};
		}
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
				scheduleForm(details, r, {
					payable,
					vault,
					render,
					notice,
					sync,
					today,
					expired,
					number,
					add,
					fmt,
				});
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

function exposure(state, party) {
	const confirmed = (state.data.books.party_balances || [])
		.filter((r) => r.party_type === "Customer" && r.party === party)
		.reduce((sum, r) => sum + units(r.base), 0n);
	let local = 0n;
	for (const q of state.queue.filter(active)) {
		for (const r of entries(q.body)) {
			if (r.party_type === "Customer" && r.party === party) local += units(r.debit) - units(r.credit);
		}
	}
	return confirmed + local;
}

export function checkCredit(state, b) {
	if (b.kind !== "sale" || b.cash || b.original) return;
	const limits = state.data.books?.credit_limits;
	if (!limits || !Object.hasOwn(limits, b.party)) return;
	const limit = units(limits[b.party]);
	const credit = units(b.fx?.base_total || b.total);
	if (limit > 0n && exposure(state, b.party) + credit > limit)
		throw new RangeError("تتجاوز الفاتورة حد ائتمان العميل. راجع الرصيد أو سجّل بيعًا نقديًا.");
}

const iso = (s) =>
	typeof s === "string" &&
	/^\d{4}-\d\d-\d\d$/.test(s) &&
	Number.isFinite(Date.parse(s)) &&
	new Date(s).toISOString().slice(0, 10) === s;
export function validateSchedule(b) {
	if (
		(b.payable !== undefined && typeof b.payable !== "boolean") ||
		!iso(b.date) ||
		!Array.isArray(b.rows) ||
		!b.rows.length ||
		b.rows.length > 60 ||
		typeof b.source !== "string" ||
		typeof b.against !== "string" ||
		!!b.against === !!b.source ||
		!/^[A-Z]{3}$/.test(b.code) ||
		b.rows.some(
			(r, i) =>
				!iso(r.date) ||
				r.date < b.date ||
				(i && r.date <= b.rows[i - 1].date) ||
				typeof r.amount !== "string" ||
				units(r.amount) <= 0n
		)
	)
		throw new RangeError("راجع الأقساط وتواريخها.");
	return true;
}
export function scheduleLabel(b) {
	return (
		(b.payable ? "خطة سداد · " : "خطة تحصيل · ") +
		(b.against || b.source.slice(0, 8)) +
		" · عدد الأقساط " +
		b.rows.length +
		" · أول استحقاق " +
		b.rows[0].date
	);
}
export function installments(value, count, date, precision) {
	const step = 10n ** BigInt(6 - precision);
	if (
		!iso(date) ||
		!Number.isInteger(count) ||
		count < 1 ||
		count > 60 ||
		value % step ||
		value / step < BigInt(count)
	)
		throw new RangeError("اختر تاريخًا وعدد أقساط من ١ إلى ٦٠ بما يناسب الرصيد.");
	const start = new Date(date),
		share = (value / step / BigInt(count)) * step;
	return Array.from({ length: count }, (_, i) => {
		const year = start.getUTCFullYear(),
			month = start.getUTCMonth() + i;
		const day = Math.min(start.getUTCDate(), new Date(Date.UTC(year, month + 1, 0)).getUTCDate());
		return {
			date: new Date(Date.UTC(year, month, day)).toISOString().slice(0, 10),
			amount: money(i === count - 1 ? value - share * BigInt(i) : share, precision),
		};
	});
}
function plans(state, r, payable) {
	const { data, queue } = state;
	const known = (data.schedule?.items || []).filter(
		(p) => !!p.payable === payable && p.invoice === r.against
	);
	const pending = queue.filter(
		(q) =>
			q.body.task === "schedule" &&
			!!q.body.payable === payable &&
			!q.resolved &&
			!q.included &&
			((q.body.against && q.body.against === r.against) ||
				(q.body.source && q.body.source === r.source) ||
				(q.body.source &&
					r.against &&
					queue.some(
						(p) =>
							p.body.operation === q.body.source &&
							p.body.kind === (payable ? "purchase" : "sale") &&
							p.invoice === r.against
					)))
	);
	return [
		...known,
		...pending.flatMap((q) =>
			q.body.rows.map((s) => ({
				date: s.date,
				description: (q.review ? "للمراجعة · " : "محلي · ") + s.amount,
			}))
		),
	];
}
function scheduleForm(parent, r, { payable, vault, render, notice, sync, today, expired, number, add, fmt }) {
	if (
		!vault.state.data.schedule?.[payable ? "payable" : "enabled"] ||
		!vault.state.data.books?.can_read_ledger
	)
		return;
	const existing = plans(vault.state, r, payable);
	const details = add(parent, "details");
	add(details, "summary", (payable ? "أقساط السداد · " : "أقساط التحصيل · ") + r.name);
	if (existing.length) {
		for (const p of existing)
			add(
				add(details, "div"),
				"small",
				(p.date <= today() ? "حان الموعد · " : "") + p.date + " · " + p.description
			);
		add(details, "small", "تذكيرات شخصية. راجع الرصيد قبل الدفع أو التحصيل وأغلق المهمة بعد السداد.");
		return;
	}
	const count = add(add(details, "label", "عدد الأقساط الشهرية"), "input");
	count.inputMode = "numeric";
	count.value = "1";
	const start = add(add(details, "label", "تاريخ أول قسط"), "input");
	start.type = "date";
	start.min = today();
	start.value = r.due > today() ? r.due : today();
	const preview = add(details, "div");
	const save = add(details, "button", payable ? "حفظ تذكيرات السداد" : "حفظ تذكيرات التحصيل");
	save.type = "button";
	add(details, "small", "تنشئ الخطة مهام شخصية ولا تغيّر موعد استحقاق الفاتورة أو رصيدها.");
	let selected;
	function update() {
		preview.replaceChildren();
		selected = null;
		try {
			if (start.value < today()) throw new RangeError("اختر تاريخًا من اليوم فصاعدًا.");
			selected = installments(
				r.remaining,
				Number(number(count.value)),
				start.value,
				vault.state.data.books.precision
			);
			for (const item of selected)
				add(add(preview, "div"), "small", item.date + " · " + fmt(units(item.amount), r.currency));
		} catch (error) {
			preview.textContent = error.message;
		}
		save.disabled = !selected;
	}
	count.oninput = start.onchange = update;
	update();
	save.onclick = async () => {
		if (!selected || expired()) return;
		save.disabled = true;
		try {
			const rows = selected;
			await vault.commit((s) => {
				if (
					plans(s, r, payable).length ||
					!invoices(s, payable).rows.some(
						(a) =>
							a.source === r.source &&
							a.against === r.against &&
							a.remaining === r.remaining &&
							a.currency === r.currency
					)
				)
					throw new RangeError("تغيّر الرصيد. راجع الخطة.");
				const b = {
					task: "schedule",
					...(payable ? { payable: true } : {}),
					actor: s.data.user,
					company: s.data.company,
					currency: s.data.currency,
					operation: crypto.randomUUID(),
					date: today(),
					code: r.currency,
					against: r.against,
					source: r.source,
					rows,
				};
				validateSchedule(b);
				enqueue(s, b);
			}, true);
			render();
			notice("حُفظت التذكيرات على الجهاز.");
			sync();
		} catch (error) {
			notice(error instanceof RangeError ? error.message : "تعذّر حفظ خطة الأقساط.");
			save.disabled = false;
		}
	};
}

export function statements(state, type) {
	const { books, fx, settlement } = state.data;
	const accounts = new Map(
		[...books.accounts, ...(fx?.accounts || []), ...(settlement?.accounts || [])].map((a) => [
			a.name,
			a.account_currency,
		])
	);
	const parties = new Map();
	function get(party, code) {
		if (!parties.has(party)) parties.set(party, new Map());
		const currencies = parties.get(party);
		if (!currencies.has(code)) currencies.set(code, { total: 0n, rows: [] });
		return currencies.get(code);
	}
	for (const r of books.party_balances || [])
		if (r.party_type === type && r.party) get(r.party, r.currency).total += units(r.balance);
	for (const r of [...books.recent, ...(fx?.recent || []), ...(settlement?.recent || [])].reverse()) {
		if (r.party_type !== type || !r.party || !accounts.has(r.account) || !books.party_balances) continue;
		const statement = get(r.party, accounts.get(r.account));
		statement.rows.push({ date: r.date, label: r.voucher_no, delta: units(r.debit) - units(r.credit) });
	}
	for (const q of state.queue.filter(active)) {
		for (const r of entries(q.body)) {
			if (r.party_type !== type || !r.party || !accounts.has(r.account)) continue;
			const statement = get(r.party, accounts.get(r.account));
			const delta = accountDelta(q.body, r);
			statement.total += delta;
			statement.rows.push({
				date: q.body.date,
				label: q.invoice || "محلي " + q.body.operation.slice(0, 8),
				delta,
			});
		}
	}
	for (const currencies of parties.values())
		for (const statement of currencies.values())
			statement.rows.sort((a, b) => a.date.localeCompare(b.date));
	return parties;
}
