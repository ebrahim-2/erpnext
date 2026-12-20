// License: GNU General Public License v3. See license.txt

frappe.pages["adviser-review"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: "مراجعة التأسيس",
		single_column: true,
	});
	page.add_menu_item("مراجعة اليوم", () =>
		frappe.prompt(
			[
				{
					fieldname: "posting_date",
					fieldtype: "Date",
					label: "تاريخ المراجعة",
					reqd: 1,
					default: frappe.datetime.get_today(),
				},
			],
			async (values) => {
				const data = await frappe.xcall("erpnext.accounts.pilot_review.daily", {
					company: company.get_value(),
					...values,
				});
				const dialog = new frappe.ui.Dialog({
					title: "مراجعة اليوم",
					fields: [{ fieldname: "summary", fieldtype: "HTML" }],
				});
				const line = (msg) => $("<p>").text(msg).appendTo(dialog.fields_dict.summary.$wrapper);
				line("السندات المتاحة " + data.vouchers + " · ملاحظات " + data.issues.length);
				for (const row of data.issues) line(row.join(" · "));
				for (const row of data.exchange)
					line("صافي فروق الصرف · " + row.join(" · ") + " " + data.currency);
				if (data.backup) line("آخر نسخة خارجية · " + data.backup);
				for (const row of data.devices)
					line("جهاز · المستخدم وآخر اتصال والمعلّق وللمراجعة · " + row.join(" · "));
				for (const row of data.activity) line("نشاط المزامنة · " + row.join(" · "));
				dialog.show();
			},
			"مراجعة اليوم",
			"عرض"
		)
	);
	if (frappe.user.has_role("System Manager")) {
		page.add_menu_item("حدود الموظفين", () => frappe.set_route("List", "Local Operator Policy"));
		page.add_menu_item("أجهزة العمل", () => frappe.set_route("List", "Local Work Device"));
		page.add_menu_item("إعداد قوالب الأدوار", () =>
			frappe.confirm("إنشاء القوالب الناقصة فقط دون تعيين مستخدمين؟", async () => {
				await frappe.xcall("erpnext.accounts.local_control.prepare_roles");
				frappe.set_route("List", "Role Profile");
			})
		);
	}
	page.add_menu_item("مطابقة ملفات الافتتاح", () => reviewFiles(company.get_value()));
	if (frappe.user.has_role("System Manager"))
		page.add_menu_item("التراجع عن دفعة", () =>
			frappe.prompt(
				[
					{
						fieldname: "batch",
						fieldtype: "Link",
						options: "Opening Master Batch",
						label: "رقم الدفعة",
						reqd: 1,
					},
				],
				({ batch }) => {
					const name = company.get_value();
					frappe.confirm(
						"حذف سجلات الدفعة " +
							frappe.utils.escape_html(batch) +
							" غير المستخدمة وغير المعدّلة؟",
						async () => {
							await frappe.xcall(
								"erpnext.accounts.page.adviser_review.opening_review.undo_masters",
								{ batch, company: name }
							);
							frappe.show_alert("تم التراجع عن الدفعة");
						}
					);
				}
			)
		);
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
	page.add_menu_item("إعداد حسب النشاط", async () => {
		const selected = company.get_value();
		if (!selected) return frappe.msgprint("اختر الشركة أولًا.");
		const options = await setupCall("erpnext.accounts.page.adviser_review.industry_setup.options");
		if (!options) return;
		frappe.prompt(
			[
				{
					fieldname: "kind",
					fieldtype: "Select",
					label: "النشاط",
					reqd: 1,
					options: Object.keys(options).join("\n"),
				},
			],
			({ kind }) => {
				const dialog = new frappe.ui.Dialog({
					title: kind,
					fields: [{ fieldname: "links", fieldtype: "HTML" }],
				});
				for (const [doctype, label] of options[kind])
					if (frappe.model.can_read(doctype))
						$("<button type='button' class='btn btn-default m-1'>")
							.text(label)
							.on("click", () => {
								dialog.hide();
								frappe.set_route("List", doctype);
							})
							.appendTo(dialog.fields_dict.links.$wrapper);
				if (kind !== "تحويلات وصرافة" && frappe.model.can_create("Item")) {
					dialog.set_secondary_action_label("صنف حسب النشاط");
					dialog.set_secondary_action(() => industryItem(selected, kind, dialog));
				}
				if (kind !== "تحويلات وصرافة" && frappe.user.has_role("System Manager"))
					dialog.set_primary_action("معاينة إعداد النشاط", () =>
						previewIndustry(selected, kind, dialog)
					);
				dialog.show();
			},
			"خطوات الإعداد",
			"عرض"
		);
	});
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
			"للمعاينة فقط. اختر مطابقة ملفات الافتتاح لمراجعة الملفات معًا واستيرادها. لا تستورد الدين نفسه كرصيد وفاتورة."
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

function reviewFiles(company) {
	if (!company) return frappe.msgprint("اختر الشركة أولًا.");
	const path = "erpnext.accounts.page.adviser_review.opening_review.";
	const admin = frappe.user.has_role("System Manager");
	let revision = 0;
	const fields = [
		{
			fieldname: "files",
			fieldtype: "HTML",
			options:
				'<label>اختر ملفات CSV بأسماء النماذج الأصلية<input type="file" accept=".csv" multiple></label>',
		},
	];
	if (admin)
		for (const [fieldname, label, options] of [
			["item_group", "مجموعة الأصناف", "Item Group"],
			["customer_group", "مجموعة العملاء", "Customer Group"],
			["supplier_group", "مجموعة الموردين", "Supplier Group"],
			["territory", "المنطقة", "Territory"],
		])
			fields.push({ fieldname, label, fieldtype: "Link", options });
	fields.push({ fieldname: "results", fieldtype: "HTML" });
	const dialog = new frappe.ui.Dialog({
		title: "مطابقة ملفات الافتتاح",
		fields,
		primary_action_label: "مطابقة الملفات",
		async primary_action() {
			const request = ++revision;
			const out = dialog.fields_dict.results.$wrapper.empty();
			const files = Array.from(dialog.fields_dict.files.$wrapper.find("input")[0].files);
			if (!files.length || files.length > 12) return frappe.msgprint("اختر من ملف واحد إلى ١٢ ملفًا.");
			const sheets = {};
			for (const file of files) {
				const key = file.name.replace(/\.csv$/i, "");
				if (file.size > 2000000 || key in sheets) return frappe.msgprint("راجع حجم الملف واسمه.");
				sheets[key] = await file.text();
				if (request !== revision) return;
			}
			const data = await setupCall(path + "review_batch", { company, sheets });
			if (!data || request !== revision) return;
			const line = (text) => $("<p>").text(text).appendTo(out);
			line("السجلات " + data.count + " · الأخطاء " + data.errors);
			for (const row of [...data.issues, ...data.totals]) line(row.join(" · "));
			if (data.errors) return;
			if (admin && Object.keys(sheets).every((k) => ["العملاء", "الموردون", "الأصناف"].includes(k))) {
				$("<button type='button' class='btn btn-default'>")
					.text("استيراد السجلات الأساسية")
					.appendTo(out)
					.on("click", () =>
						frappe.confirm(
							"إضافة " +
								data.count +
								" سجلًا أساسيًا مشتركًا بين الشركات؟ يُسجّل العملاء والموردون كشركات. احتفظ بربط الرموز الجديدة.",
							async () => {
								if (request !== revision) return;
								const result = await setupCall(path + "import_masters", {
									company,
									sheets,
									groups: dialog.get_values(),
								});
								if (!result) return;
								out.empty();
								line("رقم الدفعة · " + result.batch);
								for (const row of result.mapping) line(row.join(" · "));
							}
						)
					);
			} else if (
				admin &&
				!Object.keys(sheets).some((k) => ["العملاء", "الموردون", "الأصناف"].includes(k))
			) {
				line(
					"استخدم رموز السجلات الفعلية في النظام. استورد كل مجموعة على حدة بحد أقصى ٥٠ سجلًا. استخدم الاستيراد الأصلي للعملات الأجنبية والدفعات والأرقام التسلسلية."
				);
				$("<button type='button' class='btn btn-default'>")
					.text("معاينة الاستيراد")
					.appendTo(out)
					.on("click", () =>
						previewOperations(
							company,
							sheets,
							() => request === revision,
							(result) => {
								if (!result) return;
								out.empty();
								line("رقم الدفعة · " + result.batch);
								for (const row of result.mapping) line(row.join(" · "));
								line(
									"راجع المستندات في النظام. التصحيح من المستند الأصلي بعد مراجعة المحاسب."
								);
							}
						)
					);
			} else
				line(
					"استورد السجلات الأساسية أولًا مع مسؤول النظام ثم استخدم الرموز الجديدة في ملفات الأرصدة."
				);
		},
	});
	dialog.fields_dict.files.$wrapper.find("input").on("change", () => {
		revision++;
		dialog.fields_dict.results.$wrapper.empty();
	});
	dialog.show();
}

async function setupCall(...args) {
	// Frappe displays validation errors itself. Prompt and confirm callbacks do not await their promises.
	try {
		return await frappe.xcall(...args);
	} catch {
		return null;
	}
}

async function previewIndustry(company, industry, dialog) {
	const method = "erpnext.accounts.page.adviser_review.industry_setup.prepare";
	const plan = await setupCall(method, { company, industry });
	if (!plan) return;
	if (!plan.pending.length) return frappe.msgprint("جميع المجموعات والقوائم موجودة.");
	const lines = [
		company + " · " + industry + " · " + plan.currency,
		...plan.pending.map(
			([dt, name]) => (dt === "Item Group" ? "مجموعة أصناف · " : "قائمة بيع · ") + name
		),
		"تستخدم المجموعات الجديدة في هذه الشركة قائمة " +
			plan.records["Price List"][0] +
			". إنشاء هذه السجلات المشتركة دون تعديل الموجود؟",
	];
	frappe.confirm(lines.map((x) => frappe.utils.escape_html(x)).join("<br>"), async () => {
		const saved = await setupCall(
			method,
			{ company, industry, confirmation: plan.confirmation },
			"POST",
			{
				freeze: true,
			}
		);
		if (!saved) return;
		dialog.hide();
		frappe.show_alert("تم إعداد المجموعات وقوائم البيع.");
	});
}

function previewOperations(company, sheets, current, done) {
	const path = "erpnext.accounts.page.adviser_review.opening_migration.";
	frappe.prompt(
		[
			{
				fieldname: "posting_date",
				label: "تاريخ الافتتاح أو سريان الأسعار",
				fieldtype: "Date",
				reqd: 1,
				default: frappe.datetime.get_today(),
			},
		],
		async ({ posting_date }) => {
			if (!current()) return;
			const args = { company, sheets, posting_date };
			const plan = await setupCall(path + "preview", args);
			if (!plan || !current()) return;
			const actions = {
				catalog: "إضافة الباركود والأسعار إلى السجلات المشتركة بين الشركات.",
				ledger: "إنشاء قيد افتتاحي واعتماده في دفتر الأستاذ.",
				invoice:
					"إنشاء فواتير افتتاحية واعتمادها. تاريخ الاستحقاق هو تاريخ الافتتاح. تُحفظ أرقام الفواتير القديمة في جدول الربط.",
				stock: plan.temporary
					? "اعتماد المخزون الافتتاحي وترحيل قيمته إلى الحسابات."
					: "تسجيل الكميات والقيم في دفتر المخزون فقط. الجرد غير مستمر، لذا راجع القيد المحاسبي المنفصل مع المحاسب.",
			};
			const lines = [
				company + " · " + plan.day + " · " + plan.count + " سجل",
				Object.keys(sheets).join(" · "),
				actions[plan.mode],
			];
			if (plan.temporary)
				lines.push(
					"حساب الافتتاح المؤقت · " + plan.temporary + " · طابق رصيده مع المحاسب بعد الاستيراد."
				);
			for (const row of plan.details) lines.push(row.join(" · "));
			for (const row of plan.totals) lines.push(row.join(" · "));
			lines.push("تأكد من النسخة الاحتياطية ومن عدم تكرار الأرصدة. هل توافق على التنفيذ؟");
			frappe.confirm(lines.map((x) => frappe.utils.escape_html(x)).join("<br>"), async () => {
				if (!current()) return;
				const result = await setupCall(
					path + "apply",
					{ ...args, confirmation: plan.confirmation },
					"POST",
					{ freeze: true }
				);
				if (result) done(result);
			});
		},
		"مراجعة الاستيراد",
		"معاينة دون حفظ"
	);
}

async function industryItem(company, industry, dialog) {
	const templates = await setupCall("erpnext.accounts.page.adviser_review.industry_setup.item_templates", {
		company,
		industry,
	});
	if (!templates) return;
	if (!Object.keys(templates).length) return frappe.msgprint("جهّز مجموعات النشاط أولًا مع مسؤول النظام.");
	frappe.prompt(
		[
			{
				fieldname: "group",
				fieldtype: "Select",
				label: "مجموعة الصنف",
				options: Object.keys(templates).join("\n"),
				reqd: 1,
			},
		],
		({ group }) => {
			const template = templates[group];
			if (template.tracking_disabled)
				return frappe.msgprint(
					"التتبع معطّل. راجع إعدادات المخزون مع المسؤول قبل إنشاء صنف يحتاج إلى دفعات أو أرقام تسلسلية."
				);
			dialog.hide();
			frappe.model.with_doctype("Item", () => {
				const doc = frappe.model.get_new_doc("Item");
				Object.assign(doc, template.values);
				frappe.set_route("Form", "Item", doc.name);
			});
		},
		"صنف حسب النشاط",
		"فتح الصنف للمراجعة"
	);
}
