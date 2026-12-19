import { denominationTotal, beginCash, cashboxes } from "./pos.js";
import { controlAmount, accountDelta, active, entries, money, units, withCurrency } from "./ledger.js";

const fields = [
	"task",
	"operation",
	"actor",
	"company",
	"account",
	"currency",
	"date",
	"shift",
	"counted",
	"expected",
	"notes",
	"depends",
];
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const count = /^\d{1,12}(?:\.\d{1,6})?$/;
function check(ok, message = "تحقّق من بيانات جرد الصندوق والوردية.") {
	if (!ok) throw new RangeError(message);
}

export function validateCashCount(b) {
	check(b?.task === "cash_count" && Object.keys(b).length === fields.length);
	check(
		fields.every(
			(k) =>
				k === "depends" ||
				(typeof b[k] === "string" &&
					(k === "notes" ? b[k].length <= 500 : b[k] && b[k] === b[k].trim() && b[k].length <= 140))
		)
	);
	check(
		uuid.test(b.operation) &&
			/^\d{4}-\d{2}-\d{2}$/.test(b.date) &&
			Array.isArray(b.depends) &&
			b.depends.length <= 5000 &&
			new Set(b.depends).size === b.depends.length &&
			b.depends.every((v) => typeof v === "string" && uuid.test(v) && v !== b.operation)
	);
	check(b.shift.replace(/\s+/g, " ") === b.shift && !/[<>]/.test(b.shift + b.notes));
	check(
		count.test(b.counted) && /^-?\d{1,21}(?:\.\d{1,6})?$/.test(b.expected),
		"أدخل المبلغ الفعلي دون فواصل الآلاف."
	);
	check(
		units(b.counted) === units(b.expected) || b.notes.trim(),
		"وضّح سبب الفرق قبل إرسال الجرد للمراجعة."
	);
	return true;
}

export function cashCountLabel(body, currency = {}) {
	return [
		"جرد الصندوق",
		body.account,
		body.shift,
		"الفعلي " + withCurrency(body.counted, currency[body.currency] || body.currency),
		"المتوقّع " + body.expected,
		body.notes,
	]
		.filter(Boolean)
		.join(" · ");
}

// Use the complete GL balance in the account's currency. Overlay local entries once,
// including acknowledgements not yet reflected in the downloaded books.
export function cashProjection({ data, queue }, account, day) {
	const snapshot = data.cash_count;
	const cash = snapshot?.accounts.find((a) => a.name === account);
	check(
		cash && data.books?.can_read_ledger && day >= snapshot.as_of,
		"اختر الصندوق وتاريخًا من آخر تحديث حتى اليوم."
	);
	const base = [...data.books.accounts, ...(data.settlement?.accounts || [])].find(
		(r) => r.name === account
	);
	const balance = units(cash.balance);
	if (base)
		check(
			base.account_currency === cash.account_currency && units(base.balance) === balance,
			"اختلف رصيد الصندوق أثناء التحديث. زامن البيانات من جديد."
		);
	const depends = [];
	let expected = balance;
	for (const q of queue) {
		if ((!q.body.kind && !q.body.cash) || q.resolved || q.hold || q.included || q.body.date > day)
			continue;
		const lines = entries(q.body).filter((r) => r.account === account);
		if (!lines.length) continue;
		check(
			active(q) &&
				lines.every((line) => (line.account_currency || q.body.currency) === cash.account_currency),
			"توجد حركة للصندوق تحتاج إلى مراجعة. راجع السجل قبل الجرد."
		);
		for (const line of lines) expected += accountDelta(q.body, line);
		if (!q.invoice) depends.push(q.body.operation);
	}
	return { balance, expected, depends, currency: cash.account_currency };
}

function verify(state, b, today) {
	validateCashCount(b);
	const { data, queue } = state;
	check(b.actor === data.user && b.company === data.company && b.date <= today);
	const current = cashProjection(state, b.account, b.date);
	check(
		current.currency === b.currency &&
			current.expected === units(b.expected) &&
			JSON.stringify(current.depends) === JSON.stringify(b.depends),
		"تغيّر رصيد الصندوق. راجع الفرق قبل الحفظ."
	);
	check(
		units(b.counted) % 10n ** BigInt(6 - data.cash_count.precision) === 0n,
		"راجع عدد المنازل العشرية للمبلغ."
	);
	const same = (name) => name.toLowerCase() === b.shift.toLowerCase();
	const duplicate =
		queue.some(
			(q) =>
				q.body.task === "cash_count" &&
				!q.resolved &&
				!q.included &&
				q.body.account === b.account &&
				q.body.date === b.date &&
				same(q.body.shift)
		) ||
		(data.cash_count.as_of === b.date &&
			data.cash_count.shifts.some((s) => s.account === b.account && same(s.shift_name)));
	check(!duplicate, "يوجد جرد لهذا الصندوق والوردية في التاريخ نفسه. راجعه في السجل أو النظام.");
}

export function setupCashCount({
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
	const panel = el("cashCount");
	function add(parent, tag, text = "") {
		const node = document.createElement(tag);
		node.textContent = text;
		parent.append(node);
		return node;
	}
	function field(name, label, type) {
		const node = add(add(form, "label", label), type === "select" ? "select" : "input");
		if (type !== "select") node.type = type;
		node.autocomplete = "off";
		node.name = name;
		node.required = true;
		return node;
	}

	add(panel, "h2", "جرد الصندوق");
	add(
		panel,
		"p",
		"احسب النقد الموجود فعليًا لكل صندوق بعملته. يحفظ الجرد مسودة لمراجعة المسؤول دون تعديل الرصيد أو إيقاف الترحيل."
	);
	const form = add(panel, "form");
	form.id = "cashCountForm";
	const account = field("account", "الصندوق", "select");
	const day = field("date", "تاريخ الجرد", "date");
	const shift = field("shift", "اسم الوردية", "text");
	shift.maxLength = 140;
	const session = add(form, "p");
	const open = add(form, "button", "فتح وردية بيع نقدي");
	open.type = "button";
	open.onclick = async () => {
		if (open.disabled || expired()) return;
		open.disabled = true;
		try {
			const cash = { account: account.value, shift: shift.value.trim().replace(/\s+/g, " ") };
			const date = day.value;
			check(
				cash.shift && !/[<>]/.test(cash.shift) && date === today(),
				"اختر صندوقًا وأدخل اسم الوردية بتاريخ اليوم."
			);
			await vault.commit((s) => {
				check(!s.cashier);
				const current = cashProjection(s, cash.account, date);
				beginCash(s, { cash, date, currency: current.currency });
				s.cashier.opening = money(current.expected, s.data.books.precision);
			}, true);
			render();
			notice("فُتحت الوردية على هذا الجهاز.");
		} catch (e) {
			error.textContent = e instanceof RangeError ? e.message : "تعذّر فتح الوردية.";
		} finally {
			open.disabled = false;
		}
	};
	const denominations = field("denominations", "فئات النقد وعدد الأوراق (اختياري)", "text");
	denominations.required = false;
	denominations.maxLength = 400;
	denominations.placeholder = "١٠٠ × ٣، ٥٠ × ٢";
	const counted = field("counted", "المبلغ الفعلي بعملة الصندوق", "text");
	counted.dir = "ltr";
	counted.inputMode = "decimal";
	counted.placeholder = "0.00";
	counted.maxLength = 19;
	const details = add(form, "div");
	details.setAttribute("aria-live", "polite");
	const notes = field("notes", "ملاحظات الجرد وسبب الفرق إن وجد", "text");
	notes.maxLength = 500;
	notes.required = false;
	const submit = add(form, "button", "حفظ الجرد للمراجعة");
	submit.className = "primary";
	const error = add(form, "p");
	error.setAttribute("role", "alert");

	function preview() {
		details.replaceChildren();
		error.textContent = "";
		if (!account.value || !day.value) return;
		try {
			const {
				balance,
				expected,
				currency: code,
			} = cashProjection(vault.state, account.value, day.value);
			const { precision, as_of } = vault.state.data.cash_count;
			const fmt = (v) => withCurrency(money(v, precision), currency[code] || code);
			row(details, "رصيد الدفتر", "عند آخر تحديث · " + as_of, fmt(balance));
			if (expected !== balance)
				row(details, "التغيّر المحلي", "حركات بعد آخر تحديث", fmt(expected - balance));
			row(details, "الرصيد المتوقّع", "حتى تاريخ الجرد", fmt(expected));
			counted.readOnly = Boolean(denominations.value.trim());
			if (counted.readOnly) {
				counted.value = "";
				counted.value = denominationTotal(denominations.value, precision, number);
			}
			const value = number(counted.value);
			if (!count.test(value)) return;
			const difference = units(value) - expected;
			check(difference % 10n ** BigInt(6 - precision) === 0n, "راجع عدد المنازل العشرية للمبلغ.");
			row(
				details,
				difference > 0n ? "زيادة" : difference < 0n ? "عجز" : "الرصيد مطابق",
				difference ? "أدخل سبب الفرق للمراجعة" : "لا يوجد فرق",
				fmt(difference < 0n ? -difference : difference),
				difference ? "review" : "accepted"
			);
		} catch (err) {
			error.textContent = err.message;
		}
	}
	form.oninput = form.onchange = preview;
	function clear() {
		account.value = counted.value = notes.value = denominations.value = "";
		counted.readOnly = false;
		day.value = today();
		shift.value = "نهاية اليوم";
		preview();
	}
	clear();
	function refresh() {
		const snapshot = vault.state.data.cash_count;
		const visible = Boolean(vault.state.data.books?.can_read_ledger && snapshot?.accounts.length);
		document.querySelector('[data-tab="cashCount"]').hidden = !visible;
		if (!visible && !panel.hidden) tab("history");
		const previous = account.value;
		account.replaceChildren(new Option("اختر الصندوق", ""));
		if (!visible) {
			details.replaceChildren();
			return;
		}
		for (const r of snapshot.accounts)
			account.add(
				new Option(
					r.name + " · " + (currency[r.account_currency] || r.account_currency),
					r.name,
					false,
					r.name === previous
				)
			);
		const cashier = vault.state.cashier;
		open.hidden = Boolean(cashier) || !cashboxes(vault.state).length;
		session.textContent = "";
		if (cashier) {
			if (!account.value || (!counted.value && !notes.value && !denominations.value)) {
				account.value = cashier.account;
				day.value = cashier.date < snapshot.as_of ? snapshot.as_of : cashier.date;
				shift.value = cashier.shift;
			}
			let net = 0n;
			for (const q of vault.state.queue) {
				const b = q.body;
				if (
					!q.hold &&
					!q.review &&
					!q.blocked &&
					!q.resolved &&
					b.cash?.account === cashier.account &&
					b.cash.shift === cashier.shift &&
					b.date === cashier.date
				)
					net += controlAmount(b) * (b.task === "return" ? -1n : 1n);
			}
			const label = currency[vault.state.data.books.currency] || vault.state.data.books.currency;
			session.textContent = [
				"وردية مفتوحة",
				cashier.shift,
				cashier.account,
				cashier.date,
				cashier.opening && "رصيد الافتتاح " + withCurrency(cashier.opening, label),
				"صافي البيع النقدي على هذا الجهاز " + withCurrency(money(net, snapshot.precision), label),
			]
				.filter(Boolean)
				.join(" · ");
		}
		day.min = snapshot.as_of;
		day.max = today();
		preview();
	}
	form.onsubmit = async (event) => {
		event.preventDefault();
		if (expired() || submit.disabled) return;
		try {
			const { data } = vault.state;
			const current = cashProjection(vault.state, account.value, day.value);
			if (denominations.value.trim()) {
				check(
					number(counted.value) ===
						denominationTotal(denominations.value, data.cash_count.precision, number)
				);
				check(
					units(counted.value) === current.expected || notes.value.trim(),
					"وضّح سبب الفرق قبل إرسال الجرد للمراجعة."
				);
			}
			const body = {
				task: "cash_count",
				operation: crypto.randomUUID(),
				actor: data.user,
				company: data.company,
				account: account.value,
				currency: current.currency,
				date: day.value,
				shift: shift.value.trim().replace(/\s+/g, " "),
				counted: number(counted.value),
				expected: money(current.expected, data.cash_count.precision),
				notes: [notes.value.trim(), denominations.value.trim()].filter(Boolean).join(" · "),
				depends: current.depends,
			};
			verify(vault.state, body, today());
			if (
				units(body.counted) !== current.expected &&
				!window.confirm(cashCountLabel(body, currency) + "\nهل راجعت الفرق وتريد حفظ الجرد للمراجعة؟")
			)
				return;
			submit.disabled = true;
			await vault.commit((s) => {
				verify(s, body, today());
				s.queue.push({ body, created: Date.now() });
				if (
					s.cashier?.account === body.account &&
					s.cashier.shift === body.shift &&
					s.cashier.date <= body.date
				)
					delete s.cashier;
				delete s.forms?.cashCount;
			}, true);
		} catch (err) {
			error.textContent =
				err instanceof RangeError
					? err.message
					: "تعذّر حفظ الجرد. تحقّق من مساحة التخزين وأعد المحاولة.";
			return;
		} finally {
			submit.disabled = false;
		}
		clear();
		render();
		tab("history");
		notice("حُفظ الجرد على الجهاز. سيظهر كمسودة للمراجعة بعد المزامنة.");
		sync();
	};
	return { render: refresh, clear };
}
