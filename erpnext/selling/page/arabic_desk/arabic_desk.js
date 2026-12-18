frappe.pages["arabic-desk"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Arabic Desk"), single_column: true });
	const root = $('<section class="arabic-desk" dir="rtl" lang="ar"></section>').appendTo(page.main);
	const content = $('<div class="ad-content"></div>').appendTo(root);
	const nav = $('<nav aria-label="التنقل"></nav>').prependTo(root);
	const can_read = (type) => frappe.model.can_read(type);
	const can_create = (type) => frappe.model.can_create(type);
	const company = () => frappe.defaults.get_user_default("Company");
	const mode_key = "erpnext:advanced:" + frappe.session.user;
	let advanced = localStorage.getItem(mode_key) === "1";
	let tab = 0;
	let generation = 0;

	function button(parent, label, icon, action) {
		const control = $('<button type="button"></button>').appendTo(parent).on("click", action);
		control.append(frappe.utils.icon(icon, "md"));
		$("<span>").text(label).appendTo(control);
		return control;
	}

	function action(type, label, icon, defaults = {}) {
		if (can_create(type)) {
			button(content, label, icon, () => frappe.new_doc(type, defaults));
		}
	}

	function list(type, label, icon) {
		if (can_read(type)) button(content, label, icon, () => frappe.set_route("List", type));
	}

	function hint(text) {
		$("<p>").text(text).appendTo(content);
	}

	function heading(text) {
		$("<h3>").text(text).appendTo(content);
	}

	function quick_invoice(initial = {}, draft_id) {
		const dialog = new frappe.ui.Dialog({
			title: "فاتورة بيع سريعة",
			fields: [
				{
					fieldname: "company",
					label: "الشركة",
					fieldtype: "Link",
					options: "Company",
					default: initial.company || company(),
					reqd: 1,
				},
				{
					fieldname: "customer",
					label: "العميل",
					fieldtype: "Link",
					options: "Customer",
					default: initial.customer,
					reqd: 1,
				},
				{
					fieldname: "item_code",
					label: "الصنف",
					fieldtype: "Link",
					options: "Item",
					default: initial.item_code,
					reqd: 1,
					get_query: () => ({ filters: { disabled: 0, is_sales_item: 1 } }),
				},
				{ fieldname: "qty", label: "الكمية", fieldtype: "Float", default: initial.qty || 1, reqd: 1 },
			],
			primary_action_label: "مراجعة الفاتورة",
			primary_action(values) {
				if (!(values.qty > 0)) return frappe.msgprint("أدخل كمية أكبر من صفر.");
				dialog.hide();
				frappe.new_doc("Sales Invoice", {}, (doc) => pending.set(doc, { ...values, draft_id }));
			},
		});
		dialog.show();
	}

	// Only this page can stage a quick invoice. Pass it through the normal
	// field events so ERPNext resolves customer terms, item prices and taxes.
	const pending = new WeakMap();
	frappe.ui.form.on("Sales Invoice", "onload_post_render", async (frm) => {
		const values = pending.get(frm.doc);
		if (!values || !frm.is_new()) return;
		pending.delete(frm.doc);
		await frm.set_value("company", values.company);
		await frm.set_value("customer", values.customer);
		const row = frm.doc.items.find((item) => !item.item_code) || frm.add_child("items");
		await frappe.model.set_value(row.doctype, row.name, "item_code", values.item_code);
		await frappe.model.set_value(row.doctype, row.name, "qty", values.qty);
		frm.refresh_field("items");
		if (values.draft_id) {
			const draft_id = values.draft_id;
			const invoice = frm.doc;
			frappe.confirm(
				"هل تريد حفظ الفاتورة في النظام كمسودة؟ يمكنك مراجعة التفاصيل وتعديلها قبل الاعتماد.",
				async () => {
					if (!navigator.onLine || frm.doc !== invoice || !frm.is_new()) return;
					const local = localStorage.getItem(draft_id);
					if (!local || JSON.parse(local).synced) {
						return frappe.msgprint("حُذفت هذه النسخة المحلية أو سبقت مزامنتها.");
					}
					await frm.save();
					if (
						!frm.is_new() &&
						frm.doc.docstatus === 0 &&
						localStorage.getItem(draft_id) === local
					) {
						localStorage.setItem(
							draft_id,
							JSON.stringify({ ...JSON.parse(local), synced: true })
						);
						frappe.show_alert("حُفظت الفاتورة كمسودة في النظام.");
					}
				},
				null,
				"مزامنة كمسودة",
				"مراجعة فقط"
			);
		}
	});

	const prefix = "erpnext:invoice:v1:" + encodeURIComponent(frappe.session.user) + ":";
	const bytes = new TextEncoder();
	async function key(password, salt) {
		const material = await crypto.subtle.importKey("raw", bytes.encode(password), "PBKDF2", false, [
			"deriveKey",
		]);
		return crypto.subtle.deriveKey(
			{ name: "PBKDF2", salt, iterations: 600000, hash: "SHA-256" },
			material,
			{ name: "AES-GCM", length: 256 },
			false,
			["encrypt", "decrypt"]
		);
	}

	function offline_form() {
		if (!window.crypto?.subtle) return frappe.msgprint("يتطلب تشفير المسودات اتصال HTTPS.");
		const dialog = new frappe.ui.Dialog({
			title: "مسودة على هذا الجهاز",
			fields: [
				{ fieldname: "company", label: "اسم الشركة", fieldtype: "Data", default: company(), reqd: 1 },
				{ fieldname: "customer", label: "رمز العميل", fieldtype: "Data", reqd: 1 },
				{ fieldname: "item_code", label: "رمز الصنف", fieldtype: "Data", reqd: 1 },
				{ fieldname: "qty", label: "الكمية", fieldtype: "Float", default: 1, reqd: 1 },
				{
					fieldname: "password",
					label: "عبارة مرور للمسودة",
					fieldtype: "Password",
					reqd: 1,
					description:
						"استخدم 12 حرفًا على الأقل. لن تتمكن من استعادة المسودة إذا نسيت العبارة أو حذفت بيانات المتصفح.",
				},
			],
			primary_action_label: "حفظ مشفّر على الجهاز",
			async primary_action({ password, company, customer, item_code, qty }) {
				if (password.length < 12 || !(qty > 0))
					return frappe.msgprint("تحقّق من طول عبارة المرور والكمية.");
				dialog.disable_primary_action();
				try {
					const salt = crypto.getRandomValues(new Uint8Array(16));
					const iv = crypto.getRandomValues(new Uint8Array(12));
					const data = bytes.encode(JSON.stringify({ company, customer, item_code, qty }));
					const encrypted = await crypto.subtle.encrypt(
						{ name: "AES-GCM", iv },
						await key(password, salt),
						data
					);
					localStorage.setItem(
						prefix + crypto.randomUUID(),
						JSON.stringify({
							date: Date.now(),
							salt: [...salt],
							iv: [...iv],
							data: [...new Uint8Array(encrypted)],
						})
					);
					dialog.hide();
					tab = 2;
					render();
				} catch {
					dialog.enable_primary_action();
					frappe.msgprint("تعذّر الحفظ. تحقق من مساحة التخزين واستخدام اتصال آمن.");
				}
			},
		});
		dialog.fields_dict.password.disable_password_checks();
		dialog.show();
	}

	function drafts() {
		if (!can_create("Sales Invoice")) return;
		heading("المسودات المحلية");
		hint(
			"يمكنك تسجيل مسودة هنا عند انقطاع الاتصال ما دامت الصفحة مفتوحة. عند عودة الاتصال راجع الفاتورة ثم اختر «مزامنة كمسودة». يمكنك حذف النسخة المحلية بعد المزامنة."
		);
		if (!window.crypto?.subtle) return hint("يتطلب تشفير المسودات اتصال HTTPS.");
		button(content, "مسودة فاتورة دون اتصال", "file-plus", offline_form);
		for (const id of Object.keys(localStorage).filter((k) => k.startsWith(prefix))) {
			let blob;
			try {
				blob = JSON.parse(localStorage.getItem(id));
			} catch {
				blob = null;
			}
			const label = blob?.date ? new Date(blob.date).toLocaleString("ar") : "مسودة غير مقروءة";
			if (blob?.synced) {
				hint("تمت المزامنة · " + label);
			} else
				button(content, "مراجعة · " + label, "lock-open", () => {
					if (!navigator.onLine) return frappe.msgprint("أعد الاتصال لفتح نموذج الفاتورة.");
					const unlock = frappe.prompt(
						[{ fieldname: "passphrase", fieldtype: "Password", label: "عبارة المرور", reqd: 1 }],
						async ({ passphrase }) => {
							try {
								const secret = await key(passphrase, new Uint8Array(blob.salt));
								const decoded = await crypto.subtle.decrypt(
									{ name: "AES-GCM", iv: new Uint8Array(blob.iv) },
									secret,
									new Uint8Array(blob.data)
								);
								quick_invoice(JSON.parse(new TextDecoder().decode(decoded)), id);
							} catch {
								frappe.msgprint("تعذّر فتح المسودة. تحقق من عبارة المرور وسلامة البيانات.");
							}
						},
						"فتح المسودة",
						"مراجعة"
					);
					unlock.fields_dict.passphrase.disable_password_checks();
				});
			button(content, "حذف النسخة المحلية · " + label, "trash-2", () =>
				frappe.confirm("هل تريد حذف هذه المسودة من الجهاز نهائيًا؟", () => {
					localStorage.removeItem(id);
					render();
				})
			);
		}
	}

	function invoice() {
		if (can_create("Sales Invoice")) {
			button(content, "فاتورة بيع سريعة", "invoice-add", () =>
				navigator.onLine ? quick_invoice() : offline_form()
			);
		}
		if (
			(can_read("GL Entry") && can_read("Account")) ||
			(can_read("Sales Invoice") && (can_create("Sales Invoice") || can_create("Payment Entry")))
		) {
			button(content, __("Offline Accounting"), "cloud-sync", () =>
				window.location.assign("/assets/erpnext/local/index.html")
			);
		}
	}

	function recent() {
		if (!can_read("Sales Invoice")) return;
		const ticket = generation;
		heading("آخر الفواتير");
		const region = $('<div aria-live="polite"></div>').text("جارٍ التحميل…").appendTo(content);
		const filters = company() ? { company: company() } : {};
		frappe.db
			.get_list("Sales Invoice", {
				fields: ["name", "customer_name", "currency", "grand_total", "status"],
				filters,
				order_by: "modified desc",
				limit: 5,
			})
			.then((rows) => {
				if (ticket !== generation) return;
				region.empty();
				if (!rows.length) region.text("لا توجد فواتير لعرضها بعد.");
				for (const row of rows) {
					const line = $('<button type="button" class="ad-entry">')
						.appendTo(region)
						.on("click", () => frappe.set_route("Form", "Sales Invoice", row.name));
					const party = $("<span>").appendTo(line);
					$("<bdi>")
						.text(row.customer_name || row.name)
						.appendTo(party);
					$("<small>")
						.text(__(row.status) + " · " + row.name)
						.appendTo(party);
					$('<bdi dir="ltr">').text(format_currency(row.grand_total, row.currency)).appendTo(line);
				}
			})
			.catch(() => region.text("تعذّر تحميل الفواتير. تحقق من الاتصال ثم أعد المحاولة."));
	}

	function create() {
		heading("معاملة جديدة");
		invoice();
		action("Payment Entry", "سند قبض", "money-receive", {
			payment_type: "Receive",
			party_type: "Customer",
		});
		action("Payment Entry", "سند دفع", "money-send", { payment_type: "Pay", party_type: "Supplier" });
		action("Customer", "إضافة عميل", "user-plus");
		action("Purchase Invoice", "تسجيل مصروف بفاتورة شراء", "receipt");
		action("Item", "إضافة صنف", "package");
		if (!content.find("button").length) hint("لا توجد صلاحيات لإنشاء هذه المعاملات.");
		hint("راجع الحسابات والعملة والضرائب في النموذج قبل الحفظ والاعتماد.");
		drafts();
	}

	function more() {
		heading("خيارات العمل");
		for (const [name, title, icon] of [
			["business-health", "صحة النشاط", "heart"],
			["party-balances", "أرصدة الطرف بالعملات", "wallet"],
			["business-day", "ملخص اليوم", "calendar"],
			["debt-book", "دفتر الديون", "book-open"],
			["my-money", __("My Money"), "wallet"],
			["exchange-calculator", "حاسبة الصرف", "calculator"],
			["adviser-review", "مراجعة التأسيس", "settings"],
		]) {
			if (frappe.boot.allowed_pages?.includes(name))
				button(content, title, icon, () => frappe.set_route(name));
		}
		button(content, advanced ? "التبديل إلى الوضع المبسّط" : "عرض الأدوات المتقدمة", "settings", () => {
			advanced = !advanced;
			localStorage.setItem(mode_key, advanced ? "1" : "0");
			render();
		});
		list("Remittance Record", "الحوالات", "money-send");
		list("Item", "الأصناف", "package");
		list("Payment Entry", "سندات الدفع والقبض", "wallet");
		if (advanced) {
			list("Journal Entry", "قيود اليومية", "book-open");
			list("Stock Entry", "حركات المخزون", "boxes");
			list("Purchase Invoice", "فواتير الشراء", "receipt");
			list("Supplier", "الموردون", "truck");
		}
		button(content, "فتح واجهة النظام الكاملة", "layout-grid", () => frappe.set_route("home"));
		heading("مساعدة");
		hint(
			"استخدم سند القبض عند استلام المال من عميل وسند الدفع عند سداد مستحقات مورد. اربط السند بالفاتورة المعنية قبل الاعتماد."
		);
		hint(
			"لتثبيت التطبيق، اختر إضافة إلى الشاشة الرئيسية من قائمة المتصفح أو من قائمة المشاركة على iPhone."
		);
	}

	const tabs = [
		[
			"الرئيسية",
			"house",
			() => {
				const header = $("<header>").appendTo(content);
				$("<strong>")
					.text(company() || "أعمالي")
					.appendTo(header);
				$("<div>").text(frappe.datetime.str_to_user(frappe.datetime.get_today())).appendTo(header);
				invoice();
				if (can_create("Payment Entry"))
					action("Payment Entry", "استلام دفعة", "money-receive", {
						payment_type: "Receive",
						party_type: "Customer",
					});
				recent();
				if (!can_read("Sales Invoice")) list("Remittance Record", "الحوالات", "money-send");
				list("Item", "الأصناف", "package");
			},
		],
		[
			"المبيعات",
			"receipt",
			() => {
				heading("المبيعات");
				invoice();
				list("Sales Invoice", "كل الفواتير", "list");
				list("Sales Order", "أوامر البيع", "package");
				list("Quotation", "عروض الأسعار", "file-text");
				if (advanced) list("Delivery Note", "إشعارات التسليم", "truck");
				recent();
				if (!content.find("button").length && !can_read("Sales Invoice"))
					hint("لا تتوفر صلاحية عرض المبيعات.");
			},
		],
		["إضافة", "plus", create],
		[
			"العملاء",
			"users",
			() => {
				heading("العملاء");
				action("Customer", "عميل جديد", "user-plus");
				list("Customer", "دليل العملاء", "users");
				if (!content.find("button").length) hint("لا تتوفر صلاحية إدارة العملاء.");
				else hint("ابحث في دليل العملاء قبل إضافة عميل لتجنّب تكرار بياناته.");
			},
		],
		["المزيد", "menu", more],
	];

	function render() {
		generation++;
		content.empty();
		nav.children().each((i, el) => el.setAttribute("aria-current", i === tab ? "page" : "false"));
		tabs[tab][2]();
	}
	tabs.forEach(([label, icon], i) =>
		button(nav, label, icon, () => {
			tab = i;
			render();
			root[0].scrollIntoView({ block: "nearest" });
		})
	);
	$(wrapper).on("show", render);
};
