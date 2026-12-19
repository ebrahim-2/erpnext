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
			مرفوضة: "red",
			ملغاة: "gray",
		};
		return [doc.status, colors[doc.status] || "gray", "status,=," + doc.status];
	},
	onload(listview) {
		listview.page.add_menu_item("مطابقة الحوالات", reconcileNetwork);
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

function reconcileNetwork() {
	const fields = [
		{
			fieldname: "company",
			label: "الشركة",
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
			reqd: 1,
		},
		{ fieldname: "network", label: "الشبكة", fieldtype: "Data", reqd: 1 },
		{
			fieldname: "from_date",
			label: "من تاريخ",
			fieldtype: "Date",
			default: frappe.datetime.month_start(),
			reqd: 1,
		},
		{
			fieldname: "to_date",
			label: "إلى تاريخ",
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{ fieldname: "results", fieldtype: "HTML" },
	];
	const dialog = new frappe.ui.Dialog({
		title: "مطابقة الحوالات",
		fields,
		primary_action_label: "مطابقة",
		async primary_action(values) {
			const out = dialog.fields_dict.results.$wrapper.empty();
			const result = await frappe.xcall(
				"erpnext.accounts.doctype.remittance_record.remittance_record.reconcile_network",
				values
			);
			out.empty();
			const add = (text) => $("<p>").text(text).appendTo(out);
			add("حسب تاريخ تسجيل الحوالة وصلاحياتك. قارن المبالغ بكشف الشبكة. العمولة مستقلة.");
			for (const row of result.rows) {
				$("<h5>")
					.text(
						{
							YER: "ريال يمني قديم",
							YRN: "ريال يمني جديد",
							SAR: "ريال سعودي",
							USD: "دولار أمريكي",
						}[row.currency] || row.currency
					)
					.appendTo(out);
				for (const [key, label] of Object.entries({
					received: "المقبوض",
					sent: "المدفوع",
					fees: "العمولات",
				}))
					add(label + " " + row[key] + " · المعتمد " + row[key + "_posted"]);
			}
			for (const issue of result.issues) {
				const line = add(issue.reference + " · " + issue.reason + " ");
				$("<a>")
					.attr("href", frappe.utils.get_form_link("Remittance Record", issue.name))
					.text("مراجعة")
					.appendTo(line);
			}
			if (!result.rows.length && !result.issues.length) add("لا توجد حركات متاحة في هذه الفترة.");
		},
	});
	dialog.show();
}
