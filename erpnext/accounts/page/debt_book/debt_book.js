// License: GNU General Public License v3. See license.txt

frappe.pages["debt-book"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: "دفتر الديون", single_column: true });
	const api = "erpnext.accounts.page.debt_book.debt_book";
	const root = $('<div class="p-3" dir="rtl">').appendTo(page.main);
	const tabs = $('<div class="d-flex flex-wrap mb-2">').appendTo(root);
	const body = $('<div aria-live="polite">').appendTo(root);
	const types = { Customer: "Sales Invoice", Supplier: "Purchase Invoice" };
	const labels = { Customer: "العملاء", Supplier: "الموردون" };
	const dates = {
		open: "كل الفواتير غير المسدّدة",
		upcoming: "لم يحل موعدها",
		today: "تستحق اليوم",
		overdue: "كل المتأخرات",
		to30: "متأخرة من ١ إلى ٣٠ يومًا",
		to60: "متأخرة من ٣١ إلى ٦٠ يومًا",
		to90: "متأخرة من ٦١ إلى ٩٠ يومًا",
		over90: "متأخرة أكثر من ٩٠ يومًا",
		unknown: "دون تاريخ استحقاق",
		credit: "أرصدة دائنة",
	};
	const allowed = Object.keys(types).filter((key) => frappe.model.can_read(types[key]));
	let side = allowed[0],
		view = "open",
		start = 0,
		request = 0;
	const links = {};
	const company = page.add_field({
		fieldname: "company",
		label: "الشركة",
		fieldtype: "Link",
		options: "Company",
		default: frappe.defaults.get_user_default("Company"),
		change: reset,
	});
	for (const type of allowed) {
		if (frappe.model.can_read(type)) {
			links[type] = page.add_field({
				fieldname: type.toLowerCase(),
				label: type === "Customer" ? "العميل" : "المورّد",
				fieldtype: "Link",
				options: type,
				change: reset,
			});
		}
	}
	page.set_secondary_action("تحديث", refresh);
	$(wrapper).on("show", async () => {
		if (frappe.route_options?.company) {
			const selected = frappe.route_options.company;
			frappe.route_options = null;
			view = "open";
			for (const field of Object.values(links)) await field.set_value("");
			await company.set_value(selected);
		}
		switchTo(side, view);
	});

	function switchTo(type, filter = "open") {
		if (!type) {
			body.text("لا تملك صلاحية عرض الفواتير.");
			return;
		}
		side = type;
		view = filter;
		tabs.empty();
		for (const key of allowed) {
			action(tabs, labels[key], () => switchTo(key), key === side ? "solid" : "subtle");
			links[key]?.$wrapper.toggle(key === side);
		}
		page.clear_primary_action();
		if (frappe.model.can_create(types[side]))
			page.set_primary_action(
				side === "Customer" ? "فاتورة بيع" : "فاتورة شراء",
				() => frappe.new_doc(types[side], filters()),
				"plus"
			);
		reset();
	}

	function filters() {
		return { company: company.get_value(), [side.toLowerCase()]: links[side]?.get_value() || "" };
	}
	function reset() {
		start = 0;
		refresh();
	}
	function money(value, currency) {
		return currency ? format_currency(Math.abs(value), currency) : Math.abs(value) + " (عملة غير محددة)";
	}
	function action(parent, label, onclick, variant = "subtle") {
		const button = $(frappe.ui.button({ label, onclick, variant }));
		if (parent.hasClass("d-flex")) button.addClass("ml-2 mb-2");
		parent.append(button);
	}
	function totals(parent, rows) {
		for (const total of rows) {
			const amount = $('<div class="mt-2">').appendTo(parent);
			$("<strong>").text(money(total.amount, total.party_account_currency)).appendTo(amount);
			$('<span class="text-muted">')
				.text(" · عدد الفواتير " + total.count)
				.appendTo(amount);
		}
		if (!rows.length) $('<div class="mt-2">').text("لا توجد فواتير").appendTo(parent);
	}
	function statement(parent, companyName, party, partyName) {
		if (!frappe.boot.allowed_reports?.["General Ledger"]) return;
		action(parent, "كشف الحساب", () =>
			frappe.set_route("query-report", "General Ledger", {
				company: companyName,
				party_type: side,
				party,
				party_name: partyName || party,
			})
		);
	}
	function profile(data, params) {
		const party = params[side.toLowerCase()];
		const box = $('<div class="mb-3">').appendTo(body);
		statement(box, params.company, party);
		if (frappe.boot.allowed_pages?.includes("party-balances") && frappe.model.can_read("GL Entry"))
			action(box, "أرصدة العملات والسداد", () =>
				frappe.set_route("party-balances", { company: params.company, party_type: side, party })
			);
		if (data.limit) {
			$("<div>")
				.text(
					"حد الائتمان المحدد للعميل في هذه الشركة · " +
						money(data.limit.amount, data.limit.currency)
				)
				.appendTo(box);
			$('<small class="text-muted">')
				.text("يتحقق النظام من الائتمان المتاح عند اعتماد المستندات.")
				.appendTo(box);
		}
		if (data.advances === null) {
			$('<div class="text-muted">').text("بيانات الدفعات غير المخصّصة غير متاحة.").appendTo(box);
		} else if (!data.advances.length) {
			$('<div class="text-muted">').text("لا توجد دفعات غير مخصّصة ظاهرة لهذا الطرف.").appendTo(box);
		} else {
			$("<div>")
				.text(
					side === "Customer" ? "مبالغ مقبوضة لم تُخصّص لفواتير" : "مبالغ مدفوعة لم تُخصّص لفواتير"
				)
				.appendTo(box);
			for (const r of data.advances)
				$("<strong class='ml-2'>").text(money(r.amount, r.currency)).appendTo(box);
		}
	}
	async function refresh() {
		if (!side) return;
		const id = ++request;
		const params = filters();
		if (!params.company) {
			body.text("اختر الشركة لعرض الفواتير.");
			return;
		}
		body.text("جارٍ تحميل الفواتير…");
		try {
			const result = await frappe.xcall(api + ".overview", {
				...params,
				party_type: side,
				view,
				start,
			});
			if (id !== request) return;
			body.empty();
			if (result.profile) profile(result.profile, params);
			const summary = $('<div class="row">').appendTo(body);
			const views = {
				open: side === "Customer" ? "المبالغ المستحقة" : "مبالغ علينا للمورّدين",
				overdue: "منها متأخر",
				credit: side === "Customer" ? "أرصدة لصالح العملاء" : "أرصدة لنا لدى المورّدين",
			};
			for (const [key, label] of Object.entries(views)) {
				const cell = $('<div class="col-md-4 mb-3">').appendTo(summary);
				action(
					cell,
					label,
					() => {
						view = key;
						reset();
					},
					key === view ? "solid" : "subtle"
				);
				totals(cell, result.totals[key]);
			}
			$('<p class="text-muted">')
				.text(
					"الفواتير المعتمدة بعملة حساب الطرف. تُحتسب التسويات المرتبطة بالفاتورة فقط. لا تُخصم الدفعات غير المخصّصة. اختر طرفًا لمراجعة حسابه قبل التذكير."
				)
				.appendTo(body);
			const select = $('<select class="form-control mb-2" aria-label="مدة التأخير">').appendTo(body);
			for (const [key, label] of Object.entries(dates)) select.append(new Option(label, key));
			select.val(view).on("change", () => {
				view = select.val();
				reset();
			});
			if (result.period_totals) totals($('<div class="mb-3">').appendTo(body), result.period_totals);
			for (const r of result.rows) showInvoice(r, params.company, result.profile);
			if (!result.rows.length) $("<p>").text("لا توجد فواتير في هذه الصفحة.").appendTo(body);
			const nav = $('<div class="d-flex flex-wrap mt-3">').appendTo(body);
			if (start)
				action(nav, "السابق", () => {
					start = Math.max(0, start - result.page_size);
					refresh();
				});
			if (result.more)
				action(nav, "التالي", () => {
					start += result.page_size;
					refresh();
				});
		} catch {
			if (id === request)
				body.text("تعذّر تحميل الفواتير. تحقّق من الاتصال والصلاحيات ثم اضغط على تحديث.");
		}
	}

	function showInvoice(r, companyName, data) {
		const doctype = types[side];
		const party = r[side.toLowerCase()];
		const partyName = r[side.toLowerCase() + "_name"] || party;
		const item = $('<div class="border-top py-3">').appendTo(body);
		const header = $('<div class="d-flex flex-wrap justify-content-between">').appendTo(item);
		$("<strong>").text(partyName).appendTo(header);
		const amount = money(r.outstanding_amount, r.party_account_currency);
		$('<strong class="mx-2">').text(amount).appendTo(header);
		const info = $('<div class="d-flex flex-wrap mb-2 text-muted">').appendTo(item);
		$('<a dir="ltr" class="ml-2">')
			.attr("href", frappe.utils.get_form_link(doctype, r.name))
			.text(r.name)
			.appendTo(info);
		if (r.outstanding_amount > 0) {
			$("<span>")
				.toggleClass("text-danger", r.overdue)
				.text(
					r.due_date
						? (r.overdue ? "مدة التأخير بالأيام " + r.days_late + " · " : "") +
								"الاستحقاق " +
								frappe.datetime.str_to_user(r.due_date)
						: "دون تاريخ استحقاق"
				)
				.appendTo(info);
		}
		const buttons = $('<div class="d-flex flex-wrap">').appendTo(item);
		if (!data) statement(buttons, companyName, party, partyName);
		if (!data && links[side]) action(buttons, "مراجعة الحساب", () => links[side].set_value(party));
		if (r.outstanding_amount <= 0) return;
		if (!r.is_return && frappe.model.can_create("Payment Entry"))
			action(buttons, side === "Customer" ? "سند قبض" : "سند دفع", () => payment(doctype, r.name));
		if (r.promise) {
			const label = r.promise_late ? "فات موعد الوعد " : "وعد بالسداد ";
			action(buttons, label + (r.promise.date ? frappe.datetime.str_to_user(r.promise.date) : ""), () =>
				frappe.set_route("Form", "ToDo", r.promise.name)
			);
		} else if (frappe.model.can_create("ToDo") && frappe.model.can_read("ToDo")) {
			action(buttons, "وعد بالسداد", () => {
				const party_type = side;
				frappe.prompt(
					[
						{
							fieldtype: "Date",
							fieldname: "date",
							label: "تاريخ السداد المتفق عليه",
							reqd: 1,
							default: frappe.datetime.get_today(),
						},
					],
					async ({ date }) => {
						await frappe.xcall(api + ".record_promise", { invoice: r.name, date, party_type });
						refresh();
					},
					"تذكير شخصي بموعد السداد",
					"حفظ"
				);
			});
		}
		if (r.party_account_currency)
			action(buttons, side === "Customer" ? "تذكير عبر واتساب" : "مطابقة عبر واتساب", () => {
				const text =
					side === "Customer"
						? `السلام عليكم، نذكّركم بأن المتبقي على الفاتورة رقم ${r.name} لدى ${companyName} هو ${amount}. إذا تم السداد يرجى تجاهل هذه الرسالة. شكرًا لكم.`
						: `السلام عليكم، نرجو تأكيد المبلغ المتبقي علينا لفاتورة الشراء رقم ${r.name} في سجلات ${companyName}، وقدره ${amount}. شكرًا لكم.`;
				share(text, data?.mobile);
			});
	}

	function phoneNumber(value) {
		const input = value
			.trim()
			.replace(/[٠-٩]/g, (d) => "٠١٢٣٤٥٦٧٨٩".indexOf(d))
			.replace(/[۰-۹]/g, (d) => "۰۱۲۳۴۵۶۷۸۹".indexOf(d))
			.replace(/[\s()-]/g, "");
		if (!input) return "";
		if (/^0?7\d{8}$/.test(input)) return "967" + input.slice(-9);
		if (/^(?:\+|00)?9670?7\d{8}$/.test(input)) return "967" + input.slice(-9);
		if (/^(?:\+|00)(?!967)[1-9]\d{7,14}$/.test(input)) return input.replace(/^(?:\+|00)/, "");
		return null;
	}
	function share(text, mobile) {
		const dialog = new frappe.ui.Dialog({
			title: "راجع الرسالة قبل المشاركة",
			fields: [
				{
					fieldname: "mobile",
					fieldtype: "Data",
					label: "رقم واتساب",
					default: mobile || "",
					description:
						"أدخل رقم الجوال اليمني أو الرقم الدولي. اتركه فارغًا لاختيار المستلم في واتساب.",
				},
				{
					fieldname: "message",
					fieldtype: "Small Text",
					label: "نص الرسالة",
					reqd: 1,
					default: text,
				},
			],
			primary_action_label: "فتح واتساب",
			primary_action({ mobile, message }) {
				const phone = phoneNumber(mobile || "");
				if (phone === null) {
					frappe.msgprint("تحقّق من رقم الجوال أو اتركه فارغًا.");
					return;
				}
				window.open(
					"https://wa.me/" + phone + "?text=" + encodeURIComponent(message),
					"_blank",
					"noopener,noreferrer"
				);
				dialog.hide();
			},
		});
		dialog.show();
	}
	async function payment(doctype, name) {
		if (!(await erpnext.utils.confirm_if_drafts_exist({ doctype, name }, "Payment Entry"))) return;
		const entry = await frappe.xcall(
			"erpnext.accounts.doctype.payment_entry.record_payment.get_payment_entry_for",
			{ dt: doctype, names: [name] },
			"QUERY"
		);
		const [doc] = frappe.model.sync(entry);
		frappe.set_route("Form", doc.doctype, doc.name);
	}
};
