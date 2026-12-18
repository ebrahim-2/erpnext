frappe.listview_settings["Payment Entry"] = {
	add_fields: ["unallocated_amount", "party_type"],
	get_indicator: function (doc) {
		if (
			doc.docstatus == 1 &&
			flt(doc.unallocated_amount) > 0 &&
			["Customer", "Supplier"].includes(doc.party_type)
		) {
			return [
				__("Unallocated", null, "Payment Entry"),
				"orange",
				"docstatus,=,1|unallocated_amount,>,0",
			];
		}
	},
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
		if (listview.page.fields_dict.party_type) {
			listview.page.fields_dict.party_type.get_query = function () {
				return {
					filters: {
						name: ["in", Object.keys(frappe.boot.party_account_types)],
					},
				};
			};
		}
	},
};
