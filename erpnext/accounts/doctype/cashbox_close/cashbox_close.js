frappe.ui.form.on("Cashbox Close", {
	setup(frm) {
		frm.set_query("account", () => ({
			filters: {
				company: frm.doc.company,
				account_type: ["in", ["Cash", "Bank"]],
				disabled: 0,
				is_group: 0,
			},
		}));
	},
	refresh(frm) {
		frm.fields_dict.count_input.$input?.attr({ inputmode: "decimal", dir: "ltr" });
		frm.set_intro(
			"الجرد يطابق الرصيد الفعلي مع رصيد الحساب حتى تاريخ الجرد وقت الحفظ. لا يوقف الترحيل ولا يعدّل الرصيد. احفظ المسودة لمراجعة الفرق قبل الاعتماد.",
			"blue"
		);
		if (frm.doc.account && frappe.boot.allowed_reports?.["General Ledger"]) {
			frm.add_custom_button("حركة الحساب", () =>
				frappe.set_route("query-report", "General Ledger", {
					company: frm.doc.company,
					account: [frm.doc.account],
					from_date: frm.doc.posting_date,
					to_date: frm.doc.posting_date,
				})
			);
		}
	},
});
