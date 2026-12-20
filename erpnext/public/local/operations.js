import { units, money, converted, enqueue, withCurrency } from "./ledger.js";
export const operationModes = {
	remit: "تسجيل حوالة",
	exchange: "صرافة بين صندوقين",
	customerEdit: "تعديل اسم عميل",
	supplierEdit: "تعديل اسم مورّد",
	itemEdit: "تعديل اسم صنف",
	priceEdit: "تعديل سعر البيع",
};
const routes = {
	remit: "remittance-record",
	exchange: "journal-entry",
	customerEdit: "customer",
	supplierEdit: "supplier",
	itemEdit: "item",
	priceEdit: "item-price",
	photo: "file",
};
export const operationRoute = (b) => routes[b.mode];
// A receipt photo references its voucher for upload but never changes the balance.
export const isReceiptPhoto = (b) => b.task === "operation" && b.mode === "photo";
const cash = (a) => ["Cash", "Bank"].includes(a.account_type);
export function operationAllowed(data, m) {
	if (m === "exchange")
		return (
			data.books.permissions.journal && data.settlement?.rates.length && data.settlement.accounts.length
		);
	const v = data.operations?.[m];
	return Array.isArray(v) ? v.length > 0 : !!v;
}
function check(ok, msg = "راجع بيانات العملية.") {
	if (!ok) throw new RangeError(msg);
}
export function validateOperation(b) {
	check(Object.hasOwn(routes, b.mode) && b.task === "operation" && /^\d{4}-\d\d-\d\d$/.test(b.date));
	const text = (v) => typeof v === "string" && v.trim() && v.length <= 140 && !/[<>]/.test(v);
	if (b.mode === "remit")
		check(
			[b.network, b.reference, b.sender, b.receiver].every(text) &&
				["واردة", "صادرة"].includes(b.direction) &&
				/^[A-Z]{3}$/.test(b.code) &&
				units(b.amount) > 0n &&
				(!b.fee || units(b.fee) > 0n)
		);
	else if (b.mode === "photo")
		check(
			typeof b.source === "string" &&
				b.source &&
				typeof b.image === "string" &&
				b.image.length <= 2800000 &&
				Object.values(proofTypes).includes(b.voucher)
		);
	else
		check(
			b.mode.endsWith("Edit") &&
				[b.target, b.value, b.modified].every(text) &&
				(b.mode !== "priceEdit" || units(b.value) > 0n)
		);
}
export function operationLabel(b) {
	if (b.mode === "photo") return "مرفق خاص · " + b.source.slice(0, 8);
	if (b.mode === "remit") {
		const label =
			{ YER: "ر.ي.ق", YRN: "ر.ي.ج", SAR: "ريال سعودي", USD: "دولار أمريكي" }[b.code] || b.code;
		return [
			operationModes.remit,
			b.direction,
			b.network,
			b.reference,
			b.sender,
			b.receiver,
			withCurrency(b.amount, label),
			b.fee && "العمولة " + withCurrency(b.fee, label),
		]
			.filter(Boolean)
			.join(" · ");
	}
	return [operationModes[b.mode], b.target, b.value].join(" · ");
}
export function verifyOperation(state, b, today) {
	validateOperation(b);
	check(
		b.currency === state.data.currency &&
			b.actor === state.data.user &&
			b.company === state.data.company &&
			b.date <= today &&
			operationAllowed(state.data, b.mode)
	);
	if (b.mode === "remit") {
		check(
			!state.queue.some(
				(q) =>
					!q.resolved &&
					q.body.mode === "remit" &&
					q.body.network === b.network &&
					q.body.reference === b.reference
			),
			"رقم الحوالة مسجّل لهذه الشبكة."
		);
		return units(b.amount);
	}
	check(
		state.data.operations[b.mode].some((r) => r.name === b.target && r.modified === b.modified),
		"تغيّر السجل. راجع النسخة الجديدة."
	);
	check(
		!state.queue.some(
			(q) => !q.included && !q.resolved && q.body.mode === b.mode && q.body.target === b.target
		),
		"يوجد تعديل معلّق لهذا السجل."
	);
	return b.mode === "priceEdit" ? units(b.value) : 0n;
}
function exchangeRows(x, total, code) {
	const bought = x.side === "collection";
	return [true, false].map((foreign) => ({
		account: foreign ? x.foreign : x.base,
		account_currency: foreign ? x.code : code,
		account_amount: foreign ? x.amount : total,
		debit: foreign === bought ? total : "0",
		credit: foreign === bought ? "0" : total,
		party: "",
		party_type: "",
	}));
}
export function validateExchange(b, precision) {
	const x = b.exchange;
	check(
		b.kind === "journal" &&
			b.mode === "exchange" &&
			!b.original &&
			!b.settlement &&
			!b.fx &&
			x.foreign !== x.base &&
			["collection", "payment"].includes(x.side) &&
			typeof x.quote === "string" &&
			x.quote &&
			x.code !== b.currency &&
			units(x.amount) > 0n &&
			converted(units(x.amount), { rate: x.rate }, precision) === units(b.total) &&
			JSON.stringify(b.lines) === JSON.stringify(exchangeRows(x, b.total, b.currency))
	);
}
export function operationForm({ mode, panel, vault, field, number, date, currency, add }) {
	const { data } = vault.state;
	const f = (label, key, items, initial) => field(panel, label, key, items, initial);
	const text = (label, key) => {
		const v = f(label, key);
		v.inputMode = "text";
		v.maxLength = 140;
		return v;
	};
	if (mode === "exchange") {
		const base = f("صندوق عملة الشركة", "baseBox", data.books.accounts.filter(cash));
		const target = f(
			"صندوق العملة الأخرى",
			"foreignBox",
			data.settlement.accounts.filter(cash).map((a) => ({
				...a,
				label: a.name + " · " + (currency[a.account_currency] || a.account_currency),
			}))
		);
		const rates = data.settlement.rates;
		const select = f(
			"العملية وسعر الصرف",
			"quote",
			rates.map((r, i) => ({
				name: String(i),
				label: [
					r.kind === "collection" ? "شراء" : "بيع",
					currency[r.currency] || r.currency,
					r.rate,
					r.center,
					r.date,
				]
					.filter(Boolean)
					.join(" · "),
			}))
		);
		const amount = f("المبلغ بالعملة الأخرى", "foreignAmount");
		add(panel, "small", "تظهر نتيجة التحويل قبل التأكيد. يُسجّل القيد عند التأكيد فقط.");
		return () => {
			const r = rates[select.value];
			check(r && r.date <= date.value && (!r.expires || date.value < r.expires), "اختر سعرًا ساريًا.");
			const x = {
				side: r.kind,
				code: r.currency,
				rate: r.rate,
				quote: r.quote,
				center: r.center,
				base: base.value,
				foreign: target.value,
				amount: number(amount.value),
			};
			const total = money(
				converted(units(x.amount), { rate: x.rate }, data.books.precision),
				data.books.precision
			);
			return {
				mode,
				exchange: x,
				total,
				remark: [
					x.side === "collection" ? "شراء" : "بيع",
					withCurrency(x.amount, currency[x.code] || x.code),
					x.rate,
				].join(" · "),
				lines: exchangeRows(x, total, data.currency),
			};
		};
	}
	if (mode === "remit") {
		const dir = f(
			"نوع الحوالة",
			"direction",
			["واردة", "صادرة"].map((name) => ({ name })),
			"واردة"
		);
		const net = text("شبكة التحويل", "network"),
			ref = text("رقم الحوالة", "reference"),
			sender = text("المرسل", "sender"),
			receiver = text("المستلم", "receiver");
		const code = f(
			"عملة الإرسال",
			"sentCurrency",
			[data.currency, ...(data.fx?.currencies || [])].map((name) => ({
				name,
				label: currency[name] || name,
			})),
			data.currency
		);
		const amount = f("المبلغ المرسل", "sentAmount"),
			fee = f("العمولة", "fee");
		fee.required = false;
		add(panel, "small", "تُحفظ الحوالة للمتابعة والمطابقة دون تحريك أموال أو ترحيل قيد.");
		return () => ({
			task: "operation",
			mode,
			direction: dir.value,
			network: net.value.trim(),
			reference: ref.value.trim(),
			sender: sender.value.trim(),
			receiver: receiver.value.trim(),
			amount: number(amount.value),
			fee: fee.value && units(number(fee.value)) !== 0n ? number(fee.value) : "",
			code: code.value,
		});
	}
	const rows = data.operations[mode];
	const target = f(
		"السجل",
		"editTarget",
		rows.map((r) => ({
			name: r.name,
			label: [r.item || r.name, r.title, r.unit].filter(Boolean).join(" · "),
		}))
	);
	const value = mode === "priceEdit" ? f("السعر الجديد", "editValue") : text("الاسم الجديد", "editValue");
	target.onchange = () => {
		value.value = rows.find((r) => r.name === target.value)?.title || "";
	};
	return () => {
		const r = rows.find((v) => v.name === target.value);
		check(r && r.title !== value.value.trim(), "اختر السجل وعدّل القيمة.");
		return {
			task: "operation",
			mode,
			target: r.name,
			modified: r.modified,
			value: mode === "priceEdit" ? number(value.value) : value.value.trim(),
		};
	};
}
const proofTypes = {
	journal: "Journal Entry",
	sale: "Sales Invoice",
	purchase: "Purchase Invoice",
	payment: "Payment Entry",
	collection: "Payment Entry",
	remit: "Remittance Record",
};
export function evidenceAction(parent, q, { vault, notice, sync, render, today }) {
	const b = q.body,
		voucher = proofTypes[b.settlement ? "journal" : b.kind || b.mode];
	if (!voucher || b.original || q.resolved || !vault.state.data.operations?.photo) return;
	const label = document.createElement("label"),
		input = document.createElement("input");
	label.textContent = "إرفاق صورة إيصال";
	input.type = "file";
	input.accept = "image/png,image/jpeg";
	label.append(input);
	(parent.querySelector("details") || parent).append(label);
	input.onchange = async () => {
		const file = input.files[0];
		if (!file || input.disabled) return;
		input.disabled = true;
		try {
			check(
				["image/jpeg", "image/png"].includes(file.type) && file.size <= 2000000,
				"اختر صورة بصيغة JPEG أو PNG حتى ٢ ميغابايت."
			);
			const data = await new Promise((resolve, reject) => {
				const reader = new FileReader();
				reader.onload = () => resolve(reader.result);
				reader.onerror = reject;
				reader.readAsDataURL(file);
			});
			const body = {
				task: "operation",
				mode: "photo",
				operation: crypto.randomUUID(),
				actor: b.actor,
				company: b.company,
				date: today(),
				currency: vault.state.data.currency,
				voucher,
				source: b.operation,
				image: data.split(",")[1],
			};
			validateOperation(body);
			await vault.commit((s) => enqueue(s, body), true);
			render();
			sync();
		} catch (err) {
			input.disabled = false;
			notice(err instanceof RangeError ? err.message : "تعذّر حفظ الصورة.");
		}
	};
}
