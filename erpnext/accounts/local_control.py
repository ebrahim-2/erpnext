# License: GNU General Public License v3. See license.txt
"""Additional operator restrictions. Never grant document access through a policy."""
from decimal import Decimal
from uuid import UUID

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

DEVICE = "Local Work Device"
POLICY = "Local Operator Policy"
CONTROLLED = {
	"Sales Invoice",
	"POS Invoice",
	"Purchase Invoice",
	"Sales Order",
	"Purchase Order",
	"Delivery Note",
	"Purchase Receipt",
	"Payment Entry",
	"Journal Entry",
	"Stock Entry",
	"Stock Reconciliation",
}


@frappe.whitelist(methods=["POST"])
def pulse(company: str, pending: int, review: int, version: int):
	from erpnext.selling.local_sales import check_profile

	key = frappe.get_request_header("X-ERPNext-Profile")
	try:
		valid_key = isinstance(key, str) and str(UUID(key)) == key
	except ValueError:
		valid_key = False
	if not valid_key or min(pending, review, version) < 0 or max(pending, review, version) > 10000000:
		frappe.throw(_("راجع بيانات الجهاز."))
	check_profile()
	frappe.get_doc("Company", company).check_permission("read")
	user = frappe.session.user
	values = dict(last_seen=now_datetime(), pending=pending, review=review, version=version)
	# Lock existing rows only. Locking an absent UUID before insertion can
	# deadlock two unrelated first-time registrations in the same index gap.
	if frappe.db.exists(DEVICE, key):
		device = frappe.db.get_value(
			DEVICE, key, ["user", "company", "revoked"], as_dict=True, for_update=True
		)
		if not device or device.revoked or device.user != user or device.company != company:
			raise frappe.PermissionError
		frappe.db.set_value(DEVICE, key, values, update_modified=False)
	else:
		# Only the authenticated owner can register. No device privileges are granted.
		frappe.get_doc(dict(doctype=DEVICE, profile_id=key, user=user, company=company, **values)).insert(
			ignore_permissions=True
		)
	return {"upgrade": version < int(frappe.conf.get("local_min_client_version") or 0)}


def authorize(doc, method):
	if doc.doctype not in CONTROLLED or not doc.get("company"):
		return
	policy = frappe.db.get_value(
		POLICY, dict(user=frappe.session.user, company=doc.company), "*", as_dict=True
	)
	if policy:
		enforce(doc, method, policy)


def enforce(doc, method, policy):
	def require(condition, reason):
		if condition:
			frappe.throw(_("يلزم اعتماد مسؤول مخوّل") + " · " + reason, frappe.PermissionError)

	cancelling = method == "before_cancel"
	require(cancelling and not policy.allow_cancel, "إلغاء")
	require(not cancelling and doc.get("is_return") and not policy.allow_return, "مرتجع")
	# Native stock and accounting documents can carry branch dimensions on
	# packed items, taxes and deductions independently of the parent.
	rows = [doc]
	for table in ("items", "accounts", "packed_items", "taxes", "deductions", "additional_costs"):
		rows.extend(doc.get(table) or [])
	for row in rows:
		require(
			policy.cost_center and row.get("cost_center") and row.get("cost_center") != policy.cost_center,
			"مركز التكلفة",
		)
		for field in (
			"warehouse",
			"set_warehouse",
			"s_warehouse",
			"t_warehouse",
			"from_warehouse",
			"to_warehouse",
			"rejected_warehouse",
			"target_warehouse",
			"set_target_warehouse",
			"set_from_warehouse",
			"set_reserve_warehouse",
			"supplier_warehouse",
		):
			require(policy.warehouse and row.get(field) and row.get(field) != policy.warehouse, "المستودع")
	if policy.cost_center:
		for amount_field, center_field in (
			("write_off_amount", "write_off_cost_center"),
			("loyalty_amount", "loyalty_redemption_cost_center"),
		):
			center = doc.get(center_field)
			require(doc.get(amount_field) and center and center != policy.cost_center, "مركز التكلفة")
	if policy.maximum:
		amount = max(
			abs(Decimal(str(doc.get(k) or 0)))
			for k in (
				"base_grand_total",
				"base_rounded_total",
				"base_total",
				"base_paid_amount",
				"base_received_amount",
				"total_debit",
				"total_credit",
				"total_incoming_value",
				"total_outgoing_value",
				"difference_amount",
			)
		)
		if doc.doctype == "Stock Reconciliation":
			gross = sum(abs(Decimal(str(i.get("amount_difference") or 0))) for i in doc.get("items") or [])
			amount = max(amount, gross)
		require(amount > Decimal(str(policy.maximum)), "حد العملية")
	if cancelling:
		return
	if policy.discount < 100:
		for row in doc.get("items") or []:
			line = max(flt(row.get("discount_percentage")), 100 if row.get("is_free_item") else 0)
			if price := flt(row.get("price_list_rate")):
				line = max(line, 100 * (1 - flt(row.get("rate")) / price))
			require(line > policy.discount + 1e-7, "خصم الصنف")
	if doc.get("discount_amount") or doc.get("additional_discount_percentage"):
		discount = abs(flt(doc.get("discount_amount")))
		basis = abs(flt(doc.get("total")))
		if doc.get("apply_discount_on") == "Grand Total":
			basis = abs(flt(doc.get("grand_total"))) + discount
		require(
			max(
				abs(flt(doc.get("additional_discount_percentage"))),
				100 * discount / (basis or 1),
			)
			> policy.discount + 1e-7,
			"خصم الفاتورة",
		)
	if (
		not policy.allow_rate
		and doc.doctype
		in (
			"Sales Invoice",
			"Purchase Invoice",
			"POS Invoice",
			"Sales Order",
			"Purchase Order",
			"Delivery Note",
			"Purchase Receipt",
		)
		and not doc.get("is_return")
	):
		from erpnext.accounts.pilot_review import quote_for

		base = frappe.get_cached_value("Company", doc.company, "default_currency")
		if doc.currency != base:
			day = doc.get("posting_date") or doc.get("transaction_date")
			center = (
				doc.get("cost_center")
				or policy.cost_center
				or frappe.get_cached_value("Company", doc.company, "cost_center")
			)
			rates = frappe.get_all(
				"Branch Exchange Rate",
				filters={"company": doc.company, "cost_center": center, "date": ["<=", day], "docstatus": 1},
				fields=["date", "cost_center", "from_currency", "to_currency", "buying_rate", "selling_rate"],
				order_by="date desc,creation desc",
			)
			rate = quote_for(
				rates, center, doc.currency, base, day, doc.doctype.startswith(("Sales", "POS", "Delivery"))
			)
			require(
				rate is None or abs(rate - Decimal(str(doc.conversion_rate))) > Decimal("0.000000001"),
				"سعر الصرف",
			)


@frappe.whitelist(methods=["POST"])
def prepare_roles():
	frappe.only_for("System Manager")
	profiles = {
		"مبيعات الفرع": ["Sales User"],
		"أمين المخزون": ["Stock User"],
		"محاسب الفرع": ["Accounts User"],
		"مسؤول الاعتماد": ["Accounts Manager"],
	}
	for name, roles in profiles.items():
		if not frappe.db.exists("Role Profile", name):
			frappe.get_doc(
				dict(doctype="Role Profile", role_profile=name, roles=[{"role": role} for role in roles])
			).insert()
	return list(profiles)


@frappe.whitelist(methods=["POST"])
def restrict_branch(policy: str):
	"""Apply explicit native restrictions, never silently broaden an existing allow-list."""
	frappe.only_for("System Manager")
	doc = frappe.get_doc(POLICY, policy)
	doc.check_permission("write")
	if (
		doc.user in ("Administrator", "Guest", frappe.session.user)
		or not doc.cost_center
		or not doc.warehouse
	):
		frappe.throw(_("اختر موظفًا آخر ومركز تكلفة ومستودعًا."))
	frappe.db.get_value("User", doc.user, "name", for_update=True)
	for dt, value in (
		("Company", doc.company),
		("Cost Center", doc.cost_center),
		("Warehouse", doc.warehouse),
	):
		frappe.get_doc(dt, value).check_permission("read")
		current = frappe.get_all(
			"User Permission",
			filters={"user": doc.user, "allow": dt},
			fields=["for_value", "apply_to_all_doctypes", "hide_descendants"],
		)
		if current:
			if any(
				row.for_value != value or not row.apply_to_all_doctypes or not row.hide_descendants
				for row in current
			):
				frappe.throw(_("راجع صلاحيات المستخدم الحالية قبل تقييد الفرع."))
			continue
		frappe.get_doc(
			dict(
				doctype="User Permission",
				user=doc.user,
				allow=dt,
				for_value=value,
				apply_to_all_doctypes=1,
				hide_descendants=1,
			)
		).insert()
	return doc.user
