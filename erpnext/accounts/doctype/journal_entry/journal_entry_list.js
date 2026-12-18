frappe.listview_settings["Journal Entry"] = {
	onload(listview) {
		if (
			frappe.boot.lang === "ar" &&
			frappe.model.can_read("GL Entry") &&
			frappe.model.can_read("Account")
		) {
			listview.page.add_menu_item(__("Offline Accounting"), () =>
				window.location.assign("/assets/erpnext/local/index.html")
			);
		}
	},
	add_fields: ["voucher_type", "posting_date", "total_debit", "company", "remark", "reversal_of"],
	get_indicator: function (doc) {
		if (doc.docstatus === 1) {
			if (doc.reversal_of && doc.voucher_type == "Exchange Rate Revaluation") {
				return [__("Reversal Of Exchange Rate Revaluation"), "blue"];
			}
			return [
				__(doc.voucher_type, null, "Journal Entry"),
				"blue",
				`voucher_type,=,${doc.voucher_type}`,
			];
		}
	},
};
