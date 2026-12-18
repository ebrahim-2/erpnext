// License: GNU General Public License v3. See license.txt
frappe.ui.form.on("Branch Exchange Rate", {
	setup(frm) {
		frm.set_query("cost_center", () => ({
			filters: { company: frm.doc.company, is_group: 0, disabled: 0 },
		}));
		for (const field of ["from_currency", "to_currency"])
			frm.set_query(field, () => ({ filters: { name: ["in", ["YER", "YRN", "SAR", "USD"]] } }));
	},
	company(frm) {
		frm.set_value("cost_center", "");
	},
});
