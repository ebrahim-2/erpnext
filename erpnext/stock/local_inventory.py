# License: GNU General Public License v3. See license.txt
"""Synchronize one offline stock operation through the normal stock and accounting ledgers."""

import re
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import flt, getdate, nowtime, today

from erpnext.selling.local_sales import _check_receipt, _company, _reserve, finish_posting
from erpnext.stock import local_tracking
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.utils import get_combine_datetime, get_or_make_bin

ENTRY = "Stock Entry"
COUNT = "Stock Reconciliation"
ITEM_FILTERS = {
	"disabled": 0,
	"is_stock_item": 1,
	"is_customer_provided_item": 0,
	"is_fixed_asset": 0,
	"has_variants": 0,
}


def can_access():
	return all(frappe.has_permission(dt) for dt in ("Bin", "Item", "Warehouse", "UOM"))


def _can_post(doctype):
	return all(
		frappe.has_permission(doctype, p) for p in ("read", "create", "submit")
	) and not get_workflow_name(doctype)


def _warehouses(company, names=None):
	filters = {"company": company, "disabled": 0, "is_group": 0}
	if names:
		filters["name"] = ["in", names]
	return frappe.get_list("Warehouse", filters=filters, pluck="name", order_by="name", limit=0)


def _units(names):
	return {
		row.name: bool(row.must_be_whole_number)
		for row in frappe.get_list(
			"UOM",
			filters={"name": ["in", list(names)], "enabled": 1},
			fields=["name", "must_be_whole_number"],
			limit=0,
		)
	}


def _add_units(items):
	if not items:
		return []
	# Item child rows have no independent permissions. Restrict both queries to the visible parents.
	factors = {row.name: {row.stock_uom: 1} for row in items}
	parents = {"parenttype": "Item", "parent": ["in", list(factors)]}
	for row in frappe.get_all(
		"UOM Conversion Detail",
		filters={**parents, "parentfield": "uoms"},
		fields=["parent", "uom", "conversion_factor"],
		order_by="parent, idx",
	):
		if row.conversion_factor > 0 and _precise(row.conversion_factor, 6) == Decimal(
			str(row.conversion_factor)
		):
			factors[row.parent].setdefault(row.uom, row.conversion_factor)
	whole = _units({name for units in factors.values() for name in units})
	by_code = {}
	for row in items:
		if row.stock_uom not in whole:
			continue
		row.units = [
			{"unit": uom, "label": _(uom), "factor": format(Decimal(str(factor)), "f"), "whole": whole[uom]}
			for uom, factor in factors[row.name].items()
			if uom in whole
		]
		row.barcodes = []
		by_code[row.name] = row
	for row in frappe.get_all(
		"Item Barcode",
		filters={**parents, "parentfield": "barcodes"},
		fields=["parent", "barcode", "uom"],
		order_by="parent, idx",
	):
		if item := by_code.get(row.parent):
			unit = row.uom or item.stock_uom
			if unit in whole and unit in factors[item.name]:
				item.barcodes.append({"barcode": row.barcode, "unit": unit})
	return list(by_code.values())


def snapshot(company):
	if not can_access():
		return None
	comp = _company(company)
	if comp.is_group:
		return None
	warehouses = _warehouses(company)
	items = frappe.get_list(
		"Item",
		filters=ITEM_FILTERS,
		fields=["name", "item_name", "stock_uom", "valuation_method", "has_serial_no", "has_batch_no"],
		order_by="modified desc, name",
		limit=2001,
	)
	# Standard Cost reconciliations can revalue the item company-wide. Keep them in Desk.
	visible = _add_units(
		[
			row
			for row in items[:2000]
			if (row.pop("valuation_method", None) or comp.valuation_method) != "Standard Cost"
		]
	)
	precision = frappe.get_precision("Bin", "actual_qty")
	# Local arithmetic uses integer millionths. Never silently truncate higher-precision balances.
	if precision > 6:
		return None
	visible, limited = local_tracking.catalog(visible, company, warehouses, precision)
	balances = []
	if visible and warehouses:
		balances = [
			{
				"item": row.item_code,
				"warehouse": row.warehouse,
				"qty": format(_precise(row.actual_qty, precision), "f"),
			}
			for row in frappe.get_list(
				"Bin",
				filters={
					"item_code": ["in", [i.name for i in visible]],
					"warehouse": ["in", warehouses],
					"actual_qty": ["!=", 0],
				},
				fields=["item_code", "warehouse", "actual_qty"],
				order_by="item_code, warehouse",
				limit=0,
			)
		]
	return {
		"warehouses": warehouses,
		"items": visible,
		"balances": balances,
		"precision": precision,
		"can_move": _can_post(ENTRY),
		"can_count": _can_post(COUNT),
		"limited": limited or len(items) > 2000,
	}


def _number(value, *, zero=False):
	if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", value):
		frappe.throw(_("راجع الكمية أو تكلفة الوحدة."))
	number = Decimal(value)
	if not number and not zero:
		frappe.throw(_("راجع الكمية أو تكلفة الوحدة."))
	return number


def _precise(value, precision):
	return Decimal(str(flt(value, precision)))


def _validate_item(data, company):
	item = frappe.get_doc("Item", data.item, for_update=True)
	item.check_permission("read")
	if (
		any(item.get(k) != v for k, v in ITEM_FILTERS.items())
		or (item.valuation_method or company.valuation_method) == "Standard Cost"
	):
		frappe.throw(_("راجع حركة هذا الصنف في النظام."))
	units = _units({item.stock_uom, data.unit})
	factors = {r.uom: r.conversion_factor for r in item.uoms}
	factors[item.stock_uom] = 1
	factor = _number(data.factor)
	if (
		data.unit not in units
		or item.stock_uom not in units
		or factor != Decimal(str(factors.get(data.unit) or 0))
		or (data.action == "count" and data.unit != item.stock_uom)
	):
		frappe.throw(_("تغيرت وحدة الصنف أو معامل التحويل. حدّث البيانات وراجع الحركة."))
	qty = _number(data.qty, zero=data.action == "count")
	stock_qty = qty * factor
	precision = frappe.get_precision("Bin", "actual_qty")
	if (
		stock_qty >= 10**12
		or (units[data.unit] and qty % 1)
		or (units[item.stock_uom] and stock_qty % 1)
		or _precise(qty, precision) != qty
		or _precise(stock_qty, precision) != stock_qty
	):
		frappe.throw(_("الكمية لا تناسب دقة وحدة القياس."))
	return stock_qty, item


def _locked_balances(item, warehouses):
	# Read the latest committed physical balance under the same locks used to submit the voucher.
	# Lock both ends in Bin name order, including a destination with no previous stock.
	rows = frappe.db.get_values(
		"Bin",
		{"item_code": item, "warehouse": ["in", list(warehouses)]},
		["warehouse", "actual_qty"],
		order_by="name",
		for_update=True,
	)
	precision = frappe.get_precision("Bin", "actual_qty")
	return {warehouse: _precise(qty, precision) for warehouse, qty in rows}


def _movement(data, qty):
	before = {data.warehouse: _number(data.before, zero=True)}
	if data.action == "transfer":
		if not isinstance(data.target, str) or not data.target or data.target == data.warehouse:
			frappe.throw(_("اختر مستودعًا آخر للتحويل."))
		before[data.target] = _number(data.target_before, zero=True)
	elif data.target:
		frappe.throw(_("راجع المستودع."))
	if set(_warehouses(data.company, list(before))) != set(before):
		raise frappe.PermissionError
	after = before.copy()
	if data.action == "count":
		after[data.warehouse] = qty
	elif data.action == "receipt":
		after[data.warehouse] += qty
	else:
		after[data.warehouse] -= qty
		if data.action == "transfer":
			after[data.target] += qty
	if before == after or min(after.values()) < 0 or max(after.values()) >= 10**12:
		frappe.throw(_("راجع الكمية ورصيد المستودع."))
	rate = None
	if data.action == "receipt" or (data.action == "count" and not before[data.warehouse]):
		rate = _number(data.rate)
	elif data.rate:
		frappe.throw(_("لا تدخل تكلفة لهذه الحركة."))
	# Check company, item and warehouse access before the framework creates a missing Bin.
	for warehouse in sorted(before):
		get_or_make_bin(data.item, warehouse)
	if before != _locked_balances(data.item, before):
		frappe.throw(_("تغير رصيد المستودع. حدّث البيانات وراجع الحركة."))
	return after, rate


def _voucher(data, company, rate):
	if data.action == "count":
		doc = frappe.new_doc(COUNT)
		doc.update(
			{
				"purpose": COUNT,
				"company": company.name,
				"cost_center": company.cost_center,
				"posting_date": data.date,
				"posting_time": nowtime(),
				"set_posting_time": 1,
			}
		)
		doc.append(
			"items",
			{
				"item_code": data.item,
				"warehouse": data.warehouse,
				"qty": float(data.qty),
				"valuation_rate": float(rate) if rate else None,
			},
		)
	else:
		receipt = data.action == "receipt"
		doc = make_stock_entry(
			item_code=data.item,
			company=company.name,
			qty=float(data.qty),
			from_warehouse=None if receipt else data.warehouse,
			to_warehouse=data.warehouse if receipt else data.target,
			posting_date=data.date,
			posting_time=nowtime(),
			rate=float(rate) if rate else None,
			do_not_save=True,
		)
		doc.items[0].uom = data.unit
		doc.items[0].conversion_factor = float(data.factor)
		doc.items[0].set_basic_rate_manually = int(receipt)
		doc.remarks = data.reason or ""
	return doc


@frappe.whitelist(methods=["POST"])
def record(payload: dict):
	"""Submit atomically. A lost response can be replayed even after stock has changed."""
	data = frappe._dict(payload)
	if data.actor != frappe.session.user or not can_access():
		raise frappe.PermissionError
	if (
		data.task != "inventory"
		or data.action not in ("transfer", "receipt", "issue", "count")
		or not all(
			isinstance(data.get(k), str) and data.get(k)
			for k in ("company", "currency", "operation", "item", "unit", "date", "warehouse")
		)
		or (
			data.reason is not None
			and (not isinstance(data.reason, str) or len(data.reason) > 240 or re.search("[<>]", data.reason))
		)
		or (data.action == "issue" and not (data.reason or "").strip())
	):
		frappe.throw(_("راجع بيانات حركة المخزون."))
	company = _company(data.company)
	doctype = COUNT if data.action == "count" else ENTRY
	if not _can_post(doctype):
		raise frappe.PermissionError
	key, digest, previous = _check_receipt(data.actor, data.operation, doctype, payload)
	if previous:
		return previous
	if (
		company.is_group
		or company.default_currency != data.currency
		or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", data.date)
		or str(getdate(data.date)) != data.date
		or data.date > today()
		or (doctype == COUNT and data.date != today())
	):
		frappe.throw(_("راجع تاريخ الحركة وعملة الشركة. يجب تسجيل الجرد في اليوم نفسه."))
	qty, item = _validate_item(data, company)
	after, rate = _movement(data, qty)
	tracking = {data.item: data.tracking} if "tracking" in data else {}
	if (item.has_serial_no or item.has_batch_no) and (data.unit != item.stock_uom or data.action == "count"):
		frappe.throw(_("استخدم وحدة المخزون لهذه الحركة. جرد الأصناف المتتبعة متاح في النظام عند الاتصال."))
	local_tracking.validate(
		[item],
		tracking,
		data.warehouse,
		{data.item: qty},
		company.name,
		inward=data.action == "receipt",
		issue=data.action == "issue",
	)
	doc = _voucher(data, company, rate)
	local_tracking.apply(doc, tracking)
	# A backdated movement cannot safely cross another posting, even when the net
	# physical quantity is unchanged. Do not trigger automatic revaluation of later stock.
	if frappe.db.get_value(
		"Stock Ledger Entry",
		{
			"company": company.name,
			"item_code": data.item,
			"warehouse": ["in", list(after)],
			"is_cancelled": 0,
			"posting_datetime": [">", get_combine_datetime(data.date, doc.posting_time)],
		},
		for_update=True,
	):
		frappe.throw(_("توجد حركة مخزون أحدث. راجع ترتيب الحركات في النظام."))
	_reserve(key, digest)
	doc.insert()
	doc.check_permission("read")
	doc.check_permission("submit")
	if get_workflow_name(doctype, doc):
		frappe.throw(_("تحتاج هذه الحركة إلى موافقة في النظام."))
	doc.submit()
	local_tracking.verify(doc, tracking)
	row = doc.items[0]
	if (
		len(doc.items) != 1
		or row.item_code != data.item
		or doc.company != data.company
		or str(doc.posting_date) != data.date
		or (rate and Decimal(str(row.valuation_rate if doctype == COUNT else row.basic_rate)) != rate)
		or after != _locked_balances(data.item, after)
	):
		frappe.throw(_("الرصيد أو تكلفة الوحدة لا يطابقان الحركة المسجلة على الجهاز."))
	if doctype == COUNT and data.reason:
		doc.add_comment(text=data.reason)
	return finish_posting(key, doctype, doc.name, data.operation, data.company)
