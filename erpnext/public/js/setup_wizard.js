frappe.provide("erpnext.setup");

frappe.pages["setup-wizard"].on_page_load = function (wrapper) {
	if (frappe.sys_defaults.company) {
		frappe.set_route("desk");
		return;
	}
};

frappe.setup.on("before_load", function () {
	if (
		frappe.boot.setup_wizard_completed_apps?.length &&
		frappe.boot.setup_wizard_completed_apps.includes("erpnext")
	) {
		return;
	}

	let slides = erpnext.setup.slides_settings;
	// HR trials get the HRMS persona step instead
	if (frappe.boot.hr_only_setup) {
		slides = slides.filter((slide) => slide.name !== "persona");
	}
	if (erpnext.setup.is_arabic() && !frappe.boot.hr_only_setup) {
		slides = [...slides, erpnext.setup.arabic_review];
	}
	slides.map(frappe.setup.add_slide);
});

erpnext.setup.is_arabic = function () {
	const language = frappe.wizard?.values?.language || frappe.setup.data?.lang?.default_language;
	return language && [frappe.setup.data?.lang?.codes_to_names?.ar, "Arabic", "ar"].includes(language);
};

erpnext.setup.slides_settings = [
	{
		// Persona — help us tailor the setup
		name: "persona",
		title: __("A little about you"),
		// subtitle shown under the title
		help: __("A few quick questions so we can set things up the way you work."),
		fields: [
			{
				fieldname: "persona_industry",
				label: __("What kind of work do you do?"),
				fieldtype: "Select",
				options: [
					"",
					{ value: "Manufacturing", label: __("Manufacturing") },
					{ value: "Retail", label: __("Retail") },
					{ value: "Wholesale / Distribution", label: __("Wholesale / Distribution") },
					{ value: "E-commerce", label: __("E-commerce") },
					{ value: "Services / Consulting", label: __("Services / Consulting") },
					{ value: "Construction / Real Estate", label: __("Construction / Real Estate") },
					{ value: "Technology / Software", label: __("Technology / Software") },
					{ value: "Healthcare", label: __("Healthcare") },
					{ value: "Education", label: __("Education") },
					{ value: "Agriculture", label: __("Agriculture") },
					{ value: "Food & Beverage", label: __("Food & Beverage") },
					{ value: "Non Profit", label: __("Non Profit") },
					{ value: "Other", label: __("Other") },
				],
				reqd: 1,
			},
			{
				fieldname: "persona_implementing_for",
				label: __("Who are you setting this up for?"),
				fieldtype: "Select",
				options: [
					"",
					{ value: "My own business", label: __("My own business") },
					{ value: "A company I work for", label: __("A company I work for") },
					{ value: "A client I'm consulting for", label: __("A client I'm consulting for") },
				],
			},
			{
				fieldname: "persona_company_size",
				label: __("How big is the team?"),
				fieldtype: "Select",
				options: ["", "1–10", "11–50", "51–200", "201–1,000", "1,000+"].join("\n"),
			},
			{
				fieldname: "persona_current_system",
				label: __("What do you use today?"),
				fieldtype: "Select",
				options: [
					"",
					"Tally",
					"QuickBooks",
					"Zoho",
					"Sage",
					"SAP",
					"Microsoft Dynamics",
					"Oracle NetSuite",
					"Odoo",
					"Xero",
					{ value: "Excel / Spreadsheets", label: __("Excel / Spreadsheets") },
					{ value: "Nothing yet - starting fresh", label: __("Nothing yet - starting fresh") },
					{ value: "Other", label: __("Other") },
				],
			},
			{
				fieldtype: "Section Break",
				description: __("Select the modules that you plan to implement"),
			},
			{ fieldname: "module_accounting", label: __("Accounting"), fieldtype: "Check" },
			{ fieldname: "module_stock", label: __("Stock"), fieldtype: "Check" },
			{ fieldtype: "Column Break" },
			{ fieldname: "module_manufacturing", label: __("Manufacturing"), fieldtype: "Check" },
			{ fieldname: "module_projects", label: __("Project Management"), fieldtype: "Check" },
		],

		before_load: function () {
			// Frappe reuses slide instances when the language changes.
			const optional = ["persona_implementing_for", "persona_company_size", "persona_current_system"];
			this.fields = erpnext.setup.slides_settings[0].fields.filter(
				(field) => !erpnext.setup.is_arabic() || !optional.includes(field.fieldname)
			);
		},

		onload: function (slide) {
			this.bind_industry_modules(slide);
		},

		bind_industry_modules: function (slide) {
			let me = this;
			slide.get_input("persona_industry").on("change", function () {
				me.apply_industry_modules(slide);
			});
		},

		apply_industry_modules: function (slide) {
			let industry = slide.get_field("persona_industry").get_value();
			let modules = erpnext.setup.industry_modules[industry] || ["accounting"];
			["accounting", "stock", "manufacturing", "projects"].forEach(function (module) {
				slide.get_field("module_" + module).set_value(modules.includes(module) ? 1 : 0);
			});
		},
	},
	{
		// Organization
		name: "organization",
		title: __("Set up your company"),
		help: __("We'll use these to create your company and its accounts."),
		fields: [
			{
				fieldname: "company_name",
				label: __("Company Name"),
				fieldtype: "Data",
				reqd: 1,
			},
			{
				fieldname: "company_abbr",
				label: __("Company Abbreviation"),
				fieldtype: "Data",
				reqd: 1,
				description: __("A short code added to account names, like Cash - AC."),
			},
			{ fieldtype: "Section Break" },
			{
				fieldname: "chart_of_accounts",
				reqd: 1,
				label: __("Chart of Accounts"),
				options: "",
				fieldtype: "Select",
				description: __("The standard chart for your country works for most businesses."),
			},
			{ fieldname: "view_coa", label: __("View Chart of Accounts"), fieldtype: "Button" },
			{ fieldname: "fy_start_date", label: __("Financial Year Begins On"), fieldtype: "Date", reqd: 1 },
			// end date should be hidden (auto calculated)
			{ fieldname: "fy_end_date", label: __("End Date"), fieldtype: "Date", reqd: 1, hidden: 1 },
		],

		onload: function (slide) {
			this.bind_events(slide);
		},

		before_show: function () {
			const country = frappe.wizard.values.country || frappe.defaults.get_default("country");
			if (country && (this.region !== country || !this.get_input("chart_of_accounts").val())) {
				this.region = country;
				this.get_input("chart_of_accounts").empty();
				this.get_field("chart_of_accounts").set_value("");
				this.load_chart_of_accounts(this);
				this.set_fy_dates(this);
			}
		},

		validate: function () {
			if (!this.validate_fy_dates()) {
				return false;
			}

			if ((this.values.company_name || "").toLowerCase() == "company") {
				frappe.msgprint(__("Please pick a company name other than Company."));
				return false;
			}
			if (!this.values.company_abbr) {
				return false;
			}
			if (this.values.company_abbr.length > 10) {
				return false;
			}

			return true;
		},

		validate_fy_dates: function () {
			// validate fiscal year start and end dates
			const invalid =
				this.values.fy_start_date == "Invalid date" || this.values.fy_end_date == "Invalid date";
			const start_greater_than_end = this.values.fy_start_date > this.values.fy_end_date;

			if (invalid || start_greater_than_end) {
				frappe.msgprint(__("Please enter a valid date for when your financial year begins."));
				return false;
			}

			return true;
		},

		set_fy_dates: function (slide) {
			var country = frappe.wizard.values.country || frappe.defaults.get_default("country");

			if (country) {
				let fy = erpnext.setup.fiscal_years[country];
				let current_year = moment(new Date()).year();
				let next_year = current_year + 1;
				if (!fy) {
					fy = ["01-01", "12-31"];
					next_year = current_year;
				}

				let year_start_date = current_year + "-" + fy[0];
				if (year_start_date > frappe.datetime.get_today()) {
					next_year = current_year;
					current_year -= 1;
				}
				slide.get_field("fy_start_date").set_value(current_year + "-" + fy[0]);
				slide.get_field("fy_end_date").set_value(next_year + "-" + fy[1]);
			}
		},

		load_chart_of_accounts: function (slide) {
			let country = frappe.wizard.values.country || frappe.defaults.get_default("country");

			if (country) {
				frappe.call({
					method: "erpnext.accounts.doctype.account.chart_of_accounts.chart_of_accounts.get_charts_for_country",
					type: "GET",
					args: { country: country, with_standard: true },
					callback: function (r) {
						if (slide.region === country && r.message?.length) {
							const chart = slide.get_field("chart_of_accounts");
							chart.df.options = r.message;
							chart.last_options = null;
							chart.set_options();
							chart.set_value(r.message[0]);
						}
					},
				});
			}
		},

		bind_events: function (slide) {
			let me = this;
			slide.get_input("fy_start_date").on("change", function () {
				var start_date = slide.form.fields_dict.fy_start_date.get_value();
				var year_end_date = frappe.datetime.add_days(frappe.datetime.add_months(start_date, 12), -1);
				slide.form.fields_dict.fy_end_date.set_value(year_end_date);
			});

			slide.get_input("view_coa").on("click", function () {
				let chart_template = slide.form.fields_dict.chart_of_accounts.get_value();
				if (!chart_template) return;

				me.charts_modal(slide, chart_template);
			});

			let suggested_abbr = "";
			slide
				.get_input("company_name")
				.on("input", function () {
					// Keep a custom abbreviation when the company name is edited.
					let current = slide.get_input("company_abbr").val();
					if (current && current !== suggested_abbr) return;

					suggested_abbr = slide
						.get_input("company_name")
						.val()
						.trim()
						.split(/\s+/)
						.map((word) => word.charAt(0))
						.join("")
						.toUpperCase()
						.slice(0, 10);
					slide.get_field("company_abbr").set_value(suggested_abbr);
				})
				.val(frappe.boot.sysdefaults.company_name || "")
				.trigger("change");

			slide
				.get_input("company_abbr")
				.on("change", function () {
					let abbr = slide.get_input("company_abbr").val();
					if (abbr.length > 10) {
						frappe.msgprint(
							__("Company Abbreviation cannot have more than {0} characters", [10])
						);
						abbr = abbr.slice(0, 10);
					}
					slide.get_field("company_abbr").set_value(abbr);
				})
				.val(frappe.boot.sysdefaults.company_abbr || "")
				.trigger("change");
		},

		charts_modal: function (slide, chart_template) {
			let parent = __("All Accounts");

			let dialog = new frappe.ui.Dialog({
				title: chart_template,
				fields: [
					{
						fieldname: "expand_all",
						label: __("Expand All"),
						fieldtype: "Button",
						click: function () {
							// expand all nodes on button click
							coa_tree.load_children(coa_tree.root_node, true);
						},
					},
					{
						fieldname: "collapse_all",
						label: __("Collapse All"),
						fieldtype: "Button",
						click: function () {
							// collapse all nodes
							coa_tree
								.get_all_nodes(coa_tree.root_node.data.value, coa_tree.root_node.is_root)
								.then((data_list) => {
									data_list.map((d) => {
										coa_tree.toggle_node(coa_tree.nodes[d.parent]);
									});
								});
						},
					},
				],
			});

			// render tree structure in the dialog modal
			let coa_tree = new frappe.ui.Tree({
				parent: $(dialog.body),
				label: parent,
				expandable: true,
				// read-only preview: row-mode visuals without actions
				row_style: true,
				method: "erpnext.accounts.utils.get_coa",
				args: {
					chart: chart_template,
					parent: parent,
					doctype: "Account",
				},
				onclick: function (node) {
					parent = node.value;
				},
			});

			$(dialog.body).find("form").css({ display: "flex", flexWrap: "wrap", gap: "1em" });

			dialog.show();
			coa_tree.load_children(coa_tree.root_node, true); // expand all node trigger
		},
	},
];

// Modules pre-selected on the persona slide based on the chosen industry.
// Keys must match the persona_industry option values. Accounting is always on.
erpnext.setup.industry_modules = {
	Manufacturing: ["accounting", "stock", "manufacturing"],
	Retail: ["accounting", "stock"],
	"Wholesale / Distribution": ["accounting", "stock"],
	"E-commerce": ["accounting", "stock"],
	"Services / Consulting": ["accounting", "projects"],
	"Construction / Real Estate": ["accounting", "stock", "projects"],
	"Technology / Software": ["accounting", "projects"],
	Healthcare: ["accounting", "stock"],
	Education: ["accounting", "projects"],
	Agriculture: ["accounting", "stock"],
	"Food & Beverage": ["accounting", "stock", "manufacturing"],
	"Non Profit": ["accounting", "projects"],
	Other: ["accounting"],
};

// Source: https://en.wikipedia.org/wiki/Fiscal_year
// default 1st Jan - 31st Dec

erpnext.setup.fiscal_years = {
	Afghanistan: ["12-21", "12-20"],
	Australia: ["07-01", "06-30"],
	Bangladesh: ["07-01", "06-30"],
	"Costa Rica": ["10-01", "09-30"],
	Egypt: ["07-01", "06-30"],
	Ethiopia: ["07-08", "07-07"],
	"Hong Kong": ["04-01", "03-31"],
	India: ["04-01", "03-31"],
	Iran: ["06-23", "06-22"],
	Kenya: ["07-01", "06-30"],
	Malaysia: ["07-01", "06-30"],
	Myanmar: ["04-01", "03-31"],
	Nepal: ["07-16", "07-15"],
	"New Zealand": ["04-01", "03-31"],
	Pakistan: ["07-01", "06-30"],
	Singapore: ["04-01", "03-31"],
	"South Africa": ["03-01", "02-28"],
	"United Kingdom": ["04-01", "03-31"],
};

// Region presets are supplied by Frappe's country metadata and verified account templates.
// Keep all selections visible before setup creates the company.
erpnext.setup.arabic_review = {
	name: "arabic_review",
	title: "مراجعة إعدادات الشركة",
	help: "راجع العملة والسنة المالية ودليل الحسابات. يمكنك الرجوع لتعديل أي اختيار قبل إنشاء الشركة.",
	fields: [{ fieldtype: "HTML", fieldname: "summary" }],
	before_show() {
		const values = frappe.wizard.values;
		const summary = this.get_field("summary").$wrapper.empty().attr({ dir: "rtl", lang: "ar" });
		const modules = [
			["accounting", "المحاسبة"],
			["stock", "المخزون"],
			["manufacturing", "التصنيع"],
			["projects", "إدارة المشاريع"],
		]
			.filter(([id]) => Number(values["module_" + id]))
			.map(([, label]) => label);
		const rows = [
			["اسم الشركة", values.company_name],
			["الاختصار", values.company_abbr],
			["البلد", __(values.country)],
			["العملة", values.currency],
			["المنطقة الزمنية", values.timezone],
			["مجال النشاط", __(values.persona_industry)],
			["الوحدات المختارة", modules.join("، ")],
			[
				"دليل الحسابات",
				values.chart_of_accounts === "Standard"
					? "دليل الحسابات القياسي"
					: __(values.chart_of_accounts),
			],
			["بداية السنة المالية", values.fy_start_date],
			["نهاية السنة المالية", values.fy_end_date],
		];
		const list = $('<dl class="erpnext-setup-summary">').appendTo(summary);
		for (const [label, value] of rows) {
			$("<dt>").text(label).appendTo(list);
			$("<dd>")
				.append($("<bdi>").text(value || "—"))
				.appendTo(list);
		}
		$("<p>")
			.text(
				"تُستخدم اختيارات الوحدات لفهم احتياجاتك. راجع إعدادات الضرائب والمستودعات قبل إصدار أول فاتورة."
			)
			.appendTo(summary);
	},
};
