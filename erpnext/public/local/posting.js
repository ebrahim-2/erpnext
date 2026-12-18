import { invoiceStock, verifyInvoiceStock } from "./inventory.js";
import { capture, refill } from "./recovery.js";
import { masterDirectory, masterName, translatedMasterRef } from "./masters.js";
import {
	setDependencies,
	enqueue,
	active,
	entries,
	titles,
	validate,
	units,
	product,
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
	expense: "تسجيل مصروف",
	transfer: "تحويل بين صندوقين أو حسابين",
	advance: "قبض من عميل على الحساب",
	pay: "دفع لمورّد على الحساب",
};
const cash = (a) => ["Cash", "Bank"].includes(a.account_type);
const kindOf = (mode) => (Object.hasOwn(titles, mode) ? mode : "journal");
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
			if (
				queue.some(
					(q) =>
						q.body.task === "return" &&
						!q.included &&
						q.body.trade === (pay ? "purchase" : "sale") &&
						!q.resolved &&
						(q.body.source === r.source ||
							(r.against &&
								queue.some(
									(v) => v.body.operation === q.body.source && v.invoice === r.against
								)))
				)
			)
				return;
			const relevant = queue.filter(
				(q) =>
					(q.body.against &&
						q.body.against === r.against &&
						(pay ? q.body.kind === "payment" : q.body.kind !== "payment")) ||
					(q.body.source && q.body.source === r.source)
			);
			if (relevant.some((q) => !q.invoice && !q.resolved)) return;
			const remaining =
				units(r.outstanding) - relevant.filter(active).reduce((v, q) => v + units(q.body.amount), 0n);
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
			if (q.body.kind !== (pay ? "purchase" : "sale") || q.body.original || !active(q) || reversed(q))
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
	function journal() {
		const rows = add(panel, "div");
		const options = accounts((a) => journalTypes.has(a.account_type));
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
	function trade(sale) {
		const { defaults } = books();
		const party = field(panel, sale ? "العميل" : "المورّد", "party", parties(sale));
		const control = field(
			panel,
			"حساب الطرف",
			"control",
			accounts((a) => a.account_type === (sale ? "Receivable" : "Payable")),
			sale ? defaults.receivable : defaults.payable
		);
		const items = sale ? directory().items : directory().buy_items;
		const stockData = vault.state.data.inventory;
		const warehouses = stockData?.can_move
			? stockData.warehouses.filter(
					(w) =>
						!books().perpetual || ((sale || defaults.expense) && books().warehouse_accounts?.[w])
			  )
			: [];
		let warehouse;
		const selectedWarehouse = () => warehouse?.value || "";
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
			let current, stocked;
			line.updateAccount = () => {
				stocked = !sale && books().perpetual && current?.is_stock_item;
				account.disabled = account.parentNode.hidden = Boolean(stocked);
				stock.textContent = stocked
					? selectedWarehouse()
						? books().warehouse_accounts[selectedWarehouse()]
						: books().stock_account || "راجع حساب المخزون المستلم غير المفوتر."
					: "";
			};
			item.onchange = () => {
				current = items.find((r) => r.name === item.value);
				unit.textContent = current?.unit || current?.stock_uom || "";
				rate.value = sale && current?.reference != null ? String(current.reference) : "";
				line.updateAccount();
				estimate();
			};
			line.read = () => ({
				code: item.value,
				qty: number(qty.value),
				unit: current?.stock_uom,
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
		add(
			panel,
			"p",
			"فاتورة آجلة بالسعر النهائي دون ضرائب أو خصومات إضافية. " +
				(warehouses.length
					? "اختر المستودع لتحديث المخزون بالفاتورة نفسها. لا تسجّل الحركة مرة أخرى."
					: "لا تُحدّث هذه الفاتورة المخزون.")
		);
		return () => {
			if (warehouse.selectedIndex < 0)
				throw new RangeError("لم يعد المستودع متاحًا. اختر مستودعًا آخر أو اختر عدم تحديث المخزون.");
			const lines = Array.from(rows.children, (r) => r.read());
			const sum = lines.reduce((v, r) => v + product(r.qty, r.rate, books().precision), 0n);
			return {
				party: party.value,
				control: control.value,
				lines,
				...(selectedWarehouse()
					? {
							stock: invoiceStock(
								vault.state,
								sale ? "sale" : "purchase",
								selectedWarehouse(),
								lines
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
		candidate;
	function build() {
		panel.replaceChildren();
		el("inputError").textContent = el("estimate").textContent = "";
		const mode = selector.value;
		if (!mode) return;
		if (mode === "sale" || mode === "purchase") read = trade(mode === "sale");
		else if (["payment", "collection"].includes(mode)) read = receipt(mode === "payment");
		else {
			const lines = mode === "journal" ? journal() : simple(mode);
			const remark = field(panel, "البيان", "remark", null, mode === "journal" ? "" : modes[mode]);
			remark.maxLength = 500;
			remark.inputMode = "text";
			read = () => ({ lines: lines(), remark: remark.value.trim() });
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
			} else el("estimate").textContent = "الإجمالي " + display(units(b.total || b.amount));
		} catch {
			el("estimate").textContent = "";
		}
	}
	function verify(b) {
		const info = books(),
			action = (b.original ? "cancel_" : "") + b.kind;
		if (
			!info.permissions[action] ||
			b.company !== vault.state.data.company ||
			b.currency !== info.currency ||
			!info.from_date ||
			b.date < info.from_date ||
			b.date > today() ||
			b.date > info.to_date ||
			info.closed.some((c) => c.kind === b.kind && b.date >= c.from_date && b.date <= c.to_date)
		)
			throw new RangeError("راجع الصلاحية وتاريخ الترحيل والفترة المحاسبية.");
		const total = validate(b, info.precision);
		if (b.stock) verifyInvoiceStock(vault.state, b);
		const changes = new Map();
		function accumulate(line) {
			changes.set(
				line.account,
				(changes.get(line.account) || 0n) + units(line.debit) - units(line.credit)
			);
		}
		for (const l of entries(b)) accumulate(l);
		for (const q of vault.state.queue.filter(active))
			for (const l of entries(q.body)) if (changes.has(l.account)) accumulate(l);
		for (const [name, delta] of changes) {
			const a = info.accounts.find((r) => r.name === name);
			if (!a) throw new RangeError("تحقّق من صلاحية الحساب وعملته.");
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
		el("postError").textContent = "";
		el("previewTitle").textContent = (b.original ? "عكس " : "") + titles[b.kind] + " · " + display(total);
		el("previewDetail").textContent = [
			b.company,
			b.date,
			masterName(vault.state, b.party || b.customer || b.supplier),
			b.remark,
			b.against || b.source?.slice(0, 8),
			b.original?.slice(0, 8),
		]
			.filter(Boolean)
			.join(" · ");
		const out = el("breakdown");
		out.replaceChildren();
		for (const r of entries(b))
			row(
				out,
				r.account,
				masterName(vault.state, r.party),
				units(r.debit) > 0n ? "مدين " + r.debit : "دائن " + r.credit
			);
		if (b.stock) {
			add(out, "strong", (b.kind === "sale" ? "صرف من " : "استلام في ") + b.stock.warehouse);
			for (const l of b.lines) {
				const before = units(b.stock.before[l.code]);
				const after = before + (b.kind === "sale" ? -1n : 1n) * units(l.qty);
				row(
					out,
					masterName(vault.state, l.code),
					"قبل الحركة " + b.stock.before[l.code],
					"بعد الحركة " + money(after).replace(/\.?0+$/, "")
				);
			}
			if (b.kind === "sale" && books().perpetual)
				add(out, "small", "تُحتسب تكلفة البضاعة المباعة في النظام بعد المزامنة وفق تقييم المخزون.");
		} else if (!b.original && ["sale", "purchase"].includes(b.kind)) {
			add(out, "small", "فاتورة دون تحديث المخزون.");
		}
		el("confirmPost").textContent = b.original ? "تأكيد العكس" : "تأكيد الترحيل";
		dialog.showModal();
	}
	selector.onchange = build;
	form.oninput = estimate;
	form.onsubmit = (e) => {
		e.preventDefault();
		try {
			preview({ ...base(kindOf(selector.value)), ...read() });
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
				verifyInvoiceStock(s, b);
				if (s.queue.some((q) => q.body.operation === b.operation))
					throw new RangeError("سُجلت العملية سابقًا.");
				enqueue(s, b, b.original ? null : "posting");
			}, true);
		} catch (err) {
			el("postError").textContent =
				err instanceof RangeError
					? err.message
					: "تعذّر حفظ القيد على الجهاز. تحقّق من المساحة المتاحة.";
			return;
		} finally {
			el("confirmPost").disabled = el("backToForm").disabled = false;
			el("confirmPost").textContent = b.original ? "تأكيد العكس" : "تأكيد الترحيل";
		}
		candidate = null;
		dialog.close();
		if (!b.original) build();
		render();
		tab("history");
		notice("تم الترحيل على الجهاز. تابع حالة الاعتماد في السجل.");
		sync();
	};
	function refresh() {
		const data = books();
		const modesAllowed = data?.can_read_ledger
			? Object.keys(modes).filter((m) => data.permissions[kindOf(m)])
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
			vault.state.data.versions?.items,
			vault.state.data.versions?.customers,
			vault.state.data.inventory?.warehouses,
			vault.state.data.inventory?.can_move,
			data.warehouse_accounts,
			data.suppliers?.map((r) => r.name),
			data.buy_items?.map((r) => r.name),
			vault.state.queue
				.filter((q) => q.body.task === "master" && !q.included)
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
				(value) => translatedMasterRef(vault.state, value)
			);
			if (!restored) notice("تغيّرت بعض الخيارات. راجع بيانات العملية قبل الترحيل.");
		}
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
		const label = (b.original ? "عكس " : "") + titles[kind] + " · " + (q.invoice || short(b));
		const state = q.resolved
			? "تمت المعالجة يدويًا"
			: q.review
			? "تحتاج إلى مراجعة"
			: q.blocked
			? "بانتظار معالجة الأصل"
			: q.invoice
			? "معتمد في النظام"
			: "مرحّل محليًا";
		const detail = [
			b.date,
			b.remark || masterName(vault.state, b.party || b.customer || b.supplier),
			b.against || b.source?.slice(0, 8),
			b.original?.slice(0, 8),
			withCurrency(money(validate(b), 6).replace(/\.?0+$/, ""), currency[b.currency] || b.currency),
		]
			.filter(Boolean)
			.join(" · ");
		const item = row(
			parent,
			label,
			detail,
			state,
			q.invoice ? "accepted" : q.review ? "review" : "pending"
		);
		const expand = add(item, "details");
		add(expand, "summary", "تفاصيل القيد");
		add(expand, "small", b.operation);
		if (b.stock)
			add(
				expand,
				"small",
				"المستودع · " + b.stock.warehouse + " · الإرجاع والإلغاء من الفاتورة في النظام."
			);
		if (b.lines && kind !== "journal")
			for (const l of b.lines)
				add(expand, "small", masterName(vault.state, l.code) + " · " + l.qty + " × " + l.rate);
		for (const l of entries(b))
			add(
				expand,
				"small",
				[
					l.account,
					masterName(vault.state, l.party),
					units(l.debit) > 0n ? "مدين " + l.debit : "دائن " + l.credit,
				]
					.filter(Boolean)
					.join(" · ")
			);
		const actions = add(item, "div");
		returns.offer(q, actions);
		if (q.invoice) {
			const link = add(actions, "a", "فتح");
			link.href = "/desk/" + routes[kind] + "/" + encodeURIComponent(q.invoice);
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
			!vault.state.queue.some(
				(r) => r.body.task === "return" && r.body.source === b.operation && !r.resolved
			)
		) {
			button(actions, "عكس القيد", () => {
				try {
					if (
						["sale", "purchase"].includes(kind) &&
						vault.state.queue.some(
							(v) =>
								!v.resolved &&
								!v.body.original &&
								(v.body.source === b.operation ||
									(q.invoice && v.body.against === q.invoice)) &&
								!reversed(v)
						)
					)
						throw new RangeError("اعكس السند المرتبط أولًا.");
					preview({ ...base(kind), date: today(), original: b.operation, reversing: entries(b) });
				} catch (err) {
					notice(err.message);
				}
			});
		}
	}
	return { refresh, history, build };
}
