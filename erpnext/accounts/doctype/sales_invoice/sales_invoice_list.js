// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

// render
frappe.listview_settings["Sales Invoice"] = {
	add_fields: [
		"customer",
		"customer_name",
		"debit_to",
		"base_grand_total",
		"outstanding_amount",
		"due_date",
		"company",
		"currency",
		"is_return",
	],
	get_indicator: function (doc) {
		const status_colors = {
			Draft: "red",
			Unpaid: "orange",
			Paid: "green",
			Return: "gray",
			"Credit Note Issued": "gray",
			"Unpaid and Discounted": "orange",
			"Partly Paid and Discounted": "yellow",
			"Overdue and Discounted": "red",
			Overdue: "red",
			"Partly Paid": "yellow",
			"Internal Transfer": "darkgrey",
		};

		return [__(doc.status, null, "Sales Invoice"), status_colors[doc.status], "status,=," + doc.status];
	},
	right_column: "grand_total",

	onload: function (listview) {
		if (frappe.boot.lang === "ar") {
			for (const [route, title] of [
				["business-day", "ملخص اليوم"],
				["debt-book", "دفتر الديون"],
				["my-money", __("My Money")],
				["exchange-calculator", "حاسبة الصرف"],
			]) {
				if (frappe.boot.allowed_pages?.includes(route))
					listview.page.add_menu_item(title, () => frappe.set_route(route));
			}
			if (
				(frappe.model.can_read("GL Entry") && frappe.model.can_read("Account")) ||
				(frappe.model.can_read("Sales Invoice") &&
					(frappe.model.can_create("Sales Invoice") || frappe.model.can_create("Payment Entry")))
			) {
				listview.page.add_menu_item(__("Offline Accounting"), () =>
					window.location.assign("/assets/erpnext/local/index.html")
				);
			}
		}

		if (frappe.model.can_create("Delivery Note")) {
			listview.page.add_action_item(__("Delivery Note"), () => {
				erpnext.bulk_transaction_processing.create(listview, "Sales Invoice", "Delivery Note");
			});
		}

		if (frappe.model.can_create("Payment Entry")) {
			listview.page.add_action_item(__("Payment"), () => {
				erpnext.accounts.RecordPaymentDialog.record_from_list(listview);
			});
		}
	},
};
