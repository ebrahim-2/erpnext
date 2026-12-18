// License: GNU General Public License v3. See license.txt

frappe.pages["my-money"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("My Money"),
		single_column: true,
	});
	const content = $('<div dir="rtl" lang="ar" class="p-3 text-right" aria-live="polite">').appendTo(
		page.main
	);
	let company, as_of;
	let generation = 0;
	company = page.add_field({
		fieldname: "company",
		label: __("الشركة"),
		fieldtype: "Link",
		options: "Company",
		default: frappe.defaults.get_user_default("Company"),
		change: refresh,
	});
	as_of = page.add_field({
		fieldname: "as_of",
		label: __("حتى تاريخ"),
		fieldtype: "Date",
		default: frappe.datetime.get_today(),
		change: refresh,
	});
	page.set_secondary_action(__("تحديث"), refresh);
	$(wrapper).on("show", async () => {
		const options = frappe.route_options;
		if (options?.company) {
			frappe.route_options = null;
			await company.set_value(options.company);
			if (options.as_of) await as_of.set_value(options.as_of);
		}
		refresh();
	});

	async function refresh() {
		const request = ++generation;
		const filters = { company: company?.get_value(), as_of: as_of?.get_value() };
		if (!filters.company || !filters.as_of) {
			content.text(__("اختر الشركة والتاريخ لعرض الأرصدة."));
			return;
		}
		content.text(__("جارٍ تحميل الأرصدة…"));
		try {
			const data = await frappe.xcall("erpnext.accounts.page.my_money.my_money.get_overview", filters);
			if (request !== generation) return;
			content.empty();
			actions(filters.company);
			accounts(data.accounts, filters);
			if (frappe.model.can_read("Remittance Record")) {
				remittances(data.remittances, filters.company);
			}
		} catch (error) {
			if (request === generation) {
				content.text(__("تعذّر عرض الأرصدة. تحقّق من الاتصال والصلاحيات ثم أعد المحاولة."));
			}
		}
	}

	function button(parent, label, action, style = "btn-default") {
		$('<button type="button" class="btn btn-sm ml-2 mb-2">')
			.addClass(style)
			.text(label)
			.on("click", action)
			.appendTo(parent);
	}

	function actions(company) {
		const bar = $('<div class="d-flex flex-wrap">').appendTo(content);
		if (frappe.model.can_create("Payment Entry")) {
			button(bar, __("سند قبض"), () =>
				frappe.new_doc("Payment Entry", { company, payment_type: "Receive", party_type: "Customer" })
			);
			button(bar, __("سند دفع"), () =>
				frappe.new_doc("Payment Entry", { company, payment_type: "Pay", party_type: "Supplier" })
			);
			button(bar, __("تحويل بين الحسابات"), () =>
				frappe.new_doc("Payment Entry", { company, payment_type: "Internal Transfer" })
			);
		}
		if (frappe.model.can_read("Bank Reconciliation Tool")) {
			button(bar, __("مطابقة البنك"), () =>
				frappe.set_route("Form", "Bank Reconciliation Tool", { company })
			);
		}
		if (frappe.model.can_create("Journal Entry")) {
			button(bar, __("تسجيل عمولة"), () =>
				frappe.new_doc("Journal Entry", { company, user_remark: __("عمولة تحويل") })
			);
		}
		if (frappe.model.can_create("Cashier Closing")) {
			button(bar, __("إقفال صندوق المبيعات"), () => frappe.new_doc("Cashier Closing"));
		}
		if (frappe.model.can_read("Cashbox Close")) {
			button(bar, "سجل الإقفالات", () => frappe.set_route("List", "Cashbox Close", { company }));
		}
		if (frappe.model.can_create("Mode of Payment")) {
			button(bar, "ربط محفظة", () =>
				frappe.new_doc("Mode of Payment", { type: "Phone" }, (doc) => {
					frappe.model.add_child(doc, "Mode of Payment Account", "accounts").company = company;
				})
			);
		}
		if (frappe.model.can_create("Remittance Record")) {
			button(bar, __("تسجيل حوالة"), () => frappe.new_doc("Remittance Record", { company }));
		}
	}

	function row(label, action) {
		const line = $(
			'<div class="d-flex flex-wrap justify-content-between align-items-center border-bottom py-2">'
		).appendTo(content);
		const info = $('<div class="text-break ml-2">').appendTo(line);
		button(info, label, action, "btn-link text-right p-0 text-wrap");
		const amount = $('<div class="text-nowrap">').appendTo(line);
		return { info, amount };
	}

	function accounts(records, filters) {
		$('<h4 class="mt-4">').text(__("الصناديق والبنوك والمحافظ")).appendTo(content);
		$('<p class="text-muted">')
			.text(__("الأرصدة بعملة كل حساب حتى التاريخ المحدد، حسب صلاحياتك والدفتر المالي الافتراضي."))
			.appendTo(content);
		$('<p class="text-muted">')
			.text(
				"تظهر كل محفظة بجانب حسابها المرتبط بطريقة دفع من نوع هاتف. إذا اشتركت محافظ في حساب واحد يظهر رصيد الحساب مجمّعًا."
			)
			.appendTo(content);
		if (!records.length) $("<p>").text(__("لا توجد حسابات متاحة.")).appendTo(content);
		for (const account of records) {
			const { info, amount } = row(account.name, () =>
				frappe.set_route("Form", "Account", account.name)
			);
			const type = account.account_type === "Cash" ? __("صندوق") : __("حساب بنكي");
			$('<div class="text-muted small">')
				.text(account.disabled ? type + " · " + __("معطّل") : type)
				.appendTo(info);
			$("<strong>").text(format_currency(account.balance, account.account_currency)).appendTo(amount);
			for (const wallet of account.wallets) {
				button(
					info,
					"محفظة · " + wallet,
					() => frappe.set_route("Form", "Mode of Payment", wallet),
					"btn-link p-0 text-wrap"
				);
			}
			const tools = $('<div class="d-flex flex-wrap mt-2">').appendTo(info);
			if (
				!account.disabled &&
				frappe.model.can_create("Cashbox Close") &&
				filters.as_of <= frappe.datetime.get_today()
			) {
				button(tools, "جرد وإقفال", () =>
					frappe.new_doc("Cashbox Close", {
						company: filters.company,
						account: account.name,
						posting_date: filters.as_of,
					})
				);
			}
			if (frappe.boot.allowed_reports?.["General Ledger"]) {
				button(tools, "حركة اليوم", () =>
					frappe.set_route("query-report", "General Ledger", {
						company: filters.company,
						account: [account.name],
						from_date: filters.as_of,
						to_date: filters.as_of,
					})
				);
			}
			if (!account.disabled && frappe.model.can_create("Payment Entry")) {
				button(tools, "تحويل من الحساب", () =>
					frappe.new_doc("Payment Entry", {
						company: filters.company,
						payment_type: "Internal Transfer",
						paid_from: account.name,
					})
				);
			}
			for (const close of account.closures) {
				const status = close.docstatus === 1 ? "معتمد" : "مسودة";
				const difference = close.difference
					? (close.difference > 0 ? "زيادة " : "عجز ") +
					  format_currency(Math.abs(close.difference), close.currency)
					: "مطابق";
				button(
					info,
					[close.shift_name, status, difference].join(" · "),
					() => frappe.set_route("Form", "Cashbox Close", close.name),
					"btn-link text-right p-0 text-wrap"
				);
				if (close.expected_amount !== account.balance)
					$('<div class="text-warning small">')
						.text("تغيّر الرصيد منذ الجرد. راجع حركة الحساب.")
						.appendTo(info);
			}
		}
	}

	function remittances(records, company) {
		$('<h4 class="mt-4">').text(__("آخر عشر حوالات")).appendTo(content);
		$('<p class="text-muted">')
			.text(__("تسجيل الحوالة للمتابعة فقط. لا يؤثر في الرصيد إلا بعد اعتماد سند منفصل."))
			.appendTo(content);
		if (!records.length) $("<p>").text(__("لا توجد حوالات حتى هذا التاريخ.")).appendTo(content);
		for (const entry of records) {
			const { info, amount } = row(entry.network + " · " + entry.reference_no, () =>
				frappe.set_route("Form", "Remittance Record", entry.name)
			);
			$('<div class="text-muted small">')
				.text(entry.direction + " · " + entry.status)
				.appendTo(info);
			$("<div>")
				.text(__("الإرسال") + " " + format_currency(entry.sent_amount, entry.sent_currency))
				.appendTo(amount);
			if (entry.received_amount) {
				$("<div>")
					.text(
						__("الاستلام") + " " + format_currency(entry.received_amount, entry.received_currency)
					)
					.appendTo(amount);
			}
		}
		const footer = $('<div class="mt-3">').appendTo(content);
		button(footer, __("كل حوالات الشركة"), () =>
			frappe.set_route("List", "Remittance Record", { company })
		);
	}
};
