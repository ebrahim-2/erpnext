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
		if (frm.doc.docstatus === 1 && frm.doc.handover_to === frappe.session.user && !frm.doc.received_at) {
			frm.add_custom_button("تأكيد استلام الوردية", () =>
				frappe.prompt(
					[
						{
							fieldname: "amount",
							fieldtype: "Data",
							label: "المبلغ المستلم · " + frm.doc.currency,
							reqd: 1,
						},
					],
					async ({ amount }) => {
						await frappe.xcall(
							"erpnext.accounts.doctype.cashbox_close.cashbox_close.accept_handover",
							{ name: frm.doc.name, amount }
						);
						await frm.reload_doc();
					},
					"استلام الصندوق",
					"تأكيد الاستلام"
				)
			);
		}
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
