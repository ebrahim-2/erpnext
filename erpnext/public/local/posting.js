import { priceOptions, verifyPacks } from "./pos.js";
import { scanItem, cashInputs, cashboxes, cashSummary, verifyCash } from "./pos.js";
import { orderDetails, orderModes, orderForm, verifyOrder } from "./orders.js";
import {
	isReceiptPhoto,
	operationModes,
	operationAllowed,
	operationForm,
	operationLabel,
	verifyOperation,
} from "./operations.js";
import { checkCredit } from "./debts.js";
import { ruleFor } from "./approval.js";
import { estimatedMovement } from "./valuation.js";
import { translatedBatchRef } from "./tracking.js";
import { settlementForm, verifySettlement } from "./settlement.js";
import { taxFields, taxTotal, taxAmounts } from "./taxes.js";
import { trackingFields, trackingLabel } from "./tracking.js";
import { stockCatalog, invoiceStock, verifyInvoiceStock } from "./inventory.js";
import { capture, refill } from "./recovery.js";
import { masterDirectory, masterName, translatedMasterRef } from "./masters.js";
import {
	converted,
	accountDelta,
	controlAmount,
	tradeAmount,
	setDependencies,
	enqueue,
	active,
	entries,
	titles,
	validate,
	units,
	money,
	routes,
	withCurrency,
} from "./ledger.js";
const journalTypes = new Set([
	"",
	"Bank",
	"Cash",
	"Receivable",
	"Payable",
	"Current Asset",
	"Current Liability",
	"Direct Expense",
	"Direct Income",
	"Equity",
	"Expense Account",
	"Income Account",
	"Indirect Expense",
	"Indirect Income",
	"Liability",
	"Cost of Goods Sold",
]);
const modes = {
	...titles,
	...orderModes,
	...operationModes,
	pos: "بيع نقدي سريع",
	settleCustomer: "قبض بعدة عملات",
	settleSupplier: "دفع بعدة عملات",
	expense: "تسجيل مصروف",
	opening: "أرصدة افتتاحية للعملاء والمورّدين",
	transfer: "تحويل بين صندوقين أو حسابين",
	advance: "قبض من عميل على الحساب",
	pay: "دفع لمورّد على الحساب",
};
const cash = (a) => ["Cash", "Bank"].includes(a.account_type);
const kindOf = (mode) => (mode === "pos" ? "sale" : Object.hasOwn(titles, mode) ? mode : "journal");
function add(parent, tag, text = "") {
	const node = document.createElement(tag);
	node.textContent = text;
	parent.append(node);
	return node;
}
function button(parent, title, click) {
	const node = add(parent, "button", title);
	node.type = "button";
	node.onclick = click;
	return node;
}
function field(parent, label, name, items, initial = "") {
	const node = add(add(parent, "label", label), items ? "select" : "input");
	node.name = name;
	node.required = true;
	if (items) {
		node.add(new Option(items.length ? "اختر" : "لا توجد خيارات متاحة", ""));
		for (const r of items) node.add(new Option(r.label || r.name, r.name));
	} else {
		node.autocomplete = "off";
		node.inputMode = "decimal";
		node.maxLength = 19;
	}
	node.value = initial;
	return node;
}
function pair(parent) {
	const p = add(parent, "div");
	p.className = "pair";
	return p;
}
const short = (body) => body.operation.slice(0, 8);
export function purchaseHistory({ data, queue }, item, supplier, day) {
	if (!item?.name || !supplier || !data.books.permissions.purchase) return [];
	const rows = [];
	const reversed = new Set(queue.filter((q) => q.body.original && active(q)).map((q) => q.body.original));
	// Pending prices are a reference only. A return or a reversal is never a new purchase.
	for (let i = queue.length - 1; i >= 0; i--) {
		const q = queue[i];
		const b = q.body;
		if (
			b.kind !== "purchase" ||
			b.original ||
			b.task ||
			!active(q) ||
			q.invoice ||
			reversed.has(b.operation) ||
			b.actor !== data.user ||
			b.company !== data.company ||
			b.party !== supplier ||
			(day && b.date > day)
		)
			continue;
		for (const line of b.lines) {
			if (line.code !== item.name) continue;
			rows.push([
				b.date,
				line.unit === item.stock_uom ? item.unit || line.unit : line.unit,
				line.rate,
				b.currency,
				true,
			]);
		}
	}
	for (const [vendor, date, unit, rate, code] of item.history || []) {
		if (vendor === supplier && (!day || date <= day)) rows.push([date, unit, rate, code, false]);
	}
	return rows.sort((a, b) => b[0].localeCompare(a[0])).slice(0, 30);
}

export function setupPosting({
	returns,
	vault,
	currency,
	row,
	el,
	number,
	today,
	notice,
	expired,
	render,
	tab,
	sync,
}) {
	const books = () => vault.state.data.books;
	const directory = () => masterDirectory(vault.state);
	const accounts = (filter) => books().accounts.filter(filter);
	const selector = el("kind"),
		panel = el("postFields"),
		form = el("postForm"),
		date = el("postDate");
	const dialog = el("confirmPosting");
	const display = (value) =>
		withCurrency(money(value, books().precision), currency[books().currency] || books().currency);
	function displayTrade(b) {
		if (b.mode === "remit") return withCurrency(b.amount, currency[b.code] || b.code);
		if (b.settlement)
			return (
				display(units(b.settlement.total)) +
				" · " +
				withCurrency(b.amount, currency[b.settlement.currency] || b.settlement.currency)
			);
		return b.fx
			? withCurrency(b.total, currency[b.currency] || b.currency) +
					" · " +
					display(units(b.fx.base_total))
			: display(units(b.total || b.amount));
	}
	function lineValue(body, line) {
		const debit = units(line.debit) > 0n;
		const raw = debit ? line.debit : line.credit;
		const foreign =
			body.fx && line.account === body.control && body.fx.account_currency === body.currency;
		const side = debit ? "مدين " : "دائن ";
		return (
			side +
			(body.fx || body.settlement ? display(units(raw)) : money(units(raw), books().precision)) +
			(line.account_currency && line.account_currency !== books().currency
				? " · " +
				  withCurrency(line.account_amount, currency[line.account_currency] || line.account_currency)
				: "") +
			(foreign ? " · " + withCurrency(body.total, currency[body.currency] || body.currency) : "")
		);
	}
	function canCancel(q, state = vault.state) {
		if (!q || q.hold || q.body.exchange || q.body.settlement || q.body.cash) return false;
		const b = q.body;
		if (!["sale", "purchase"].includes(b.kind)) return true;
		if (
			state.queue.some(
				(r) =>
					!r.resolved &&
					!isReceiptPhoto(r.body) &&
					(r.body.source === b.operation ||
						r.body.original === b.operation ||
						(q.invoice && r.body.against === q.invoice)) &&
					(r.body.task || r.body.kind || !r.invoice) &&
					!reversed(r)
			)
		)
			return false;
		if (!q.included) return true;
		const sale = b.kind === "sale";
		const due = (
			state.data.open_invoices || (sale ? state.data.collections?.due : state.data.payables)
		)?.find(
			(r) =>
				r.name === q.invoice &&
				(sale ? r.customer : r.supplier) === b.party &&
				(sale ? r.debit_to : r.credit_to) === b.control
		);
		return (
			due &&
			due.currency === b.currency &&
			(due.party_account_currency || due.currency) === (b.fx?.account_currency || b.currency) &&
			units(due.outstanding_amount) === controlAmount(b)
		);
	}
	const parties = (sale) =>
		(sale ? directory().customers : directory().suppliers)
			.filter((r) => !r.default_currency || r.default_currency === books().currency)
			.map((r) => ({ name: r.name, label: r.customer_name || r.supplier_name }));
	const reversed = (q) =>
		vault.state.queue.some((r) => r.body.original === q.body.operation && !r.resolved && !r.review);
	function dues(pay) {
		const list = [];
		const { queue, data } = vault.state;
		const known = new Set(books().accounts.map((a) => a.name));
		function append(r) {
			if (!known.has(r.control)) return;
			const origin =
				r.source ||
				queue.find((q) => q.invoice === r.against && q.body.kind === (pay ? "purchase" : "sale"))
					?.body.operation;
			const relevant = queue.filter(
				(q) =>
					(!q.included || q.hold) &&
					q.body.task !== "schedule" &&
					!isReceiptPhoto(q.body) &&
					!q.resolved &&
					(q.body.kind || q.body.task || !q.invoice) &&
					((r.against &&
						q.body.against === r.against &&
						(pay ? q.body.kind === "payment" : q.body.kind !== "payment")) ||
						(origin && (q.body.source === origin || q.body.original === origin)))
			);
			if (relevant.some((q) => q.review || q.blocked || q.body.task !== "return")) return;
			const remaining = units(r.outstanding) - relevant.reduce((n, q) => n + tradeAmount(q.body), 0n);
			if (remaining <= 0n) return;
			list.push({
				...r,
				outstanding: money(remaining, books().precision),
				name: r.against || r.source,
				label: r.label + " · " + display(remaining),
			});
		}
		for (const d of (pay ? data.payables : data.collections?.due) || []) {
			if (d.currency !== books().currency) continue;
			append({
				customer: pay ? d.supplier : d.customer,
				against: d.name,
				source: "",
				control: pay ? d.credit_to : d.debit_to,
				outstanding: String(d.outstanding_amount),
				label: (pay ? d.supplier_name : d.customer_name) + " · " + d.name,
				date: d.posting_date,
			});
		}
		for (const q of queue) {
			if (
				q.body.kind !== (pay ? "purchase" : "sale") ||
				q.body.original ||
				q.body.cash ||
				q.body.fx ||
				!active(q) ||
				reversed(q)
			)
				continue;
			const b = q.body;
			append({
				customer: b.party,
				against: "",
				source: b.operation,
				control: b.control,
				outstanding: b.total,
				label: masterName(vault.state, b.party) + " · محلي " + short(b),
				date: b.date,
			});
		}
		return list;
	}
	function simple(mode) {
		const defs = books().defaults;
		const amount = field(panel, "المبلغ", "value");
		const target =
			mode === "expense"
				? accounts((a) => a.root_type === "Expense" && journalTypes.has(a.account_type))
				: mode === "pay"
				? accounts((a) => a.account_type === "Payable")
				: accounts(cash);
		const debit = field(
			panel,
			mode === "expense" ? "حساب المصروف" : mode === "pay" ? "حساب الدائنين" : "إلى حساب",
			"debitAccount",
			target,
			mode === "expense"
				? defs.expense
				: mode === "pay"
				? defs.payable
				: mode === "advance"
				? defs.cash
				: ""
		);
		const credit = field(
			panel,
			mode === "advance" ? "حساب المدينين" : "من حساب",
			"creditAccount",
			mode === "advance" ? accounts((a) => a.account_type === "Receivable") : accounts(cash),
			mode === "advance" ? defs.receivable : defs.cash
		);
		const pay = mode === "pay",
			advance = mode === "advance";
		const party =
			advance || pay ? field(panel, pay ? "المورّد" : "العميل", "party", parties(advance)) : null;
		if (party) add(panel, "p", "دفعة على الحساب لا تخصّص لفاتورة بعينها. تتم المطابقة في النظام.");
		return () => [
			{
				account: debit.value,
				debit: number(amount.value),
				credit: "0",
				party_type: pay ? "Supplier" : "",
				party: pay ? party.value : "",
			},
			{
				account: credit.value,
				debit: "0",
				credit: number(amount.value),
				party_type: advance ? "Customer" : "",
				party: advance ? party.value : "",
			},
		];
	}
	function journal(opening = false) {
		const rows = add(panel, "div");
		const options = accounts(
			(a) =>
				journalTypes.has(a.account_type) &&
				(!opening || ["Asset", "Liability", "Equity"].includes(a.root_type))
		);
		function append() {
			if (rows.children.length >= 100) return;
			const line = add(rows, "fieldset");
			const account = field(line, "الحساب", "account", options);
			const target = add(line, "div");
			let type = "",
				party;
			account.onchange = () => {
				type =
					{ Receivable: "Customer", Payable: "Supplier" }[
						options.find((a) => a.name === account.value)?.account_type
					] || "";
				target.replaceChildren();
				party = type
					? field(
							target,
							type === "Customer" ? "العميل" : "المورّد",
							"party",
							parties(type === "Customer")
					  )
					: null;
			};
			const values = pair(line);
			const debit = field(values, "مدين", "debit"),
				credit = field(values, "دائن", "credit");
			debit.required = credit.required = false;
			line.read = () => ({
				account: account.value,
				debit: number(debit.value) || "0",
				credit: number(credit.value) || "0",
				party_type: type,
				party: party?.value || "",
			});
			button(line, "حذف السطر", () => {
				if (rows.children.length > 2) {
					line.remove();
					estimate();
				}
			});
		}
		append();
		append();
		button(panel, "إضافة سطر", append).dataset.addRow = "1";
		return () => Array.from(rows.children, (r) => r.read());
	}
	let refreshPurchases;
	const purchaseItems = () => new Map(directory().buy_items.map((row) => [row.name, row]));
	function trade(sale, pos = false) {
		const { defaults } = books();
		const fx = vault.state.data.fx,
			base = books().currency;
		const label = (code) => currency[code] || code;
		const fxAvailable = Boolean(fx?.currencies?.length);
		const code = field(
			panel,
			"عملة الفاتورة",
			"invoiceCurrency",
			[base, ...(fx?.currencies || [])].map((name) => ({ name, label: label(name) })),
			base
		);
		code.parentNode.hidden = pos || !fxAvailable;
		code.disabled = pos;
		const foreign = () => Boolean(code && code.value !== base);
		const exchange = add(panel, "div");
		const rateInput = field(exchange, "سعر الصرف", "conversionRate");
		const guidance = add(exchange, "small");
		const party = field(panel, sale ? "العميل" : "المورّد", "party", parties(sale));
		const control = field(
			panel,
			"حساب الطرف",
			"control",
			accounts((a) => a.account_type === (sale ? "Receivable" : "Payable")),
			sale ? defaults.receivable : defaults.payable
		);
		const mappings = new Map((fx?.[sale ? "customers" : "suppliers"] || []).map((p) => [p.name, p]));
		const canUse = (p) => p && p.can_fx !== false && [base, code.value].includes(p.currency);
		function selectControl() {
			if (!foreign()) return;
			const mapping = mappings.get(party.value);
			control.replaceChildren(new Option("اختر الطرف أولًا", ""));
			if (canUse(mapping)) {
				control.add(new Option(mapping.account + " · " + label(mapping.currency), mapping.account));
				control.value = mapping.account;
			}
		}
		function updateCurrency() {
			if (!code.value) {
				code.parentNode.hidden = false;
				exchange.hidden = rateInput.disabled = true;
				party.replaceChildren(new Option("اختر عملة متاحة", ""));
				return;
			}
			const active = foreign();
			exchange.hidden = rateInput.disabled = !active;
			rateInput.required = active;
			rateInput.value = "";
			const choices = active
				? (sale ? directory().customers : directory().suppliers)
						.filter(
							(p) =>
								canUse(mappings.get(p.name)) &&
								(!p.default_currency || [base, code.value].includes(p.default_currency))
						)
						.map((p) => ({ name: p.name, label: p.customer_name || p.supplier_name }))
				: parties(sale).filter(
						(p) => !mappings.has(p.name) || mappings.get(p.name).currency === base
				  );
			party.replaceChildren(
				new Option(choices.length ? "اختر" : "لا يوجد طرف متوافق مع العملة", ""),
				...choices.map((p) => new Option(p.label, p.name))
			);
			if (active) {
				const quotes = fx.quotes.filter(
					(r) =>
						(r.from_currency === code.value && r.to_currency === base) ||
						(r.to_currency === code.value && r.from_currency === base)
				);
				guidance.textContent = [
					"أدخل قيمة وحدة واحدة من " + label(code.value) + " بعملة " + label(base) + ".",
					...quotes.map((r) =>
						[
							r.cost_center,
							r.date,
							"من " + label(r.from_currency) + " إلى " + label(r.to_currency),
							"شراء " + r.buying_rate,
							"بيع " + r.selling_rate,
							r.stale && "سعر قديم",
						]
							.filter(Boolean)
							.join(" · ")
					),
				].join(" ");
				selectControl();
			} else {
				control.replaceChildren(
					new Option("اختر", ""),
					...accounts((a) => a.account_type === (sale ? "Receivable" : "Payable")).map(
						(a) => new Option(a.name, a.name)
					)
				);
				control.value = (sale ? defaults.receivable : defaults.payable) || "";
			}
			for (const input of panel.querySelectorAll("[name=rate]")) input.value = "";
			estimate();
		}
		party.onchange = selectControl;
		code.onchange = updateCurrency;
		exchange.hidden = true;
		rateInput.disabled = true;
		const items = sale ? directory().items : directory().buy_items;
		const stockData = vault.state.data.inventory;
		const warehouses =
			stockData?.can_invoice ?? stockData?.can_move
				? stockData.warehouses.filter(
						(w) =>
							!books().perpetual ||
							((sale || defaults.expense) && books().warehouse_accounts?.[w])
				  )
				: [];
		let warehouse;
		const selectedWarehouse = () => warehouse?.value || "";
		const scan = pos ? field(panel, "رمز الصنف أو الباركود", "scan") : null;
		const rows = add(panel, "div");
		function append() {
			if (rows.children.length >= 100) return;
			const line = add(rows, "fieldset");
			const item = field(
				line,
				"الصنف",
				"code",
				items.map((r) => ({ name: r.name, label: r.item_name + " · " + (r.local ? "محلي" : r.name) }))
			);
			const unit = add(line, "small");
			const choices = add(line, "div");
			const values = pair(line);
			const qty = field(values, "الكمية", "qty", null, "1"),
				rate = field(values, "سعر الوحدة", "rate");
			const account = field(
				line,
				sale ? "حساب الإيرادات" : "حساب التكلفة",
				"account",
				accounts((a) => a.root_type === (sale ? "Income" : "Expense")),
				sale ? defaults.income : defaults.expense
			);
			const stock = add(line, "small");
			const picks = trackingFields(line, () => vault.state);
			line.pick = picks.read;
			let current, stocked;
			line.updateAccount = () => {
				picks.show(
					stockCatalog(vault.state)?.items.find((i) => i.name === item.value),
					selectedWarehouse(),
					sale ? "sale" : "receipt"
				);
				stocked = !sale && books().perpetual && current?.is_stock_item;
				account.disabled = account.parentNode.hidden = Boolean(stocked);
				stock.textContent = stocked
					? selectedWarehouse()
						? books().warehouse_accounts[selectedWarehouse()]
						: books().stock_account || "راجع حساب المخزون المستلم غير المفوتر."
					: "";
			};
			if (!sale)
				line.refreshHistory = (catalog) => {
					for (const old of choices.querySelectorAll("[data-history]")) old.remove();
					for (const [day, uom, value, code, pending] of purchaseHistory(
						vault.state,
						catalog.get(item.value),
						party.value,
						date.value
					)) {
						const title = pending ? "شراء بانتظار المزامنة" : "شراء سابق";
						add(
							choices,
							"small",
							title + " · " + day + " · " + withCurrency(value, label(code)) + " / " + uom
						).dataset.history = "1";
					}
				};
			let suggested = "";
			function prices(reset = false) {
				choices.replaceChildren();
				const record = stockData?.items.find((r) => r.name === current?.name);
				for (const pack of record?.units || []) {
					if (pack.unit === record.stock_uom) continue;
					button(
						choices,
						"إضافة " + pack.label + " · " + pack.factor + " " + unit.textContent,
						() => {
							try {
								if (
									units(number(qty.value) || "0") > 0n &&
									(item.dataset.pack !== pack.unit ||
										units(item.dataset.packFactor) !== units(pack.factor))
								) {
									qty.setCustomValidity("ابدأ بكمية صفر لإضافة عبوة بسعرها المستقل.");
									qty.reportValidity();
									qty.oninput = () => qty.setCustomValidity("");
									return;
								}
								item.setPack(pack);
								qty.value = money(
									units(number(qty.value) || "0") + units(pack.factor)
								).replace(/\.?0+$/, "");
								qty.dispatchEvent(new Event("input", { bubbles: true }));
							} catch {
								qty.focus();
							}
						}
					);
				}
				if (!sale) line.refreshHistory(purchaseItems());
				const selected = record?.units?.find((u) => u.unit === item.dataset.pack);
				let options =
					sale && !foreign() ? priceOptions(current, party.value, date.value, selected?.unit) : [];
				if (selected && options.length) {
					const factor = units(selected.factor);
					options = options
						.map((p) => {
							const total = units(p.rate) * 1000000n;
							return total % factor === 0n ? { ...p, rate: money(total / factor) } : null;
						})
						.filter(Boolean);
					add(
						choices,
						"small",
						selected.label +
							" · " +
							(options.length
								? "سعر الوحدة محسوب من العبوة"
								: "راجع سعر الوحدة لتعذر القسمة بدقة")
					);
				} else if (selected && sale && !foreign())
					options = priceOptions(current, party.value, date.value);
				function price(p) {
					return !selected && p.default && !p.customer
						? String(current.reference ?? p.rate)
						: p.rate;
				}
				if (reset || !rate.value || (suggested && rate.value === suggested)) {
					suggested = options[0]?.default ? price(options[0]) : "";
					rate.value = suggested;
				}
				for (const p of options)
					button(choices, p.list + (p.customer ? " · سعر العميل" : "") + " · " + price(p), () => {
						rate.value = suggested = price(p);
						rate.dispatchEvent(new Event("input", { bubbles: true }));
					});
			}
			line.prices = prices;
			item.setPack = (pack) => {
				item.dataset.pack = pack.unit;
				item.dataset.packFactor = pack.factor;
				prices(true);
			};
			item.onchange = () => {
				delete item.dataset.pack;
				delete item.dataset.packFactor;
				qty.setCustomValidity("");
				current = items.find((r) => r.name === item.value);
				unit.textContent = current?.unit || current?.stock_uom || "";
				prices(true);
				if (!current?.prices && !foreign() && sale && current?.reference != null)
					rate.value = String(current.reference);
				line.updateAccount();
				estimate();
			};
			line.read = () => ({
				code: item.value,
				qty: number(qty.value),
				unit: current?.stock_uom,
				...(item.dataset.pack
					? { pack_unit: item.dataset.pack, pack_factor: item.dataset.packFactor }
					: {}),
				rate: number(rate.value),
				account: stocked
					? selectedWarehouse()
						? defaults.expense
						: books().stock_account
					: account.value,
			});
			button(line, "حذف الصنف", () => {
				if (rows.children.length > 1) {
					line.remove();
					estimate();
				}
			});
		}
		append();
		// A background sync can accept an invoice while another one is being edited.
		// Refresh only the references, preserving quantities, pack selections and typed rates.
		if (!sale)
			refreshPurchases = () => {
				const catalog = purchaseItems();
				for (const line of rows.children) line.refreshHistory(catalog);
			};
		const updatePrices = () => {
			for (const line of rows.children) line.prices();
			estimate();
		};
		party.addEventListener("change", updatePrices);
		code.addEventListener("change", updatePrices);
		date.onchange = updatePrices;
		if (scan) scanItem(scan, rows, items, stockCatalog(vault.state), append, number);
		button(panel, "إضافة صنف", append).dataset.addRow = "1";
		{
			warehouse = field(
				panel,
				sale ? "صرف البضاعة من" : "استلام البضاعة في",
				"invoiceWarehouse",
				warehouses.map((name) => ({ name }))
			);
			warehouse.required = false;
			warehouse.parentNode.hidden = !warehouses.length;
			warehouse.options[0].text = "دون تحديث المخزون";
			warehouse.onchange = () => {
				if (warehouse.selectedIndex < 0) warehouse.parentNode.hidden = false;
				for (const line of rows.children) line.updateAccount();
				estimate();
			};
		}
		const readTax = taxFields(panel, vault, sale, field, number);
		const readCash = pos ? cashInputs(panel, vault, field, number) : null;
		add(
			panel,
			"p",
			(pos ? "فاتورة نقدية مع سند قبض. " : "فاتورة آجلة. ") +
				(warehouses.length
					? "اختر المستودع لتحديث المخزون بالفاتورة نفسها. لا تسجّل الحركة مرة أخرى."
					: "لا تُحدّث هذه الفاتورة المخزون.")
		);
		return () => {
			if (!code.value) throw new RangeError("اختر عملة متاحة وراجع أسعار الأصناف.");
			if (warehouse.selectedIndex < 0)
				throw new RangeError("لم يعد المستودع متاحًا. اختر مستودعًا آخر أو اختر عدم تحديث المخزون.");
			const lines = Array.from(rows.children, (r) => r.read());
			const adjustment = readTax(lines);
			const sum = taxTotal(lines, adjustment, books().precision);
			const tracking = Object.fromEntries(
				Array.from(rows.children, (r, i) => [lines[i].code, r.pick()]).filter(([, pick]) => pick)
			);
			const extras = {};
			if (pos) extras.cash = readCash(sum);
			if (foreign()) {
				const mapping = mappings.get(party.value);
				if (!canUse(mapping) || mapping.account !== control.value)
					throw new RangeError("اختر طرفًا له حساب متوافق مع العملة.");
				extras.currency = code.value;
				const rate = number(rateInput.value);
				extras.fx = {
					rate,
					base_total: money(converted(sum, { rate }, books().precision), books().precision),
					base_currency: base,
					account_currency: mapping.currency,
				};
			}
			return {
				...extras,
				...(adjustment ? { adjustment } : {}),
				party: party.value,
				control: control.value,
				lines,
				...(selectedWarehouse()
					? {
							stock: invoiceStock(
								vault.state,
								sale ? "sale" : "purchase",
								selectedWarehouse(),
								lines,
								tracking,
								false,
								date.value
							),
					  }
					: {}),
				total: money(sum, books().precision),
			};
		};
	}
	function receipt(pay) {
		const options = dues(pay);
		const select = field(panel, "الفاتورة", "against", options);
		const info = add(panel, "small");
		const account = field(
			panel,
			"الصندوق",
			"cash",
			accounts((a) => a.account_type === "Cash"),
			books().defaults.cash
		);
		const amount = field(panel, pay ? "المبلغ المدفوع" : "المبلغ المقبوض", "amount");
		select.onchange = () => {
			const r = options.find((v) => v.name === select.value);
			info.textContent = r ? r.label : "";
			amount.value = "";
		};
		add(
			panel,
			"p",
			"تظهر هنا الفواتير المستحقة بعملة الشركة، بما فيها الفواتير المرحّلة على هذا الجهاز."
		);
		return () => {
			const r = options.find((v) => v.name === select.value);
			if (
				!r ||
				date.value < r.date ||
				!dues(pay).some((v) => v.name === r.name && v.outstanding === r.outstanding)
			)
				throw new RangeError("تغيّر الرصيد أو التاريخ. أعد اختيار الفاتورة.");
			const { against, source, control, customer, outstanding } = r;
			return {
				against,
				source,
				control,
				...(pay ? { supplier: customer } : { customer }),
				outstanding,
				account: account.value,
				amount: number(amount.value),
			};
		};
	}
	let read,
		signature = "",
		directoryVersion = "",
		candidate,
		reviewedRule;
	function build() {
		refreshPurchases = null;
		date.onchange = null;
		panel.replaceChildren();
		el("inputError").textContent = el("estimate").textContent = "";
		const mode = selector.value;
		if (!mode) return;
		if (Object.hasOwn(orderModes, mode))
			read = orderForm({ mode, panel, vault, field, button, add, number, date, estimate });
		else if (Object.hasOwn(operationModes, mode))
			read = operationForm({
				mode,
				panel,
				vault,
				field,
				button,
				add,
				number,
				date,
				estimate,
				currency,
			});
		else if (mode.startsWith("settle"))
			read = settlementForm({
				panel,
				vault,
				field,
				button,
				add,
				number,
				date,
				currency,
				estimate,
				pay: mode === "settleSupplier",
			});
		else if (mode === "pos") read = trade(true, true);
		else if (mode === "sale" || mode === "purchase") read = trade(mode === "sale");
		else if (["payment", "collection"].includes(mode)) read = receipt(mode === "payment");
		else {
			const lines = ["journal", "opening"].includes(mode) ? journal(mode === "opening") : simple(mode);
			const remark = field(panel, "البيان", "remark", null, mode === "journal" ? "" : modes[mode]);
			remark.maxLength = 500;
			remark.inputMode = "text";
			read = () => ({
				lines: lines(),
				remark: remark.value.trim(),
				...(mode === "opening" ? { opening: true } : {}),
			});
		}
	}
	function base(kind) {
		return {
			kind,
			operation: crypto.randomUUID(),
			actor: vault.state.data.user,
			company: vault.state.data.company,
			date: date.value,
			currency: books().currency,
		};
	}
	function estimate() {
		el("inputError").textContent = "";
		try {
			const b = read();
			if (b.lines && !b.total) {
				const debit = b.lines.reduce((v, l) => v + units(l.debit), 0n),
					credit = b.lines.reduce((v, l) => v + units(l.credit), 0n);
				el("estimate").textContent =
					"مدين " +
					display(debit) +
					" · دائن " +
					display(credit) +
					" · الفرق " +
					display(debit - credit);
			} else el("estimate").textContent = "الإجمالي " + displayTrade(b);
		} catch {
			el("estimate").textContent = "";
		}
	}
	function verify(b) {
		if (b.task === "order") return verifyOrder(vault.state, b, today());
		if (b.task === "operation") return verifyOperation(vault.state, b, today());
		const info = books(),
			kind = b.settlement ? "journal" : b.kind,
			action = (b.original ? "cancel_" : "") + kind;
		if (
			!info.permissions[action] ||
			(b.opening && !info.can_open) ||
			b.company !== vault.state.data.company ||
			(b.fx?.base_currency || b.currency) !== info.currency ||
			!info.from_date ||
			b.date < info.from_date ||
			b.date > today() ||
			b.date > info.to_date ||
			info.closed.some((c) => c.kind === kind && b.date >= c.from_date && b.date <= c.to_date)
		)
			throw new RangeError("راجع الصلاحية وتاريخ الترحيل والفترة المحاسبية.");
		if (b.original && !canCancel(vault.state.queue.find((q) => q.body.operation === b.original)))
			throw new RangeError("تغيّر رصيد الفاتورة أو وُجدت عملية مرتبطة بها. راجع السجل.");
		if (
			!b.original &&
			!b.settlement &&
			["collection", "payment"].includes(b.kind) &&
			!dues(b.kind === "payment").some(
				(r) =>
					r.source === b.source &&
					r.against === b.against &&
					r.customer === (b.customer || b.supplier) &&
					r.control === b.control &&
					r.outstanding === b.outstanding
			)
		)
			throw new RangeError("تغيّر الرصيد. أعد اختيار الفاتورة.");
		if (b.adjustment && !b.original) {
			const taxes = vault.state.data.taxes;
			const { template, rows, precision, rounding, row_wise } = b.adjustment;
			const selected = taxes?.[b.kind]?.find((t) => t.name === template);
			if (
				!taxes ||
				precision !== taxes.precision ||
				rounding !== taxes.rounding ||
				row_wise !== taxes.row_wise ||
				(template && JSON.stringify(selected?.rows) !== JSON.stringify(rows))
			)
				throw new RangeError("تغيّر قالب الضريبة أو إعدادات التقريب. راجع الفاتورة.");
		}
		if (b.settlement) verifySettlement(vault.state, b);
		if (b.exchange) {
			const x = b.exchange,
				current = vault.state.data.settlement;
			if (
				!current?.rates.some(
					(r) =>
						r.quote === x.quote &&
						r.currency === x.code &&
						r.rate === x.rate &&
						r.kind === x.side &&
						r.center === x.center &&
						r.date <= b.date &&
						(!r.expires || b.date < r.expires)
				) ||
				!current.accounts.some(
					(a) => a.name === x.foreign && a.account_currency === x.code && cash(a)
				) ||
				!info.accounts.some((a) => a.name === x.base && cash(a))
			)
				throw new RangeError("راجع عملة الصندوق وسعر الصرف.");
		}
		if (b.cash) verifyCash(vault.state, b);
		const total = validate(b, info.precision);
		if (!b.original && ["sale", "purchase"].includes(b.kind))
			verifyPacks(b.lines, vault.state.data.inventory);
		if (b.kind === "sale" && !b.original && !b.cash) checkCredit(vault.state, b);
		const fx = vault.state.data.fx;
		const currentParty =
			b.fx &&
			(b.kind === "sale" ? directory().customers : directory().suppliers).find(
				(r) => r.name === b.party
			);
		if (
			b.fx &&
			!b.original &&
			(!currentParty ||
				(currentParty.default_currency &&
					![info.currency, b.currency].includes(currentParty.default_currency)) ||
				!fx?.currencies.includes(b.currency) ||
				!fx[b.kind === "sale" ? "customers" : "suppliers"].some(
					(r) =>
						r.name === b.party &&
						r.account === b.control &&
						r.currency === b.fx.account_currency &&
						r.can_fx !== false
				))
		)
			throw new RangeError("تغيّرت العملة أو حساب الطرف. راجع الاختيار.");
		if (b.stock) verifyInvoiceStock(vault.state, b);
		const changes = new Map();
		function accumulate(body, line) {
			changes.set(line.account, (changes.get(line.account) || 0n) + accountDelta(body, line));
		}
		for (const l of entries(b)) accumulate(b, l);
		for (const q of vault.state.queue.filter(active))
			for (const l of entries(q.body)) if (changes.has(l.account)) accumulate(q.body, l);
		for (const [name, delta] of changes) {
			const a = [
				...info.accounts,
				...(fx?.accounts || []),
				...(vault.state.data.settlement?.accounts || []),
			].find((r) => r.name === name);
			if (!a) throw new RangeError("تحقّق من صلاحية الحساب وعملته.");
			if (b.opening && !["Asset", "Liability", "Equity"].includes(a.root_type))
				throw new RangeError("اختر حسابات الميزانية فقط للأرصدة الافتتاحية.");
			const balance = units(a.balance) + delta;
			if (
				(balance < 0n && a.balance_must_be === "Debit") ||
				(balance > 0n && a.balance_must_be === "Credit")
			)
				throw new RangeError("العملية تخالف شرط الرصيد لحساب " + name);
		}
		return total;
	}
	function preview(b) {
		if (expired()) return;
		const total = verify(b);
		candidate = b;
		reviewedRule = ruleFor(b, vault.state.data) ?? null;
		el("postError").textContent = "";
		el("previewTitle").textContent =
			b.task === "operation"
				? modes[b.mode]
				: (b.original ? "عكس " : "") +
				  (b.opening ? modes.opening : b.task ? modes[b.mode] : titles[b.kind]) +
				  " · " +
				  (b.fx || b.settlement ? displayTrade(b) : display(total));
		el("previewDetail").textContent = [
			b.company,
			b.date,
			masterName(vault.state, b.party || b.customer || b.supplier),
			b.cash && cashSummary(b, books().precision, currency),
			b.fx && "سعر الصرف " + b.fx.rate,
			b.remark,
			b.against || b.source?.slice(0, 8),
			b.original?.slice(0, 8),
		]
			.filter(Boolean)
			.join(" · ");
		const out = el("breakdown");
		out.replaceChildren();
		if (ruleFor(b, vault.state.data))
			add(out, "small", "طلب موافقة. لن تتغيّر الأرصدة حتى اعتماد المستند.");
		if (b.adjustment) {
			const { discount } = taxAmounts(b.lines, b.adjustment);
			if (discount)
				add(
					out,
					"small",
					"الخصم · " +
						withCurrency(money(discount, books().precision), currency[b.currency] || b.currency)
				);
		}
		if (b.task) add(out, "small", b.task === "order" ? orderDetails(b) : operationLabel(b));
		else
			for (const r of entries(b))
				row(out, r.account, masterName(vault.state, r.party), lineValue(b, r));
		if (b.stock) {
			add(
				out,
				"strong",
				((b.kind || b.trade) === "sale" ? "صرف من " : "استلام في ") + b.stock.warehouse
			);
			for (const l of b.lines) {
				const before = units(b.stock.before[l.code]);
				const after = before + ((b.kind || b.trade) === "sale" ? -1n : 1n) * units(l.qty);
				row(
					out,
					[
						masterName(vault.state, l.code),
						trackingLabel(
							b.stock.tracking?.[l.code],
							stockCatalog(vault.state)?.items.find((i) => i.name === l.code)
						),
					]
						.filter(Boolean)
						.join(" · "),
					"قبل الحركة " + b.stock.before[l.code],
					"بعد الحركة " + money(after).replace(/\.?0+$/, "")
				);
			}
			const estimate = estimatedMovement(vault.state, b, currency);
			if (estimate) add(out, "small", estimate);
		} else if (!b.original && ["sale", "purchase"].includes(b.kind)) {
			add(out, "small", "فاتورة دون تحديث المخزون.");
		}
		el("confirmPost").textContent = ruleFor(b, vault.state.data)
			? "حفظ طلب الموافقة"
			: b.original
			? "تأكيد العكس"
			: "تأكيد الترحيل";
		dialog.showModal();
	}
	selector.onchange = build;
	form.oninput = estimate;
	form.onsubmit = (e) => {
		e.preventDefault();
		try {
			const b = { ...base(kindOf(selector.value)), ...read() };
			if (b.task) delete b.kind;
			preview(b);
		} catch (err) {
			el("inputError").textContent = err.message;
		}
	};
	el("backToForm").onclick = () => dialog.close();
	dialog.oncancel = (event) => {
		if (el("confirmPost").disabled) event.preventDefault();
	};
	el("confirmPost").onclick = async () => {
		const b = candidate;
		if (!b || expired()) return;
		el("confirmPost").disabled = el("backToForm").disabled = true;
		el("confirmPost").textContent = "جارٍ الحفظ على الجهاز…";
		try {
			verify(b);
			await vault.commit((s) => {
				if (b.settlement) verifySettlement(s, b);
				if (b.task === "operation") verifyOperation(s, b, today());
				if (b.task === "order") verifyOrder(s, b, today());
				if (!b.original && ["sale", "purchase"].includes(b.kind))
					verifyPacks(b.lines, s.data.inventory);
				verifyInvoiceStock(s, b);
				if (s.queue.some((q) => q.body.operation === b.operation))
					throw new RangeError("سُجلت العملية سابقًا.");
				enqueue(s, b, b.original ? null : "posting", reviewedRule);
			}, true);
		} catch (err) {
			el("postError").textContent =
				err instanceof RangeError
					? err.message
					: "تعذّر حفظ القيد على الجهاز. تحقّق من المساحة المتاحة.";
			return;
		} finally {
			el("confirmPost").disabled = el("backToForm").disabled = false;
			el("confirmPost").textContent = ruleFor(b, vault.state.data)
				? "حفظ طلب الموافقة"
				: b.original
				? "تأكيد العكس"
				: "تأكيد الترحيل";
		}
		candidate = null;
		dialog.close();
		if (!b.original) build();
		render();
		tab("history");
		notice(
			ruleFor(b, vault.state.data)
				? "حُفظ طلب الموافقة على الجهاز."
				: b.task
				? "حُفظت العملية على الجهاز. تابع حالة المزامنة في السجل."
				: "تم الترحيل على الجهاز. تابع حالة الاعتماد في السجل."
		);
		sync();
	};
	function refresh() {
		const data = books();
		const modesAllowed = data?.can_read_ledger
			? Object.keys(modes).filter((m) =>
					Object.hasOwn(orderModes, m)
						? vault.state.data.orders?.includes(m)
						: Object.hasOwn(operationModes, m)
						? operationAllowed(vault.state.data, m)
						: (m !== "pos" || cashboxes(vault.state).length) &&
						  (m !== "opening" || data.can_open) &&
						  data.permissions[kindOf(m)] &&
						  (!m.startsWith("settle") || vault.state.data.settlement)
			  )
			: [];
		const visible = modesAllowed.length > 0;
		document.querySelector('[data-tab="posting"]').hidden = !visible;
		document.querySelector('[data-tab="ledger"]').hidden = !data?.can_read_ledger;
		if ((!visible && !el("posting").hidden) || (!data?.can_read_ledger && !el("ledger").hidden))
			tab("history");
		if (!visible) {
			signature = "";
			return;
		}
		el("postingInfo").textContent =
			(currency[data.currency] || data.currency) + " · آخر أرصدة مؤكدة " + data.as_of;
		const next = JSON.stringify([data.currency, modesAllowed]);
		const version = JSON.stringify([
			vault.state.data.versions?.fx,
			vault.state.data.versions?.taxes,
			vault.state.data.versions?.settlement,
			vault.state.data.versions?.operations,
			vault.state.data.versions?.items,
			vault.state.data.versions?.customers,
			vault.state.data.inventory?.warehouses,
			vault.state.data.inventory?.can_invoice ?? vault.state.data.inventory?.can_move,
			selector.value.startsWith("settle")
				? vault.state.queue.map((q) => [
						q.body.operation,
						q.invoice,
						q.review,
						q.resolved,
						q.hold,
						q.blocked,
						q.included,
				  ])
				: null,
			data.warehouse_accounts,
			data.suppliers?.map((r) => r.name),
			data.buy_items?.map((r) => r.name),
			vault.state.queue
				.filter((q) => ["master", "batch", "operation"].includes(q.body.task) && !q.included)
				.map((q) => [q.body.operation, q.invoice, q.review, q.resolved]),
		]);
		if (next !== signature) {
			signature = next;
			selector.replaceChildren(...modesAllowed.map((m) => new Option(modes[m], m)));
			date.value = today();
			build();
		} else if (directoryVersion !== version && !["collection", "payment"].includes(selector.value)) {
			const fields = capture(panel);
			build();
			const restored = refill(
				panel,
				fields,
				() => panel.querySelector("[data-add-row]")?.click(),
				(value, name) =>
					name === "batch"
						? translatedBatchRef(vault.state, value)
						: translatedMasterRef(vault.state, value)
			);
			if (!restored) notice("تغيّرت بعض الخيارات. راجع بيانات العملية قبل الترحيل.");
		}
		refreshPurchases?.();
		directoryVersion = version;
		date.min = data.from_date;
		date.max = today() < data.to_date ? today() : data.to_date;
		if (
			["payment", "collection"].includes(selector.value) &&
			!panel.querySelector("[name=amount]")?.value
		)
			build();
	}
	function history(q, parent, retry) {
		const b = q.body,
			kind = b.kind;
		const label =
			(b.original ? "عكس " : "") +
			(b.opening ? modes.opening : titles[kind]) +
			" · " +
			(q.invoice || short(b));
		const state = q.resolved
			? q.closed
				? "انتهت المراجعة دون ترحيل"
				: "تمت المعالجة يدويًا"
			: q.review
			? "تحتاج إلى مراجعة"
			: q.blocked
			? "بانتظار معالجة الأصل"
			: q.hold
			? q.invoice
				? "بانتظار الموافقة"
				: "طلب موافقة على الجهاز"
			: q.invoice
			? "معتمد في النظام"
			: "مرحّل محليًا";
		const detail = [
			b.date,
			b.cash && cashSummary(b, books().precision, currency),
			q.payment,
			b.remark || masterName(vault.state, b.party || b.customer || b.supplier),
			b.against || b.source?.slice(0, 8),
			b.original?.slice(0, 8),
			b.fx || b.settlement
				? displayTrade(b)
				: withCurrency(
						money(validate(b), 6).replace(/\.?0+$/, ""),
						currency[b.currency] || b.currency
				  ),
		]
			.filter(Boolean)
			.join(" · ");
		const item = row(
			parent,
			label,
			detail,
			state,
			q.invoice && !q.hold ? "accepted" : q.review ? "review" : "pending"
		);
		const expand = add(item, "details");
		add(expand, "summary", "تفاصيل القيد");
		add(expand, "small", b.operation);
		if (b.stock) add(expand, "small", "المستودع · " + b.stock.warehouse);
		if (b.lines && kind !== "journal")
			for (const l of b.lines)
				add(expand, "small", masterName(vault.state, l.code) + " · " + l.qty + " × " + l.rate);
		for (const l of entries(b))
			add(
				expand,
				"small",
				[l.account, masterName(vault.state, l.party), lineValue(b, l)].filter(Boolean).join(" · ")
			);
		const actions = add(item, "div");
		returns.offer(q, actions);
		if (q.invoice) {
			const link = add(actions, "a", "فتح");
			link.href =
				"/desk/" + routes[b.settlement ? "journal" : kind] + "/" + encodeURIComponent(q.invoice);
		}
		if ((q.review || q.blocked) && !q.resolved) {
			add(expand, "small", q.reason || "راجع القيد قبل إرساله للاعتماد.");
			expand.open = true;
			if (!q.blocked)
				button(actions, "مراجعة وإعادة الإرسال", () => {
					if (window.confirm("هل راجعت تفاصيل القيد وتريد إرساله للاعتماد؟")) retry(b.operation);
				});
			button(actions, "معالجة يدوية", async () => {
				if (
					!window.confirm(
						"بعد مراجعة السجلات، هل تريد إيقاف إرسال هذا القيد واستبعاده من النسخ الاحتياطية؟ لن يتغيّر أي مستند في النظام."
					)
				)
					return;
				await vault.commit((s) => {
					const current = s.queue.find((v) => v.body.operation === b.operation);
					if ((current.review || current.blocked) && !current.invoice) current.resolved = true;
					setDependencies(s.queue);
				});
				render();
			});
		}
		if (
			!b.original &&
			!b.stock &&
			!q.review &&
			!q.blocked &&
			!q.resolved &&
			books()?.permissions["cancel_" + kind] &&
			!reversed(q) &&
			canCancel(q) &&
			!vault.state.queue.some(
				(r) => r.body.task === "return" && r.body.source === b.operation && !r.resolved
			)
		) {
			button(actions, "عكس القيد", () => {
				try {
					const reversal = {
						...base(kind),
						date: today(),
						original: b.operation,
						reversing: entries(b),
					};
					if (b.adjustment) reversal.adjustment = structuredClone(b.adjustment);
					if (b.fx) {
						const { currency, fx, control, party, lines, total } = b;
						Object.assign(reversal, { currency, fx, control, party, lines, total });
					}
					preview(reversal);
				} catch (err) {
					notice(err.message);
				}
			});
		}
	}
	return { refresh, history, build };
}
