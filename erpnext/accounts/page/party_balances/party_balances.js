// License: GNU General Public License v3. See license.txt
frappe.pages["party-balances"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: "أرصدة الطرف بالعملات",
		single_column: true,
	});
	const view = $('<div class="p-3" dir="rtl" lang="ar">').appendTo(page.main);
	const output = $('<div aria-live="polite">');
	const api = "erpnext.accounts.page.party_balances.party_balances.";
	let request = 0;
	const form = new frappe.ui.FieldGroup({
		body: $("<div>").appendTo(view),
		fields: [
			{
				fieldname: "company",
				fieldtype: "Link",
				options: "Company",
				label: "الشركة",
				default: frappe.defaults.get_user_default("Company"),
				reqd: 1,
			},
			{
				fieldname: "party_type",
				fieldtype: "Select",
				options: [
					{ value: "Customer", label: "عميل" },
					{ value: "Supplier", label: "مورّد" },
				],
				label: "نوع الطرف",
				default: "Customer",
				reqd: 1,
			},
			{
				fieldname: "party",
				fieldtype: "Dynamic Link",
				options: "party_type",
				get_options: () => form.get_value("party_type"),
				label: "الطرف",
				reqd: 1,
			},
		],
	});
	form.make();
	function clear() {
		request++;
		output.empty();
	}
	$(form.wrapper).on("input change", "input,select", clear);
	form.fields_dict.party_type.df.change = () => {
		clear();
		form.set_value("party", "");
	};
	const button = (parent, label, onclick) =>
		parent.append($(frappe.ui.button({ label, onclick })).addClass("ml-2 mb-2"));
	const text = (parent, tag, value) =>
		$("<" + tag + ">")
			.text(value)
			.appendTo(parent);
	const money = (value, code) => (code ? format_currency(value, code) : "عملة غير محددة");
	button(view, "عرض الأرصدة", load);
	if (frappe.model.can_read("Party Currency Link"))
		button(view, "الحسابات المرتبطة", () =>
			frappe.set_route("List", "Party Currency Link", { company: form.get_value("company") })
		);
	output.appendTo(view);
	$(wrapper).on("show", async () => {
		const args = frappe.route_options;
		frappe.route_options = null;
		if (args?.party) {
			await form.set_value("party_type", args.party_type);
			if (args.company) await form.set_value("company", args.company);
			await form.set_value("party", args.party);
			load();
		}
	});
	async function load() {
		clear();
		const id = request,
			filters = form.get_values();
		if (!filters) return;
		output.text("جارٍ تحميل الحسابات…");
		try {
			const data = await frappe.xcall(api + "profile", filters);
			if (id !== request) return;
			output.empty();
			const customer = filters.party_type === "Customer",
				doctype = customer ? "Sales Invoice" : "Purchase Invoice";
			text(output, "h5", data.primary);
			text(
				output,
				"p",
				"حسب قيود الأستاذ المتاحة حتى اليوم. لكل عملة حساب مستقل. لا تُجمع العملات ولا تُدمج السجلات."
			);
			if (data.balances.length)
				button(output, "مشاركة ملخص الأرصدة", () => {
					const lines = data.balances.map((r) =>
						[
							r.party,
							r.balance > 0 ? "المستحق عليكم" : r.balance < 0 ? "المستحق لكم" : "الرصيد",
							money(Math.abs(r.balance), r.currency),
						].join(" · ")
					);
					const dialog = new frappe.ui.Dialog({
						title: "راجع الملخص قبل فتح واتساب",
						fields: [
							{
								fieldname: "message",
								fieldtype: "Long Text",
								label: "نص الرسالة",
								reqd: 1,
								description:
									"تحقّق من الأرصدة والمستلم أولًا. يعرض الملخص القيود المتاحة لك فقط.",
								default: [
									"السلام عليكم،",
									"ملخص الأرصدة لدى " +
										filters.company +
										" حتى " +
										frappe.datetime.get_today(),
									...lines,
									"يرجى تأكيد الرصيد. شكرًا لكم.",
								].join("\n"),
							},
						],
						primary_action_label: "فتح واتساب",
						primary_action: ({ message }) =>
							window.open(
								"https://wa.me/?text=" + encodeURIComponent(message),
								"_blank",
								"noopener,noreferrer"
							),
					});
					dialog.show();
				});
			for (const name of data.members) {
				const box = $('<div class="border-bottom py-2">').appendTo(output);
				text(box, "strong", name);
				const rows = data.balances.filter((r) => r.party === name);
				if (!rows.length) text(box, "p", "لا توجد حركات ظاهرة.");
				for (const r of rows)
					text(
						box,
						"p",
						(r.balance < 0 ? "علينا " : r.balance > 0 ? "لنا " : "الرصيد ") +
							money(Math.abs(r.balance), r.currency)
					);
				button(box, "عرض الحساب", () => frappe.set_route("Form", filters.party_type, name));
				if (frappe.model.can_create(doctype))
					button(box, customer ? "فاتورة بيع" : "فاتورة شراء", () =>
						frappe.new_doc(doctype, {
							company: filters.company,
							[filters.party_type.toLowerCase()]: name,
						})
					);
			}
			if (frappe.model.can_create("Party Currency Link"))
				button(output, "ربط حساب بعملة أخرى", () =>
					frappe.new_doc("Party Currency Link", {
						company: filters.company,
						party_type: filters.party_type,
						primary_party: data.primary,
					})
				);
			text(output, "h5", data.more ? "أول ٥٠ فاتورة مستحقة" : "الفواتير المستحقة");
			for (const r of data.invoices) {
				const line = $('<div class="border-bottom py-2">').appendTo(output);
				const party = r[filters.party_type.toLowerCase()];
				text(
					line,
					"p",
					[party, r.name, r.due_date, money(r.outstanding_amount, r.party_account_currency)]
						.filter(Boolean)
						.join(" · ")
				);
				button(line, "فتح الفاتورة", () => frappe.set_route("Form", doctype, r.name));
				if (frappe.model.can_create("Journal Entry"))
					button(line, "سداد بعدة حسابات", () => settle({ ...filters, party, invoice: r.name }, r));
			}
		} catch (e) {
			if (id === request) output.text("تحقّق من صلاحيات الحسابات والأستاذ.");
			console.error(e);
		}
	}
	function settle(args, r) {
		const dlg = new frappe.ui.Dialog({
			title: "سداد بعدة حسابات",
			fields: [
				{
					fieldname: "allocation",
					fieldtype: "Data",
					label:
						"المبلغ من الفاتورة · " +
						({ USD: "دولار أمريكي", SAR: "ريال سعودي" }[r.party_account_currency] ||
							__(r.party_account_currency)),
					default: String(r.outstanding_amount),
					reqd: 1,
				},
				{
					fieldname: "cost_center",
					fieldtype: "Link",
					label: "مركز تكلفة الفرع",
					options: "Cost Center",
					description:
						"اتركه فارغًا للأسعار العامة. يُستخدم سعر شراء اليوم للقبض والبيع للدفع. أدخل مبلغ كل حساب بعملته.",
					get_query: () => ({ filters: { company: args.company, disabled: 0, is_group: 0 } }),
				},
				{
					fieldname: "lines",
					fieldtype: "Table",
					label: "الدفعات",
					in_place_edit: true,
					data: [{}],
					fields: [
						{
							fieldname: "account",
							fieldtype: "Link",
							options: "Account",
							label: "الصندوق أو البنك",
							reqd: 1,
							in_list_view: 1,
							get_query: () => ({
								filters: {
									company: args.company,
									account_type: ["in", ["Cash", "Bank"]],
									disabled: 0,
									is_group: 0,
								},
							}),
						},
						{
							fieldname: "amount",
							fieldtype: "Data",
							label: "المبلغ بعملة الحساب",
							reqd: 1,
							in_list_view: 1,
						},
					],
				},
			],
			primary_action_label: "معاينة القيد",
			primary_action: async (values) => {
				dlg.disable_primary_action();
				try {
					const d = await frappe.xcall(api + "prepare", {
						...args,
						allocation: values.allocation,
						cost_center: values.cost_center || "",
						lines: values.lines.map(({ account, amount }) => ({
							account,
							amount: String(amount || ""),
						})),
					});
					const preview = new frappe.ui.Dialog({
						title: "مراجعة التسوية",
						fields: [{ fieldname: "details", fieldtype: "HTML" }],
						primary_action_label: "فتح قيد غير محفوظ",
						primary_action: () => {
							preview.hide();
							dlg.hide();
							frappe.new_doc("Journal Entry", {}, (doc) => {
								doc.company = d.company;
								doc.posting_date = d.posting_date;
								doc.multi_currency = 1;
								doc.cost_center = d.cost_center;
								doc.user_remark = ["تسوية", args.invoice, ...d.quotes].join(" · ");
								doc.accounts = [];
								for (const entry of d.accounts)
									Object.assign(
										frappe.model.add_child(doc, "Journal Entry Account", "accounts"),
										entry
									);
							});
						},
					});
					const details = preview.fields_dict.details.$wrapper;
					text(details, "p", "لن يُسجّل أي مبلغ حتى تحفظ القيد وتعتمده.");
					for (const a of d.accounts)
						text(
							details,
							"p",
							[
								a.account,
								a.debit ? "مدين" : "دائن",
								money(
									a.debit_in_account_currency || a.credit_in_account_currency,
									a.account_currency
								),
								a.account_currency !== d.base
									? "سعر " + a.exchange_rate + " · " + money(a.debit || a.credit, d.base)
									: "",
							]
								.filter(Boolean)
								.join(" · ")
						);
					text(
						details,
						"strong",
						"إجمالي الدفعات " +
							money(d.total, d.base) +
							" · صافي فرق الصرف " +
							money(d.gain, d.base)
					);
					preview.show();
				} finally {
					dlg.enable_primary_action();
				}
			},
		});
		dlg.show();
	}
};
