// License: GNU General Public License v3. See license.txt
frappe.listview_settings["Remittance Record"] = {
	add_fields: ["status", "follow_up_date"],
	get_indicator(doc) {
		if (
			["قيد المتابعة", "جاهزة للاستلام"].includes(doc.status) &&
			doc.follow_up_date &&
			doc.follow_up_date <= frappe.datetime.get_today()
		) {
			return ["حان موعد المتابعة", "red", "follow_up_date,<=," + frappe.datetime.get_today()];
		}
		const colors = {
			"قيد المتابعة": "orange",
			"جاهزة للاستلام": "blue",
			"تم الاستلام": "green",
			مرتجعة: "red",
			ملغاة: "gray",
		};
		return [doc.status, colors[doc.status] || "gray", "status,=," + doc.status];
	},
	onload(listview) {
		listview.page.add_menu_item("متابعة اليوم والمتأخر", () =>
			listview.filter_area.add([
				["Remittance Record", "status", "in", ["قيد المتابعة", "جاهزة للاستلام"]],
				["Remittance Record", "follow_up_date", "is", "set"],
				["Remittance Record", "follow_up_date", "<=", frappe.datetime.get_today()],
			])
		);
		listview.page.add_menu_item("حوالات مستلمة بلا سند", () =>
			listview.filter_area.add([
				["Remittance Record", "status", "=", "تم الاستلام"],
				["Remittance Record", "payment_entry", "is", "not set"],
			])
		);
	},
};
