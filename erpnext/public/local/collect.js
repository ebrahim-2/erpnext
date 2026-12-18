import { enqueue, withCurrency } from "./ledger.js";

// Capture the original invoice balance and cash account. Only ERPNext can allocate and post.
export function setupCollections({ vault, number, today, notice, tab, render, sync, currency, expired }) {
	const el = (id) => document.getElementById(id);
	const select = el("against");
	const cash = el("cash");
	const amount = el("amount");
	const button = el("collect");
	const display = (value, code) =>
		withCurrency(
			Number(value).toLocaleString("en-US", { maximumFractionDigits: 6 }),
			currency[code] || code
		);
	const selected = () => vault.state.data.collections?.due.find((r) => r.name === select.value);

	function refreshAccount() {
		const r = selected();
		const account = cash.value;
		const previous = select.dataset.snapshot;
		const snapshot = r ? JSON.stringify([r.name, r.currency, r.outstanding_amount]) : "";
		if (snapshot !== previous) amount.value = "";
		select.dataset.snapshot = snapshot;
		const accounts = r
			? vault.state.data.collections.cash.filter((a) => a.account_currency === r.currency)
			: [];
		cash.replaceChildren(...accounts.map((a) => new Option(a.name, a.name, false, a.name === account)));
		const pending =
			r &&
			vault.state.queue.some(
				(q) =>
					!q.resolved &&
					((!q.invoice && q.body.kind !== "payment" && q.body.against === r.name) ||
						(q.body.task === "return" &&
							q.body.trade === "sale" &&
							!q.included &&
							vault.state.queue.some(
								(v) => v.invoice === r.name && v.body.operation === q.body.source
							)))
			);
		button.disabled = !r || !accounts.length || pending;
		el("remaining").textContent = r
			? r.customer_name +
			  " · " +
			  r.name +
			  " · المتبقي حسب آخر تحديث · " +
			  display(r.outstanding_amount, r.currency) +
			  (pending ? " · توجد عملية بانتظار المزامنة أو المراجعة" : "")
			: "";
	}

	function refresh() {
		const { data } = vault.state;
		const sales = document.querySelector('[data-tab="sale"]');
		const pay = document.querySelector('[data-tab="collection"]');
		sales.hidden = data.can_sell === false;
		pay.hidden = !data.collections;
		if (sales.hidden && !el("sale").hidden) tab(pay.hidden ? "history" : "collection");
		if (pay.hidden && !el("collection").hidden) tab("history");
		if (!data.collections) return;
		const current = select.value;
		const { due, limited } = data.collections;
		select.replaceChildren(
			new Option("اختر الفاتورة", ""),
			...due.map((r) => new Option(r.customer_name + " · " + r.name, r.name, false, r.name === current))
		);
		el("coverage").textContent =
			(limited ? "تظهر أول ٥٠٠ فاتورة حسب الاستحقاق. " : "") +
			(due.length
				? "يقتصر القبض على الفواتير التي تتطابق عملتها مع حساب العميل والصندوق."
				: "لا توجد فواتير مستحقة بعملة صندوق متاح.");
		refreshAccount();
	}
	select.onchange = refreshAccount;
	el("receipt").onsubmit = async (event) => {
		event.preventDefault();
		const r = selected();
		if (!r || button.disabled || expired()) return;
		if (!/^[0-9]{1,12}(\.[0-9]{1,6})?$/.test(String(r.outstanding_amount)))
			return notice("راجع رصيد هذه الفاتورة في النظام عند الاتصال.");
		const value = number(amount.value);
		if (
			!/^[0-9]{1,12}(\.[0-9]{1,6})?$/.test(value) ||
			Number(value) <= 0 ||
			Number(value) > r.outstanding_amount
		) {
			return notice("أدخل مبلغًا أكبر من صفر ولا يتجاوز المتبقي.");
		}
		const { data } = vault.state;
		const body = {
			actor: data.user,
			company: data.company,
			operation: crypto.randomUUID(),
			date: today(),
			customer: r.customer,
			currency: r.currency,
			against: r.name,
			account: cash.value,
			amount: value,
			outstanding: String(r.outstanding_amount),
		};
		button.disabled = true;
		try {
			await vault.commit((s) => enqueue(s, body, "collection"), true);
		} catch {
			button.disabled = false;
			return notice("لم يُحفظ القبض. تحقّق من مساحة التخزين ثم أعد المحاولة.");
		}
		select.value = "";
		notice("حُفظ طلب القبض على الجهاز. لا يتغير رصيد العميل إلا بعد اعتماد السند في النظام.");
		render();
		tab("history");
		sync();
	};
	return refresh;
}
