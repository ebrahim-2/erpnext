import { money, product, units } from "./ledger.js";

const percentage = 100000000n;
const decimal = /^\d{1,12}(?:\.\d{1,6})?$/;
function check(ok, message = "راجع قيمة الخصم وقالب الضريبة وإجمالي الفاتورة.") {
	if (!ok) throw new RangeError(message);
}

// Native stock and variance GL lines must also balance in invoice currency.
export function divided(base, fx, precision = 6) {
	check(
		typeof fx.rate === "string" &&
			/^\d{1,9}(?:\.\d{1,9})?$/.test(fx.rate) &&
			Number.isInteger(precision) &&
			precision >= 0 &&
			precision <= 6
	);
	const [whole, part = ""] = fx.rate.split(".");
	const rate = BigInt(whole + part.padEnd(9, "0"));
	const scaled = base * 1000000000n;
	const unit = 10n ** BigInt(6 - precision);
	check(
		rate > 0n && scaled % (rate * unit) === 0n,
		"لا يمكن تحويل التكلفة المعيارية بدقة. راجع سعر الصرف."
	);
	return scaled / rate;
}

// Round a rational number of millionths directly to the currency precision.
// Keep the fractional remainder until the same point as the native controller.
function round(n, d, { precision, rounding }) {
	const unit = 10n ** BigInt(6 - precision);
	const size = unit * d;
	const magnitude = n < 0n ? -n : n;
	const q = magnitude / size;
	const twice = (magnitude % size) * 2n;
	const even = rounding === "even" || (rounding === "legacy" && precision === 0);
	const tieUp = even ? q % 2n === 1n : rounding !== "legacy" || n >= 0n;
	const up = twice > size || (twice === size && tieUp);
	return (n < 0n ? -unit : unit) * (up ? q + 1n : q);
}

export function taxAmounts(lines, adjustment, precision = 6, full = false) {
	const gross = lines.map((line) => product(line.qty, line.rate, precision));
	const subtotal = gross.reduce((n, value) => n + value, 0n);
	if (adjustment === undefined) return { net: gross, discount: 0n, taxes: [], total: subtotal };
	check(
		adjustment &&
			typeof adjustment.template === "string" &&
			Array.isArray(adjustment.rows) &&
			Boolean(adjustment.template) === Boolean(adjustment.rows.length) &&
			typeof adjustment.row_wise === "boolean" &&
			["even", "legacy", "commercial"].includes(adjustment.rounding) &&
			Number.isInteger(adjustment.precision) &&
			adjustment.precision >= 0 &&
			adjustment.precision <= precision &&
			typeof adjustment.subtotal === "string" &&
			decimal.test(adjustment.subtotal) &&
			typeof adjustment.discount === "string" &&
			decimal.test(adjustment.discount)
	);
	const original = units(adjustment.subtotal);
	const amount = units(adjustment.discount);
	check(
		subtotal > 0n &&
			(full ? subtotal === original : subtotal <= original) &&
			(amount || adjustment.template) &&
			amount < original &&
			round(amount, 1n, adjustment) === amount
	);
	const discount = round(amount * subtotal, original, adjustment);
	check(
		discount * original === amount * subtotal,
		"لا يمكن تقسيم خصم الفاتورة على هذه الكمية بدقة. راجع الكمية المرتجعة."
	);

	// Mirror ERPNext's accumulated discount allocation, including residual cents.
	let allocated = 0n;
	let accumulated = 0n;
	const net = gross.map((value) => {
		const target = value * (subtotal - discount);
		accumulated += target;
		let line = round(target, subtotal, adjustment);
		line += round(accumulated - (allocated + line) * subtotal, subtotal, adjustment);
		check(line > 0n && round(value, 1n, adjustment) === value);
		allocated += line;
		return line;
	});
	check(allocated === subtotal - discount);
	const taxes = [];
	let total = allocated;
	for (const row of adjustment.rows) {
		check(
			row &&
				typeof row.account === "string" &&
				row.account &&
				typeof row.rate === "string" &&
				decimal.test(row.rate) &&
				units(row.rate) > 0n
		);
		const rate = units(row.rate);
		const tax = adjustment.row_wise
			? net.reduce((n, value) => n + round(value * rate, percentage, adjustment), 0n)
			: round(allocated * rate, percentage, adjustment);
		if (tax) taxes.push({ account: row.account, amount: tax });
		total += tax;
	}
	return { net, discount, taxes, total };
}

export function taxTotal(lines, adjustment, precision = 6, full = false) {
	return taxAmounts(lines, adjustment, precision, full).total;
}

export function taxFields(panel, vault, sale, field, number) {
	const data = vault.state.data.taxes;
	if (!data) return () => undefined;
	const templates = data[sale ? "sale" : "purchase"];
	const choices = templates.map((t) => ({
		name: t.name,
		label: t.title + " · " + t.rows.map((r) => r.rate + "٪").join(" + "),
	}));
	const template = field(
		panel,
		"قالب الضريبة",
		"taxTemplate",
		choices,
		templates.find((t) => t.default)?.name
	);
	template.required = false;
	template.options[0].text = "دون ضريبة إضافية";
	template.parentElement.hidden = !choices.length;
	const discount = field(panel, "الخصم قبل الضريبة", "discount");
	discount.required = false;
	discount.placeholder = "مبلغ أو نسبة مثل ١٠٪";
	return (lines) => {
		const value = number(discount.value);
		const percent = /[%٪]$/.test(value);
		const raw = percent ? value.slice(0, -1).trim() : value || "0";
		check(decimal.test(raw), "أدخل الخصم كمبلغ أو نسبة مثل ١٠٪.");
		const selected = templates.find((t) => t.name === template.value);
		check(template.selectedIndex >= 0 && (!template.value || selected), "راجع قالب الضريبة.");
		if (!selected && !units(raw)) return;
		const subtotal = taxTotal(lines, undefined, data.precision);
		const amount = percent ? round(units(raw) * subtotal, percentage, data) : units(raw);
		check(
			amount < subtotal && (amount || !units(raw)) && round(amount, 1n, data) === amount,
			"أدخل خصمًا أقل من المجموع وبما يتوافق مع دقة العملة."
		);
		return {
			template: selected?.name || "",
			rows: selected ? structuredClone(selected.rows) : [],
			discount: money(amount, data.precision),
			subtotal: money(subtotal, data.precision),
			precision: data.precision,
			rounding: data.rounding,
			row_wise: data.row_wise,
		};
	};
}
