# License: GNU General Public License v3. See license.txt
"""Opt-in industry starter records. Keep company defaults, prices and permissions unchanged."""
import frappe
from frappe import _

from erpnext.accounts.page.adviser_review.opening_migration import _allow
from erpnext.accounts.page.adviser_review.opening_review import _digest
from erpnext.accounts.pilot_review import manager

# Group labels, selling price lists and native configuration links. No sample products or rates.
PROFILES = {
	"البقالات والسوبرماركت": (
		["مواد غذائية", "مشروبات", "منظفات"],
		["تجزئة", "كرتون"],
		{
			"POS Profile": "نقطة البيع",
			"Mode of Payment": "طرق الدفع",
			"Item": "العبوات والباركود",
			"Batch": "الصلاحية",
			"Item Price": "أسعار البيع",
			"Warehouse": "المستودعات",
			"Customer": "ديون العملاء",
		},
	),
	"تجارة الجملة": (
		["بضائع الجملة", "عبوات الجملة"],
		["جملة", "جملة كميات", "تجزئة"],
		{
			"Price List": "قوائم الأسعار",
			"Customer": "حدود الائتمان",
			"Payment Terms Template": "شروط السداد",
			"Warehouse": "المستودعات",
			"Promotional Scheme": "العروض",
		},
	),
	"الصيدليات": (
		["أدوية", "مستلزمات طبية", "عناية شخصية"],
		["صيدلية", "توريد طبي"],
		{
			"Item": "الأصناف والتتبع",
			"Batch": "الدفعات والصلاحية",
			"Item Alternative": "بدائل الأصناف",
			"Purchase Invoice": "المشتريات ومرتجعاتها",
			"POS Profile": "نقطة البيع",
		},
	),
	"محلات الإلكترونيات": (
		["أجهزة", "ملحقات", "صيانة أجهزة"],
		["أجهزة", "صيانة"],
		{
			"Item": "الأجهزة والضمان",
			"Serial No": "الأرقام التسلسلية",
			"Warranty Claim": "مطالبات الضمان",
			"Maintenance Visit": "زيارات الصيانة",
		},
	),
	"مواد البناء": (
		["مواد إنشائية", "مواد تشطيب", "نقل مواد البناء"],
		["توريد مواد", "مقاولين"],
		{
			"UOM": "الوحدات",
			"Item": "معاملات التحويل",
			"Delivery Note": "التسليم",
			"Project": "المشاريع",
			"Cost Center": "مراكز التكلفة",
		},
	),
	"المطاعم": (
		["مكونات", "وجبات", "مشروبات المطعم"],
		["صالة", "سفري"],
		{
			"POS Profile": "نقطة البيع",
			"BOM": "مكونات الوصفات وتكلفتها",
			"Work Order": "أوامر التحضير",
			"Warehouse": "مخازن المطبخ",
			"Stock Entry": "استهلاك المكونات",
		},
	),
	"الخدمات": (
		["خدمات مهنية", "اشتراكات"],
		["خدمات", "عقود"],
		{
			"Item": "الخدمات",
			"Quotation": "عروض الأسعار",
			"Project": "المشاريع",
			"Cost Center": "مراكز التكلفة",
			"Payment Terms Template": "شروط السداد",
			"Sales Invoice": "الفوترة",
		},
	),
	"الاستيراد والتوزيع": (
		["بضائع مستوردة", "مصاريف شحن"],
		["موزعين", "توريد"],
		{
			"Branch Exchange Rate": "أسعار الفروع",
			"Currency Exchange": "أسعار الصرف",
			"Purchase Receipt": "استلام المشتريات",
			"Landed Cost Voucher": "تكاليف الاستيراد",
			"Delivery Trip": "رحلات التوزيع",
		},
	),
}
EXCHANGE = {
	"Branch Exchange Rate": "أسعار الفروع",
	"Account": "الحسابات",
	"Remittance Record": "الحوالات",
	"Cashbox Close": "جرد الصندوق",
}


@frappe.whitelist()
def options():
	frappe.only_for(("System Manager", "Accounts Manager"))
	return {
		**{title: list(spec[2].items()) for title, spec in PROFILES.items()},
		"تحويلات وصرافة": list(EXCHANGE.items()),
	}


@frappe.whitelist(methods=["POST"])
def prepare(company: str, industry: str, confirmation: str = ""):
	frappe.only_for("System Manager")
	if confirmation:
		frappe.get_doc("Company", company, for_update=True).check_permission("read")
	org = manager(company)
	if org.is_group or industry not in PROFILES or not org.default_currency:
		frappe.throw(_("اختر شركة ونشاطًا من القائمة."))
	groups, lists, _links = PROFILES[industry]
	roots = frappe.get_list(
		"Item Group", filters={"is_group": 1, "parent_item_group": ["is", "not set"]}, pluck="name", limit=2
	)
	if len(roots) != 1:
		frappe.throw(_("راجع المجموعة الرئيسية للأصناف وصلاحية الوصول إليها."))
	names = {
		"Item Group": [f"{g} - {org.abbr}" for g in groups],
		"Price List": [f"{industry} · {label} - {org.abbr}" for label in lists],
	}
	pending = []
	for dt, labels in names.items():
		_allow(dt)
		is_group = dt == "Item Group"
		fields = (
			["parent_item_group", "is_group"] if is_group else ["currency", "enabled", "selling", "buying"]
		)
		current = {
			r.name: r
			for r in frappe.get_list(dt, filters={"name": ["in", labels]}, fields=["name", *fields], limit=0)
		}
		if is_group and current:
			# Only inspect defaults for groups readable by this user and for the selected company.
			defaults = frappe.db.get_values(
				"Item Default",
				filters={
					"parenttype": "Item Group",
					"parentfield": "item_group_defaults",
					"parent": ["in", list(current)],
					"company": company,
				},
				fieldname=["parent", "default_price_list"],
				for_update=bool(confirmation),
				order_by=None,
			)
			if len(defaults) != len(current) or dict(defaults) != dict.fromkeys(
				current, names["Price List"][0]
			):
				frappe.throw(
					_("راجع قائمة البيع الخاصة بهذه الشركة في المجموعات الموجودة قبل تطبيق الإعداد.")
				)
		for label in labels:
			row = current.get(label)
			if not row:
				pending.append([dt, label])
			elif (is_group and (row.is_group or row.parent_item_group != roots[0])) or (
				not is_group
				and (row.currency != org.default_currency or not row.enabled or not row.selling or row.buying)
			):
				frappe.throw(_("يوجد اسم مستخدم بإعدادات مختلفة. راجع المجموعات وقوائم الأسعار أولًا."))
	token = _digest([frappe.session.user, company, industry, names, org.default_currency, roots[0], pending])
	if confirmation and pending and confirmation != token:
		frappe.throw(_("تغيّرت بيانات الإعداد. راجع المعاينة أولًا."))
	# Price List.on_update would otherwise assign a site-wide default on first insert.
	if any(dt == "Price List" for dt, name in pending) and not frappe.db.get_single_value(
		"Selling Settings", "selling_price_list"
	):
		frappe.throw(_("اختر قائمة البيع الافتراضية في إعدادات البيع أولًا حتى لا تتغير تلقائيًا."))
	if confirmation:
		# Create lists before the new groups which reference them.
		for dt, name in sorted(pending, key=lambda record: record[0] == "Item Group"):
			values = (
				dict(
					item_group_name=name,
					parent_item_group=roots[0],
					is_group=0,
					item_group_defaults=[dict(company=company, default_price_list=names["Price List"][0])],
				)
				if dt == "Item Group"
				else dict(price_list_name=name, currency=org.default_currency, enabled=1, selling=1, buying=0)
			)
			frappe.get_doc(dict(doctype=dt, **values)).insert()
	return dict(confirmation=token, currency=org.default_currency, pending=pending, records=names)


@frappe.whitelist()
def item_templates(company: str, industry: str):
	"""Return suggestions only for readable groups. The native Item form still owns validation and saving."""
	org = manager(company)
	if org.is_group or industry not in PROFILES:
		frappe.throw(_("اختر شركة ونشاطًا من القائمة."))
	frappe.has_permission("Item", "create", throw=True)
	labels = {f"{g} - {org.abbr}": g for g in PROFILES[industry][0]}
	names = frappe.get_list(
		"Item Group", filters={"name": ["in", list(labels)], "is_group": 0}, pluck="name", limit=0
	)
	tracking = frappe.db.get_single_value("Stock Settings", "enable_serial_and_batch_no_for_item")
	suggestions = {}
	for name in names:
		label = labels[name]
		service = label in ("خدمات مهنية", "اشتراكات", "صيانة أجهزة", "مصاريف شحن", "نقل مواد البناء")
		batched = label in ("أدوية", "مواد غذائية", "مشروبات", "مكونات")
		serial = label == "أجهزة"
		suggestions[label] = dict(
			tracking_disabled=bool((batched or serial) and not tracking),
			values=dict(
				item_group=name,
				is_stock_item=int(not service),
				is_sales_item=int(label not in ("مكونات", "مصاريف شحن")),
				is_purchase_item=int(label not in ("خدمات مهنية", "اشتراكات", "صيانة أجهزة", "وجبات")),
				include_item_in_manufacturing=int(industry == "المطاعم"),
				allow_alternative_item=int(label == "أدوية"),
				has_batch_no=int(bool(batched and tracking)),
				has_expiry_date=int(bool(batched and tracking)),
				has_serial_no=int(bool(serial and tracking)),
			),
		)
	return suggestions
