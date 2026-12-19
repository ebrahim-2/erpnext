// License: GNU General Public License v3. See license.txt
frappe.ui.form.on("Local Operator Policy", {
	refresh(frm) {
		if (frm.is_new() || !frappe.user.has_role("System Manager")) return;
		frm.add_custom_button("تقييد الوصول للفرع", () => {
			if (frm.is_dirty()) return frappe.msgprint("احفظ التعديلات أولًا.");
			frappe.confirm(
				"تقييد الموظف بهذه الشركة ومركز التكلفة والمستودع في صلاحيات المستخدم لجميع المستندات؟ تبقى القيود حتى تعديل صلاحيات المستخدم.",
				async () => {
					await frappe.xcall("erpnext.accounts.local_control.restrict_branch", {
						policy: frm.doc.name,
					});
					frappe.show_alert("تم تطبيق صلاحيات الفرع");
				}
			);
		});
	},
});
