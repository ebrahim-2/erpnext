// License: GNU General Public License v3. See license.txt

frappe.pages["adviser-review"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: "مراجعة التأسيس",
		single_column: true,
	});
	const body = $('<div class="p-3" lang="ar" dir="rtl" aria-live="polite">').appendTo(page.main);
	const labels = {
		default_currency: "العملة الأساسية",
		fiscal_year: "السنة المالية الحالية",
		default_receivable_account: "حساب العملاء",
		default_payable_account: "حساب الموردين",
		default_cash_account: "الصندوق الافتراضي",
		default_income_account: "حساب الإيرادات",
		default_expense_account: "حساب المصروفات",
		cost_center: "مركز التكلفة",
		default_warehouse: "المستودع الافتراضي للأنشطة التجارية",
	};
	const statuses = {
		ready: ["مضبوط", "green"],
		missing: ["غير محدد", "orange"],
		review: ["راجع الإعداد أو صلاحية الوصول", "orange"],
		restricted: ["لا تملك صلاحية التحقق", "gray"],
	};
	let request = 0;
	const company = page.add_field({
		fieldname: "company",
		label: "الشركة",
		fieldtype: "Link",
		options: "Company",
		get_query: () => ({ filters: { is_group: 0 } }),
		default: frappe.defaults.get_user_default("Company"),
		change: refresh,
	});
	page.set_secondary_action("تحديث", refresh);
	$(wrapper).on("show", refresh);

	function row(label) {
		const line = $('<div class="d-flex flex-wrap align-items-center border-bottom py-2">').appendTo(body);
		$('<div class="flex-grow-1 p-1">').text(label).appendTo(line);
		return line;
	}

	function action(line, label, route) {
		line.append(
			frappe.ui.button({
				label,
				variant: "subtle",
				onclick: () => {
					// Tree routes drop the third argument when converted to Desk URLs.
					if (route[0] === "Tree") frappe.route_options = route[2];
					return frappe.set_route(...route);
				},
			})
		);
	}

	async function refresh() {
		const id = ++request;
		const name = company.get_value();
		if (!name) {
			body.text("اختر الشركة لمراجعة إعداداتها.");
			return;
		}
		body.text("جارٍ التحقق من الإعدادات…");
		try {
			const { checks, currency } = await frappe.xcall(
				"erpnext.accounts.page.adviser_review.adviser_review.review",
				{ company: name }
			);
			if (id !== request) return;
			body.empty();
			$("<h5>").text(name).appendTo(body);
			$('<p class="text-muted">')
				.text("نتحقق من الإعدادات الافتراضية المتاحة لك. راجع ملاءمتها لنشاط الشركة قبل بدء العمل.")
				.appendTo(body);
			const currencyName = { YER: "ريال يمني قديم", YRN: "ريال يمني جديد" }[currency] || currency;
			for (const [field, label] of Object.entries(labels)) {
				const line = row(
					field === "default_currency" && currencyName ? label + " · " + currencyName : label
				);
				const [text, color] = statuses[checks[field]];
				$("<span>")
					.addClass("indicator-pill mx-1 " + color)
					.text(text)
					.appendTo(line);
				if (field === "fiscal_year") {
					if (frappe.model.can_read("Fiscal Year"))
						action(line, "السنوات المالية", ["List", "Fiscal Year"]);
				} else if (
					field === "default_currency" &&
					checks[field] === "review" &&
					frappe.model.can_read("Currency")
				) {
					action(line, "العملات", ["List", "Currency"]);
				} else if (checks[field] !== "ready") {
					action(line, "إعدادات الشركة", ["Form", "Company", name]);
				}
			}
			$('<h5 class="mt-4">').text("مراجعة يدوية").appendTo(body);
			action(row("راجع الحسابات والعملات المرتبطة بالشركة"), "إعدادات الشركة", [
				"Form",
				"Company",
				name,
			]);
			if (frappe.model.can_read("Account")) {
				action(row("راجع حسابات الصناديق لكل عملة"), "دليل الحسابات", [
					"Tree",
					"Account",
					{ company: name },
				]);
			}
			if (frappe.model.can_read("Currency Exchange")) {
				action(row("راجع أسعار الصرف عند التعامل بأكثر من عملة"), "أسعار الصرف", [
					"List",
					"Currency Exchange",
				]);
			}
			if (frappe.model.can_read("Journal Entry")) {
				action(row("طابق الأرصدة الافتتاحية مع مستندات الشركة"), "القيود الافتتاحية", [
					"List",
					"Journal Entry",
					{ company: name, is_opening: "Yes" },
				]);
			}
			if (frappe.model.can_read("Data Import")) {
				action(row("راجع استيراد العملاء والموردين والأصناف"), "استيراد البيانات", [
					"List",
					"Data Import",
				]);
			}
			if (frappe.model.can_read("User Permission")) {
				action(row("تحقّق من وصول الموظفين إلى الشركة"), "صلاحيات المستخدمين", [
					"List",
					"User Permission",
					{ allow: "Company", for_value: name },
				]);
			}
		} catch {
			if (id === request) body.text("تعذّرت المراجعة. تحقّق من الاتصال وصلاحية الوصول إلى الشركة.");
		}
	}
};
