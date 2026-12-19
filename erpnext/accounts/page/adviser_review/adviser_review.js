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
	page.add_menu_item("مراجعة بيانات الافتتاح", () => reviewOpening(company.get_value()));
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
			for (const [doctype, label, caption] of [
				["Authorization Rule", "راجع حدود البيع والشراء ومستويات الاعتماد", "قواعد التفويض"],
				["Workflow", "راجع اعتماد تغيير أسعار الصرف والمرتجعات قبل الترحيل", "مسارات الموافقة"],
				["Branch Exchange Rate", "طابق أسعار الشراء والبيع لكل فرع", "أسعار الفروع"],
				["Price List", "تأكد من عملة قوائم الجملة والتجزئة", "قوائم الأسعار"],
				["Promotional Scheme", "راجع عروض الكميات المجانية عند الاتصال", "العروض"],
				["Role Profile", "راجع أدوار كل موظف قبل تسليم جهازه", "ملفات الأدوار"],
			]) {
				if (frappe.model.can_read(doctype)) action(row(label), caption, ["List", doctype]);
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

async function reviewOpening(company) {
	if (!company) return frappe.msgprint("اختر الشركة أولًا.");
	const method = "erpnext.accounts.page.adviser_review.opening_review.";
	const sheets = await frappe.xcall(method + "templates");
	let file;
	const dialog = new frappe.ui.Dialog({
		title: "مراجعة بيانات الافتتاح · " + company,
		fields: [
			{
				fieldname: "sheet",
				fieldtype: "Select",
				label: "نوع البيانات",
				options: Object.keys(sheets).join("\n"),
				reqd: 1,
				onchange: () => {
					if (file) {
						file.value = "";
						dialog.fields_dict.summary.$wrapper.empty();
					}
				},
			},
			{ fieldname: "input_area", fieldtype: "HTML" },
			{ fieldname: "summary", fieldtype: "HTML" },
		],
		primary_action_label: "فحص دون استيراد",
		async primary_action({ sheet }) {
			const target = dialog.fields_dict.summary.$wrapper.empty();
			const selected = file.files[0];
			if (!selected || selected.size > 2000000) return frappe.msgprint("اختر ملف CSV حتى مليوني بايت.");
			const text = await selected.text();
			const data = await frappe.xcall(method + "preview", { company, sheet, text });
			if (selected !== file.files[0]) return;
			const line = (msg) => $("<p>").text(msg).appendTo(target);
			line("السجلات " + data.count + " · الأخطاء " + data.errors + " · لم تُحفظ أي سجلات.");
			for (const [n, msg] of data.issues) line(n ? "السطر " + n + " · " + msg : msg);
			if (data.errors > 100) line("تظهر أول مئة مشكلة فقط.");
			if (!data.errors)
				for (const [code, label, n] of data.totals) line(label + " · " + n + " · " + code);
		},
	});
	const input = dialog.fields_dict.input_area.$wrapper;
	$("<p>")
		.text(
			"نموذج مراجعة فقط. استخدم قالب الاستيراد الأصلي بعد مطابقة المجاميع. لا تستورد الدين نفسه كرصيد وفاتورة."
		)
		.appendTo(input);
	file = $('<input type="file" accept=".csv" aria-label="ملف المراجعة">').appendTo(input)[0];
	file.onchange = () => dialog.fields_dict.summary.$wrapper.empty();
	dialog.set_secondary_action_label("تنزيل نموذج المراجعة");
	dialog.set_secondary_action(() => {
		const sheet = dialog.get_value("sheet");
		const link = document.createElement("a");
		link.download = sheet + ".csv";
		link.href = URL.createObjectURL(
			new Blob(["\ufeff" + sheets[sheet] + "\r\n"], { type: "text/csv;charset=utf-8" })
		);
		link.click();
		setTimeout(() => URL.revokeObjectURL(link.href), 1000);
	});
	dialog.show();
}
