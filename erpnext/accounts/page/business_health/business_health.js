// License: GNU General Public License v3. See license.txt
frappe.pages["business-health"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: "صحة النشاط", single_column: true });
	const output = $('<div class="p-3" dir="rtl" lang="ar" aria-live="polite">').appendTo(page.main);
	const labels = {
		late: "فواتير بيع متأخرة",
		due: "فواتير شراء متأخرة أو مستحقة خلال سبعة أيام",
		cash: "فروق الجرد المعتمدة هذا الشهر",
		transfers: "حوالات بانتظار الاستلام",
		low: "أصناف عند حد الأمان أو دونه",
		idle: "أصناف متوفرة بلا حركة منذ ٩٠ يومًا",
	};
	let request = 0;
	const company = page.add_field({
		fieldname: "company",
		fieldtype: "Link",
		options: "Company",
		label: "الشركة",
		default: frappe.defaults.get_user_default("Company"),
		change: refresh,
	});
	page.set_secondary_action("تحديث", refresh);
	$(wrapper).on("show", () => {
		const name = frappe.route_options?.company;
		if (name) {
			frappe.route_options = null;
			company.set_value(name);
		}
		refresh();
	});
	function describe(r) {
		if (r.item_name)
			return [
				r.item_name,
				r.qty + " " + __(r.stock_uom),
				r.last_date ? "آخر حركة " + r.last_date : "حد الأمان " + r.safety_stock,
			];
		if (r.account) return [r.account, r.posting_date, format_currency(r.difference, r.currency)];
		if (r.network) return [r.network, r.reference_no, r.follow_up_date];
		return [
			r.customer_name || r.supplier_name,
			r.due_date,
			format_currency(r.outstanding_amount, r.party_account_currency),
		];
	}
	async function refresh() {
		const id = ++request,
			name = company.get_value();
		output.text(name ? "جارٍ المراجعة…" : "اختر الشركة");
		if (!name) return;
		try {
			const data = await frappe.xcall("erpnext.accounts.page.business_health.business_health.review", {
				company: name,
			});
			if (id !== request) return;
			output.empty();
			$("<p>")
				.text(name + " · حسب السجلات والمستودعات المتاحة لك. تُعرض أول عشر نتائج من كل مجموعة.")
				.appendTo(output);
			if (data.periods) {
				const [now, last] = data.periods;
				$("<h5>").text("نتيجة النشاط حسب القيود المرحلة").appendTo(output);
				for (const r of data.periods) {
					$("<p>")
						.text(
							[
								r.start + " — " + r.end,
								"صافي النتيجة " + format_currency(r.net, r.currency),
								r.margin != null ? "هامش صافي الربح " + r.margin + "٪" : "",
								r.exchange != null
									? "صافي فروق الصرف " + format_currency(r.exchange, r.currency)
									: "",
							]
								.filter(Boolean)
								.join(" · ")
						)
						.appendTo(output);
				}
				if (now.margin != null && last.margin != null && now.margin < last.margin)
					$("<p>")
						.text(
							"هامش هذا الشهر حتى اليوم أقل من الشهر الماضي كاملًا. راجع الإيرادات والمصروفات."
						)
						.appendTo(output);
				output.append(
					frappe.ui.button({
						label: "الأرباح والخسائر",
						onclick: () =>
							frappe.set_route("query-report", "Profit and Loss Statement", { company: name }),
					})
				);
			}
			for (const [key, title] of Object.entries(labels)) {
				const section = data[key];
				if (!section) continue;
				const { rows, doctype, filters } = section;
				$('<h5 class="mt-4">')
					.text(title + " · " + (rows.length > 10 ? "أكثر من ١٠" : rows.length))
					.appendTo(output);
				for (const r of rows.slice(0, 10)) {
					const line = $('<div class="py-2 border-bottom">').appendTo(output);
					$("<div>").text(describe(r).filter(Boolean).join(" · ")).appendTo(line);
					$("<a>")
						.attr("href", frappe.utils.get_form_link(doctype, r.name))
						.text(r.name)
						.appendTo(line);
				}
				if (filters && rows.length)
					output.append(
						frappe.ui.button({
							label: "عرض القائمة",
							onclick: () => frappe.set_route("List", doctype, filters),
						})
					);
			}
			if (!Object.keys(data).length) output.text("لا توجد سجلات متاحة حسب صلاحياتك.");
		} catch (e) {
			if (id === request) output.text("تعذّر تحميل المؤشرات. تحقّق من الصلاحيات والاتصال.");
			console.error(e);
		}
	}
};
