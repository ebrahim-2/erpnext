// License: GNU General Public License v3. See license.txt

frappe.pages["business-day"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: "ملخص اليوم",
		single_column: true,
	});
	const content = $('<div class="p-3" dir="rtl" lang="ar" aria-live="polite">').appendTo(page.main);
	const sections = {
		sales: "المبيعات",
		purchases: "المشتريات",
		receipts: "المقبوضات",
		payments: "المدفوعات",
	};
	let company, posting_date;
	let generation = 0;
	company = page.add_field({
		fieldname: "company",
		label: "الشركة",
		fieldtype: "Link",
		options: "Company",
		default: frappe.defaults.get_user_default("Company"),
		change: refresh,
	});
	posting_date = page.add_field({
		fieldname: "posting_date",
		label: "تاريخ الترحيل",
		fieldtype: "Date",
		default: frappe.datetime.get_today(),
		change: refresh,
	});
	page.set_secondary_action("تحديث", refresh);
	$(wrapper).on("show", refresh);

	async function refresh() {
		const request = ++generation;
		const filters = { company: company?.get_value(), posting_date: posting_date?.get_value() };
		if (!filters.company || !filters.posting_date) {
			content.text("اختر الشركة والتاريخ لعرض الملخص.");
			return;
		}
		content.text("جارٍ تحميل الملخص…");
		try {
			const data = await frappe.xcall(
				"erpnext.accounts.page.business_day.business_day.get_overview",
				filters
			);
			if (request !== generation) return;
			content.empty();
			$("<h4>")
				.text(filters.company + " · " + frappe.datetime.str_to_user(filters.posting_date))
				.appendTo(content);
			if (!Object.keys(data).length) {
				content.text("لا تملك صلاحية عرض الفواتير أو سندات الدفع والقبض.");
				return;
			}
			$('<p class="text-muted">')
				.text("تظهر المستندات المعتمدة التي يمكنك الاطلاع عليها فقط. كل عملة على حدة.")
				.appendTo(content);
			const grid = $('<div class="row">').appendTo(content);
			for (const [key, label] of Object.entries(sections)) {
				if (data[key]) show_section(grid, label, data[key]);
			}
			if (data.sales || data.purchases) {
				$('<p class="text-muted">')
					.text("إجمالي الفواتير يشمل الضرائب والرسوم بعد خصم المرتجعات، بعملة الفاتورة.")
					.appendTo(content);
			}
			if (data.receipts) {
				$('<p class="text-muted">')
					.text(
						"المقبوضات والمدفوعات من سندات القبض والدفع بعملة الحساب المستلم أو الدافع. لا تشمل التحويلات الداخلية أو المبالغ المسددة داخل الفاتورة."
					)
					.appendTo(content);
			}
			const extras = $("<div>").appendTo(content);
			show_details(filters, request, extras);
			const links = $('<div class="d-flex flex-wrap">').appendTo(content);
			if (frappe.boot.allowed_pages?.includes("business-health"))
				links.append(
					frappe.ui.button({
						label: "صحة النشاط",
						onclick: () => frappe.set_route("business-health", { company: filters.company }),
					})
				);
			if (data.sales && frappe.boot.allowed_pages?.includes("debt-book")) {
				links.append(
					$(
						frappe.ui.button({
							label: "دفتر الديون",
							onclick: () => frappe.set_route("debt-book", { company: filters.company }),
						})
					).addClass("ml-2")
				);
			}
			if (
				frappe.boot.allowed_pages?.includes("my-money") &&
				frappe.model.can_read("Account") &&
				frappe.model.can_read("GL Entry")
			) {
				links.append(
					frappe.ui.button({
						label: "أموالي",
						onclick: () =>
							frappe.set_route("my-money", {
								company: filters.company,
								as_of: filters.posting_date,
							}),
					})
				);
			}
		} catch (error) {
			if (request === generation)
				content.text("تعذّر عرض الملخص. تحقّق من الاتصال والصلاحيات ثم أعد المحاولة.");
			console.error(error);
		}
	}

	async function show_details(filters, id, output) {
		try {
			const { profit, sales } = await frappe.xcall(
				"erpnext.accounts.page.business_day.business_day.details",
				filters
			);
			if (id !== generation) return;
			for (const r of sales || []) {
				if (r.currency)
					$("<p>")
						.text(
							"المسدّد داخل فواتير البيع " +
								format_currency(r.paid, r.currency) +
								" · الباقي قبل السندات المستقلة والتسويات " +
								format_currency(r.total - r.paid, r.currency) +
								" (دون المرتجعات)"
						)
						.appendTo(output);
			}
			if (profit) {
				$("<h5>").text("نتيجة اليوم حسب القيود المتاحة").appendTo(output);
				$("<p>")
					.text(
						"الإيرادات " +
							format_currency(profit.income, profit.currency) +
							" · المصروفات والتكلفة " +
							format_currency(profit.expenses, profit.currency) +
							" · الصافي " +
							format_currency(profit.net, profit.currency)
					)
					.appendTo(output);
			}
		} catch (e) {
			if (id === generation) output.text("تعذّر تحميل تفاصيل اليوم.");
			console.error(e);
		}
	}
	function show_section(grid, label, section) {
		const { doctype, filters, rows, currency_field } = section;
		const cell = $('<div class="col-md-6 mb-3">').appendTo(grid);
		$("<h5>").text(label).appendTo(cell);
		if (!rows.length) {
			$('<p class="text-muted">').text("لا توجد مستندات لهذا اليوم.").appendTo(cell);
			return;
		}
		for (const row of rows) {
			const currency = row[currency_field];
			const line = $(
				'<div class="d-flex flex-wrap justify-content-between align-items-center border-top py-2 gap-2">'
			).appendTo(cell);
			const info = $("<div>").appendTo(line);
			if (currency) {
				$("<strong>").text(format_currency(row.amount, currency)).appendTo(info);
				if (row.net != null) {
					$('<div class="text-muted small">')
						.text("الصافي قبل الضريبة " + format_currency(row.net, currency))
						.appendTo(info);
				}
			} else {
				$("<span>").text("عملة غير محددة، راجع المستندات").appendTo(info);
			}
			line.append(
				frappe.ui.button({
					label: "عرض المستندات (" + row.count + ")",
					onclick: () =>
						frappe.set_route("List", doctype, {
							...filters,
							[currency_field]: currency || ["is", "not set"],
						}),
				})
			);
		}
	}
};
