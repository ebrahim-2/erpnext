// License: GNU General Public License v3. See license.txt

frappe.pages["exchange-calculator"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: "حاسبة الصرف", single_column: true });
	const body = $('<div class="p-3" lang="ar" dir="rtl">').appendTo(page.main);
	const names = {
		YER: "ريال يمني قديم",
		YRN: "ريال يمني جديد",
		SAR: "ريال سعودي",
		USD: "دولار أمريكي",
	};
	const options = Object.entries(names).map(([value, label]) => ({ value, label }));
	const sides = { for_buying: "شراء", for_selling: "بيع" };
	let generation = 0;
	$('<p class="text-muted">')
		.text("هذه الحاسبة للمقارنة فقط. لا تحفظ أسعار الصرف ولا تغيّر الأرصدة.")
		.appendTo(body);
	const branchRates = frappe.model.can_read("Branch Exchange Rate");
	const form = new frappe.ui.FieldGroup({
		body: $("<div>").appendTo(body),
		no_submit_on_enter: true,
		fields: [
			{
				fieldname: "company",
				label: "الشركة",
				fieldtype: "Link",
				options: "Company",
				default: frappe.defaults.get_user_default("Company"),
				hidden: !branchRates,
			},
			{
				fieldname: "cost_center",
				label: "مركز تكلفة الفرع",
				fieldtype: "Link",
				options: "Cost Center",
				hidden: !branchRates,
				description: "اتركه فارغًا للسعر العام. عند اختيار فرع تُستخدم أسعاره المعتمدة فقط.",
				get_query: () => ({
					filters: { company: form.get_value("company"), disabled: 0, is_group: 0 },
				}),
			},
			{ fieldname: "from_currency", label: "من عملة", fieldtype: "Select", options, reqd: 1 },
			{ fieldname: "to_currency", label: "إلى عملة", fieldtype: "Select", options, reqd: 1 },
			{ fieldname: "amount", label: "المبلغ المراد تحويله", fieldtype: "Data", reqd: 1, default: "1" },
			{ fieldtype: "Column Break" },
			{
				fieldname: "side",
				reqd: 1,
				label: "نوع السعر",
				fieldtype: "Select",
				options: Object.entries(sides).map(([value, label]) => ({ value, label })),
			},
			{ fieldname: "as_of", label: "تاريخ الصرف", fieldtype: "Date", reqd: 1, default: "Today" },
			{ fieldname: "manual_rate", label: "سعر يدوي اختياري", fieldtype: "Data" },
		],
	});
	form.make();
	const fields = form.fields_dict;
	for (const field of [fields.amount, fields.manual_rate]) {
		field.$input.attr({ inputmode: "decimal", dir: "ltr", autocomplete: "off" });
	}
	const actions = $('<div class="d-flex flex-wrap">').appendTo(body);
	$('<button type="button" class="btn btn-primary ml-2 mb-2">')
		.text("احسب")
		.on("click", calculate)
		.appendTo(actions);
	$('<button type="button" class="btn btn-default mb-2">')
		.text("تبديل العملتين")
		.on("click", async () => {
			const from = form.get_value("from_currency");
			const to = form.get_value("to_currency");
			await form.set_values({ from_currency: to, to_currency: from, manual_rate: "" });
			update_hint();
		})
		.appendTo(actions);
	const result = $('<div aria-live="polite" class="mt-3">').appendTo(body);
	$(form.wrapper).on("input change", "input, select", clear);
	if (branchRates) {
		fields.company.df.change = () => {
			form.set_value("cost_center", "");
			clear();
		};
		$("<button type='button' class='btn btn-default mb-2'>")
			.text("أسعار الفروع")
			.on("click", () =>
				frappe.set_route("List", "Branch Exchange Rate", {
					company: form.get_value("company"),
					...(form.get_value("cost_center") ? { cost_center: form.get_value("cost_center") } : {}),
				})
			)
			.appendTo(actions);
	}
	for (const key of ["cost_center", "from_currency", "to_currency", "side", "as_of"]) {
		fields[key].df.change = () => {
			form.set_value("manual_rate", "");
			update_hint();
		};
	}
	form.set_values({ from_currency: "YER", to_currency: "YRN", side: "for_buying" }).then(update_hint);

	function clear() {
		generation++;
		result.empty();
	}

	const money = window.format_arabic_currency;

	function update_hint() {
		clear();
		const from = names[form.get_value("from_currency")];
		const to = names[form.get_value("to_currency")];
		if (!from || !to) return;
		fields.manual_rate.set_description(
			"قيمة " + money(1, from) + " بعملة " + to + ". اتركه فارغًا لاستخدام السعر المسجّل."
		);
	}

	async function calculate() {
		clear();
		const args = form.get_values();
		if (!args) return;
		if (args.from_currency === args.to_currency) {
			result.text("اختر عملتين مختلفتين.");
			return;
		}
		const request = generation;
		result.text("جارٍ الحساب…");
		try {
			const response = await frappe.xcall(
				"erpnext.accounts.page.exchange_calculator.exchange_calculator.calculate",
				args
			);
			if (request !== generation) return;
			display(args, response);
		} catch (error) {
			if (request === generation) result.text("تعذّر الحساب. تحقّق من القيم والاتصال ثم حاول مجددًا.");
		}
	}

	function display(args, data) {
		result.empty();
		if (data.source === "missing") {
			result.text("لا يوجد سعر مسجّل لهذا التحويل حتى التاريخ المحدد. أدخل سعرًا يدويًا.");
			return;
		}
		const from = names[args.from_currency];
		const to = names[args.to_currency];
		if (data.stale) {
			$('<p class="text-warning">')
				.text("السعر قديم حسب إعدادات الحسابات. أدخل سعرًا يدويًا لإتمام الحساب.")
				.appendTo(result);
		} else {
			$("<h4>")
				.text(money(data.amount, from) + " يساوي " + money(data.converted, to))
				.appendTo(result);
		}
		const unit = data.inverse ? to : from;
		const target = data.inverse ? from : to;
		const caption = data.inverse ? "السعر العكسي المسجّل" : "سعر " + sides[args.side];
		$("<p>")
			.text(caption + " · " + money(1, unit) + " يساوي " + money(data.rate, target))
			.appendTo(result);
		if (data.source === "manual") {
			$('<p class="text-muted">').text("سعر أدخلته يدويًا لهذه العملية فقط.").appendTo(result);
		} else {
			$('<button type="button" class="btn btn-link p-0">')
				.text("سجل أسعار الصرف · " + frappe.datetime.str_to_user(data.date))
				.on("click", () => frappe.set_route("Form", data.doctype, data.record))
				.appendTo(result);
		}
	}
};
