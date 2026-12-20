import { attachScanner } from "./barcode.js";
import { money, units, withCurrency } from "./ledger.js";

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
function check(ok, reason = "راجع الصندوق والوردية والمبلغ النقدي.") {
	if (!ok) throw new RangeError(reason);
}
export function cashboxes({ data }) {
	return data.pos
		? data.books.accounts.filter(
				(a) => a.account_type === "Cash" && a.account_currency === data.books.currency
		  )
		: [];
}

export function validateCash(b, precision) {
	const cash = b.cash,
		refund = b.task === "return";
	check(
		(b.kind || b.trade) === "sale" &&
			!b.fx &&
			!b.original &&
			cash &&
			typeof cash === "object" &&
			Object.keys(cash).length === (refund ? 3 : 4) &&
			[cash.account, cash.shift].every(
				(v) =>
					typeof v === "string" &&
					v &&
					v.trim() === v &&
					v.length <= 140 &&
					!/[<>\x00-\x1f]/.test(v)
			) &&
			uuid.test(cash.payment) &&
			cash.payment !== b.operation &&
			cash.account !== b.control
	);
	if (!refund) {
		check(
			typeof cash.tendered === "string" &&
				/^\d{1,12}(?:\.\d{1,6})?$/.test(cash.tendered) &&
				units(cash.tendered) % 10n ** BigInt(6 - precision) === 0n,
			"راجع المبلغ المستلم ودقة العملة."
		);
		check(
			units(cash.tendered) >= units(b.total),
			"المبلغ المستلم أقل من إجمالي البيع. استخدم فاتورة آجلة وسند قبض للسداد الجزئي."
		);
	}
}

export function verifyCash(s, b) {
	const { cash, date } = b;
	check(cashboxes(s).some((a) => a.name === cash.account) && s.data.books.currency === b.currency);
	check(
		!s.data.books.closed.some((c) => c.kind === "collection" && date >= c.from_date && date <= c.to_date)
	);
	const session = s.cashier;
	check(
		!session ||
			(session.account === cash.account && session.shift === cash.shift && session.date === date),
		"أغلق الوردية المفتوحة من جرد الصندوق أولًا."
	);
	const same = (account, day, shift) =>
		account === cash.account && day === date && shift.toLowerCase() === cash.shift.toLowerCase();
	const counts = s.data.cash_count;
	check(
		!s.queue.some(
			(q) =>
				!q.resolved && q.body.task === "cash_count" && same(q.body.account, q.body.date, q.body.shift)
		) && !counts?.shifts.some((r) => same(r.account, counts.as_of, r.shift_name)),
		"سبق جرد هذه الوردية. ابدأ وردية جديدة."
	);
}

export function beginCash(s, b) {
	verifyCash(s, b);
	if (s.data.cash_count?.accounts.some((a) => a.name === b.cash.account))
		s.cashier ??= { account: b.cash.account, shift: b.cash.shift, date: b.date, opened: Date.now() };
}
export function cashInputs(parent, vault, field, number, refund = false, initial = "") {
	const { cashier, data } = vault.state;
	const account = field(
		parent,
		"الصندوق النقدي",
		"cashAccount",
		cashboxes(vault.state),
		cashier?.account || initial || data.books.defaults.cash
	);
	const shift = field(parent, "اسم الوردية", "cashShift", null, cashier?.shift || "نهاية اليوم");
	shift.inputMode = "text";
	shift.maxLength = 140;
	const payment = crypto.randomUUID();
	let tendered;
	if (!refund) {
		tendered = field(parent, "المبلغ المستلم", "tendered");
		tendered.required = false;
		tendered.placeholder = "اتركه فارغًا عند استلام المبلغ كاملًا";
	}
	return (total) => ({
		account: account.value,
		shift: shift.value.trim().replace(/\s+/g, " "),
		payment,
		...(!refund ? { tendered: number(tendered.value) || money(total, data.books.precision) } : {}),
	});
}

export function cashSummary(b, precision, currency) {
	const cash = b.cash;
	return [
		cash.shift,
		cash.account,
		cash.tendered && "المستلم " + withCurrency(cash.tendered, currency[b.currency] || b.currency),
		cash.tendered &&
			"الباقي للعميل " +
				withCurrency(
					money(units(cash.tendered) - units(b.total), precision),
					currency[b.currency] || b.currency
				),
	]
		.filter(Boolean)
		.join(" · ");
}

export function denominationTotal(text, precision, normalize) {
	const lines = text.trim().split(/[،,\n]+/);
	check(lines.length <= 40);
	let total = 0n;
	for (const line of lines) {
		const pair = normalize(line.trim()).split(/\s*[xX×*]\s*/);
		check(
			pair.length === 2 &&
				/^\d{1,9}(?:\.\d{1,6})?$/.test(pair[0]) &&
				/^\d{1,9}$/.test(pair[1]) &&
				units(pair[0]) > 0n,
			"أدخل قيمة الفئة × عدد الأوراق وافصل الفئات بفاصلة."
		);
		check(units(pair[0]) % 10n ** BigInt(6 - precision) === 0n);
		total += units(pair[0]) * BigInt(pair[1]);
	}
	check(total < 10n ** 18n);
	return money(total, precision);
}

// Invoice quantities and rates are already in the stock unit. The original
// pack is retained solely to detect changed conversions before posting.
export function verifyPacks(lines, inventory) {
	const packed = lines.filter((l) => l.pack_unit);
	if (!packed.length) return;
	const items = new Map((inventory?.items || []).map((i) => [i.name, i]));
	for (const line of packed) {
		const item = items.get(line.code);
		const pack = item?.units.find((u) => u.unit === line.pack_unit);
		const base = item?.units.find((u) => u.unit === line.unit);
		check(
			pack &&
				base &&
				item.stock_uom === line.unit &&
				units(pack.factor) === units(line.pack_factor) &&
				(!pack.whole || units(line.qty) % units(pack.factor) === 0n) &&
				(!base.whole || units(line.qty) % 1000000n === 0n),
			"راجع وحدة العبوة ومعامل التحويل والكمية. أعد اختيار الصنف."
		);
	}
}

export function scanItem(scan, rows, items, catalog, append, number) {
	scan.required = false;
	attachScanner(scan);
	scan.maxLength = 140;
	scan.inputMode = "text";
	scan.oninput = () => scan.setCustomValidity("");
	scan.onkeydown = (e) => {
		if (e.key === "Enter") {
			e.preventDefault();
			scan.onchange();
		}
	};
	scan.onchange = () => {
		const code = number(scan.value);
		if (!code) return;
		const keys = new Set(
			(catalog?.items || [])
				.filter((i) => i.barcodes.some((b) => b.barcode === code))
				.map((i) => i.name)
		);
		const matches = items.filter((i) => i.name === code || i.barcode === code || keys.has(i.name));
		const fields = [...rows.querySelectorAll("[name=code]")];
		let item = fields.find((f) => f.value === matches[0]?.name);
		if (matches.length !== 1 || (!item && !fields.some((f) => !f.value) && fields.length >= 100)) {
			scan.setCustomValidity("راجع رمز الصنف ووحدة المخزون وعدد الأصناف.");
			scan.reportValidity();
			return;
		}
		const record = catalog?.items.find((i) => i.name === matches[0].name);
		const barcodes = record?.barcodes.filter((b) => b.barcode === code) || [];
		const pack = record?.units?.find((u) => u.unit === barcodes[0]?.unit);
		if (
			barcodes.length > 1 ||
			(barcodes.length && barcodes[0].unit !== record.stock_uom && (!pack || code === record.name))
		) {
			scan.setCustomValidity("تحقّق من وحدة الباركود.");
			scan.reportValidity();
			return;
		}
		const increment = pack?.factor || "1";
		if (item && (item.dataset.pack || record?.stock_uom) !== (pack?.unit || record?.stock_uom)) {
			scan.setCustomValidity("استخدم سطرًا مستقلًا لكل وحدة بيع.");
			scan.reportValidity();
			return;
		}
		if (item) {
			const qty = item.closest("fieldset").querySelector("[name=qty]");
			try {
				qty.value = money(units(number(qty.value)) + units(increment)).replace(/\.?0+$/, "");
			} catch {
				qty.focus();
				return;
			}
		} else {
			item = fields.find((f) => !f.value);
			if (!item) {
				append();
				item = rows.lastElementChild.querySelector("[name=code]");
			}
			item.value = matches[0].name;
			item.closest("fieldset").querySelector("[name=qty]").value = increment;
			item.dispatchEvent(new Event("change", { bubbles: true }));
			if (pack && pack.unit !== record.stock_uom) item.setPack(pack);
		}
		scan.value = "";
		scan.dispatchEvent(new Event("input", { bubbles: true }));
	};
}

export function priceOptions(item, party, day, unit = item?.stock_uom) {
	const prices = (item?.prices || []).filter(
		(p) =>
			(!p.uom || p.uom === unit) &&
			(!p.customer || p.customer === party) &&
			p.start <= day &&
			(!p.end || day <= p.end)
	);
	return prices.sort(
		(a, b) => Number(b.default) - Number(a.default) || Number(!!b.customer) - Number(!!a.customer)
	);
}
