// License: GNU General Public License v3. See license.txt
frappe.ui.form.on("Remittance Record", {
	setup(frm) {
		for (const field of ["sent_currency", "received_currency", "fee_currency"]) {
			frm.set_query(field, () => ({ filters: { enabled: 1 } }));
		}
		for (const field of ["customer", "supplier"]) {
			frm.set_query(field, () => ({ filters: { disabled: 0 } }));
		}
		frm.set_query("payment_entry", () => {
			const incoming = frm.doc.direction === "واردة";
			const party = incoming ? frm.doc.customer : frm.doc.supplier;
			const filters = {
				company: frm.doc.company,
				docstatus: ["<", 2],
				payment_type: incoming ? "Receive" : "Pay",
				[incoming ? "paid_to_account_currency" : "paid_from_account_currency"]: incoming
					? frm.doc.received_currency
					: frm.doc.sent_currency,
				[incoming ? "received_amount" : "paid_amount"]: incoming
					? frm.doc.received_amount
					: frm.doc.sent_amount,
			};
			if (party) {
				filters.party_type = incoming ? "Customer" : "Supplier";
				filters.party = party;
			}
			return { filters };
		});
		frm.set_query("fee_entry", () => ({
			filters: { company: frm.doc.company, docstatus: ["<", 2], voucher_type: "Journal Entry" },
		}));
	},
	direction(frm) {
		if (frm.doc.direction === "واردة") frm.set_value("supplier", null);
		else frm.set_value("customer", null);
	},
	status(frm) {
		if (frm.doc.status === "تم الاستلام" && !frm.doc.received_on)
			frm.set_value("received_on", frappe.datetime.get_today());
		if (!["تم الاستلام", "مرتجعة"].includes(frm.doc.status)) frm.set_value("received_on", null);
	},
	refresh(frm) {
		const doc = frm.doc;
		const incoming = doc.direction === "واردة";
		const open = ["قيد المتابعة", "جاهزة للاستلام"].includes(doc.status);
		const closed = ["مرتجعة", "مرفوضة", "ملغاة"].includes(doc.status);
		frm.set_intro(
			"الحوالة للمتابعة. راجع كل مسودة واعتمدها في شاشة السند أو القيد لتحديث الرصيد.",
			"blue"
		);
		if (open && doc.follow_up_date && doc.follow_up_date <= frappe.datetime.get_today()) {
			frm.set_intro("حان موعد متابعة هذه الحوالة.", "orange");
		}
		if (frm.is_new()) return;
		for (const [field, type, label] of [
			["payment_entry", "Payment Entry", "سند الحوالة"],
			["fee_entry", "Journal Entry", "قيد العمولة"],
		]) {
			const name = doc[field];
			if (!name || !frappe.model.can_read(type)) continue;
			frappe.db.get_value(type, name, "docstatus").then(({ message }) => {
				if (frm.doc.name !== doc.name || frm.doc[field] !== name || !message) return;
				const state = ["مسودة للمراجعة", "معتمد", "ملغى، راجع الارتباط"][message.docstatus];
				frm.set_df_property(field, "description", label + " · " + state);
			});
		}
		if (!frm.perm[0]?.write || closed) return;
		if (open) {
			frm.add_custom_button("تأكيد الاستلام", () => {
				frappe.prompt(
					[
						{
							fieldname: "received_on",
							fieldtype: "Date",
							label: "تاريخ الاستلام",
							default: frappe.datetime.get_today(),
							reqd: 1,
						},
						{
							fieldname: "received_currency",
							fieldtype: "Link",
							options: "Currency",
							label: "عملة الاستلام",
							default: doc.received_currency || doc.sent_currency,
							reqd: 1,
						},
						{
							fieldname: "received_amount",
							fieldtype: "Currency",
							options: "received_currency",
							label: "صافي المبلغ المستلم",
							default: doc.received_amount || "",
							reqd: 1,
						},
					],
					async (values) => {
						await frm.set_value({ ...values, status: "تم الاستلام" });
						await frm.save();
					},
					"تأكيد استلام الحوالة",
					"حفظ الاستلام"
				);
			});
		}
		if (
			!doc.payment_entry &&
			(!incoming || doc.status === "تم الاستلام") &&
			frappe.model.can_create("Payment Entry")
		) {
			const label = incoming ? "مسودة سند قبض" : "مسودة سند دفع";
			frm.add_custom_button(label, () => draft("payment", label));
		}
		if (!doc.fee_entry && doc.fee > 0 && frappe.model.can_create("Journal Entry")) {
			frm.add_custom_button("مسودة قيد العمولة", () => draft("fee", "مسودة قيد العمولة"));
		}

		function draft(kind, title) {
			if (frm.is_dirty()) return frappe.msgprint("احفظ التعديلات أولًا.");
			const fee = kind === "fee";
			if (!fee && !(incoming ? doc.customer : doc.supplier)) {
				return frappe.msgprint(
					incoming ? "اختر العميل واحفظ الحوالة أولًا." : "اختر المورّد واحفظ الحوالة أولًا."
				);
			}
			const currency = fee ? doc.fee_currency : incoming ? doc.received_currency : doc.sent_currency;
			const filters = { company: doc.company, account_currency: currency, is_group: 0, disabled: 0 };
			const fields = [
				{
					fieldname: "account",
					fieldtype: "Link",
					options: "Account",
					label: "الصندوق أو الحساب البنكي",
					reqd: 1,
					get_query: () => ({ filters: { ...filters, account_type: ["in", ["Cash", "Bank"]] } }),
					description: fee
						? "تُسجّل هذه العمولة كمصروف على الشركة."
						: "تُنشأ مسودة على حساب الطرف. راجع تخصيص المبلغ للفواتير قبل الاعتماد.",
				},
			];
			if (fee)
				fields.push({
					fieldname: "expense",
					fieldtype: "Link",
					options: "Account",
					label: "حساب مصروف العمولة",
					reqd: 1,
					get_query: () => ({ filters: { ...filters, root_type: "Expense" } }),
				});
			frappe.prompt(
				fields,
				async (values) => {
					const name = await frappe.xcall(
						"erpnext.accounts.doctype.remittance_record.remittance_record.create_draft",
						{ name: doc.name, modified: doc.modified, kind, ...values }
					);
					await frm.reload_doc();
					frappe.set_route("Form", fee ? "Journal Entry" : "Payment Entry", name);
				},
				title,
				"إنشاء مسودة للمراجعة"
			);
		}
	},
});
