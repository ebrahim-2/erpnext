# License: GNU General Public License v3. See license.txt
"""Create directory records from a disconnected device, without guessing existing identities."""

import re
from datetime import date

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import getdate

from erpnext.selling import local_sales

TYPES = {"customer": "Customer", "supplier": "Supplier", "item": "Item"}
COMMON = {"task", "action", "operation", "actor", "date", "company", "currency", "group", "title"}
FIELDS = {
	"customer": {"type", "mobile", "territory"},
	"supplier": {"type", "mobile"},
	"item": {"code", "unit", "barcode", "tracked"},
}


def _can_create(doctype):
	return (
		frappe.has_permission(doctype, "read")
		and frappe.has_permission(doctype, "create")
		and not get_workflow_name(doctype)
	)


def _options(doctype):
	"""Transfer actual link values as well as their localized labels."""
	if not frappe.has_permission(doctype):
		return []
	if doctype == "UOM":
		return [
			{"name": r.name, "label": _(r.name), "whole": bool(r.must_be_whole_number)}
			for r in frappe.get_list(
				"UOM",
				filters={"enabled": 1},
				fields=["name", "must_be_whole_number"],
				order_by="name",
				limit=1000,
			)
		]
	names = frappe.get_list(
		doctype,
		filters={"is_group": 0},
		pluck="name",
		order_by="name",
		limit=1000,
	)
	return [{"name": name, "label": _(name)} for name in names]


def snapshot(company):
	if local_sales._company(company).is_group:
		return None
	result = {}
	for action, doctype in TYPES.items():
		if not _can_create(doctype):
			continue
		groups = _options(doctype + " Group")
		if groups:
			result[action] = {"groups": groups}
	if "customer" in result:
		result["customer"]["territories"] = _options("Territory")
	if "item" in result:
		units = _options("UOM")
		if units:
			result["item"].update(units=units, auto_code=_auto_code())
		else:
			del result["item"]
	if not result:
		return None
	result["mobile"] = bool(_can_create("Contact"))
	return result


def _auto_code():
	return frappe.db.get_default("item_naming_by") == "Naming Series"


def _text(value, required=True):
	return (
		isinstance(value, str)
		and (not required or value)
		and value == value.strip()
		and len(value) <= 140
		and not re.search(r"[<>\x00-\x1f\x7f]", value)
	)


def _validate(payload):
	if payload.get("actor") != frappe.session.user or frappe.session.user == "Guest":
		raise frappe.PermissionError
	action = payload.get("action")
	if (
		payload.get("task") != "master"
		or not isinstance(action, str)
		or action not in TYPES
		or set(payload) != COMMON | FIELDS[action]
		or not all(_text(payload[k]) for k in COMMON)
		or not re.fullmatch(
			r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", payload["operation"]
		)
	):
		frappe.throw(_("راجع بيانات السجل الجديد."))
	try:
		created = date.fromisoformat(payload["date"])
	except ValueError:
		created = None
	if not created or created.isoformat() != payload["date"] or created > getdate():
		frappe.throw(_("راجع تاريخ إنشاء السجل."))
	if action == "item":
		if (
			not _text(payload["unit"])
			or not _text(payload["code"], False)
			or not isinstance(payload["tracked"], bool)
			or not isinstance(payload["barcode"], str)
			or not re.fullmatch(r"[A-Za-z0-9_.+/-]{0,140}", payload["barcode"])
		):
			frappe.throw(_("راجع رمز الصنف ووحدة القياس والباركود."))
	elif (
		payload["type"] not in ("Individual", "Company", "Partnership")
		or not isinstance(payload["mobile"], str)
		or (payload["mobile"] and not re.fullmatch(r"\+?[0-9]{6,15}", payload["mobile"]))
		or not _text(payload.get("territory", ""), False)
	):
		frappe.throw(_("راجع نوع الطرف ورقم الجوال والمنطقة."))


def _link(doctype, name):
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	if doc.get("is_group") or (doctype == "UOM" and not doc.enabled):
		frappe.throw(_("اختر قيمة متاحة من الدليل ثم أعد المحاولة."))


def _set_party(doc, data):
	if data["mobile"] and not _can_create("Contact"):
		raise frappe.PermissionError
	if data["action"] == "customer":
		if data["territory"]:
			_link("Territory", data["territory"])
		doc.territory = data["territory"] or None
	name_field = data["action"] + "_name"
	# A nonexistent name has no row to lock on PostgreSQL. Serialize offline
	# creators by party type before checking names, including naming-series sites.
	frappe.db.get_value("DocType", doc.doctype, "name", for_update=True)
	# A customer controller may silently rename a duplicate. Never attach an
	# offline transaction to a pre-existing or automatically suffixed party.
	if frappe.db.get_value(doc.doctype, {name_field: data["title"]}, for_update=True):
		frappe.throw(_("الاسم مسجّل من قبل. راجع الدليل لتجنّب تكرار الطرف."))
	doc.set(name_field, data["title"])
	doc.set(data["action"] + "_type", data["type"])
	doc.mobile_no = data["mobile"] or None


def _set_item(doc, data):
	_link("UOM", data["unit"])
	if bool(data["code"]) == _auto_code():
		frappe.throw(_("تغيّرت طريقة ترقيم الأصناف. راجع رمز الصنف في النظام."))
	if data["code"] and frappe.db.exists("Item", data["code"]):
		frappe.throw(_("رمز الصنف مستخدم من قبل. راجع دليل الأصناف."))
	doc.item_code = data["code"]
	doc.item_name = data["title"]
	doc.stock_uom = data["unit"]
	doc.is_stock_item = int(data["tracked"])
	doc.is_purchase_item = doc.is_sales_item = 1
	if data["barcode"]:
		# Prevent the normal duplicate message from revealing another item's name.
		if frappe.db.exists("Item Barcode", {"barcode": data["barcode"]}):
			frappe.throw(_("الباركود مستخدم من قبل. راجع دليل الأصناف."))
		doc.append("barcodes", {"barcode": data["barcode"], "uom": data["unit"]})


@frappe.whitelist(methods=["POST"])
def record(payload: dict):
	"""Use native controllers for names, contacts and validation. Never write an opening balance."""
	_validate(payload)
	company = local_sales._company(payload["company"])
	action = payload["action"]
	doctype = TYPES[action]
	frappe.has_permission(doctype, "read", throw=True)
	operation = payload["operation"]
	key, digest, previous = local_sales._check_receipt(payload["actor"], operation, doctype, payload)
	if previous:
		return previous
	if not _can_create(doctype):
		raise frappe.PermissionError
	if company.is_group or company.default_currency != payload["currency"]:
		frappe.throw(_("راجع الشركة وعملتها."))
	_link(doctype + " Group", payload["group"])
	doc = frappe.new_doc(doctype)
	doc.set(action + "_group", payload["group"])
	if action == "item":
		_set_item(doc, payload)
	else:
		_set_party(doc, payload)
	local_sales._reserve(key, digest)
	doc.insert()
	doc.check_permission("read")
	if doc.disabled or get_workflow_name(doctype, doc):
		frappe.throw(_("راجع حالة السجل واعتماده في النظام."))
	return local_sales.finish_posting(key, doctype, doc.name, operation, company.name, action="master")
