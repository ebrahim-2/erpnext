# License: GNU General Public License v3. See license.txt
"""Synchronize one offline stock operation through the normal stock and accounting ledgers."""

import re
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import flt, getdate, nowtime, today

from erpnext.selling.local_sales import _check_receipt, _company, _reserve, finish_posting
from erpnext.stock import local_lots, local_tracking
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


def _can_post(doctype, *, draft=False):
	# Only a standalone movement may wait as a draft. Stock invoices still
	# require the operator's independent permission to post stock.
	return all(frappe.has_permission(doctype, p) for p in ("read", "create")) and (
		frappe.has_permission(doctype, "submit") or (draft and bool(get_workflow_name(doctype)))
	)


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


def standard_rates(company, codes, *, lock=False):
	"""Read only configured costs the user may view. Never invent an opening or replacement rate."""
	if not codes or not local_tracking._readable(
		"Item Standard Cost", ["item_code", "effective_date", "standard_rate", "company"]
	):
		return {}
	filters = {
		"item_code": ["in", list(codes)],
		"company": company,
		"docstatus": 1,
		"effective_date": ["<=", today()],
	}
	visible = frappe.get_list(
		"Item Standard Cost",
		filters=filters,
		fields=["name", "item_code", "standard_rate"],
		order_by="item_code, effective_date desc",
		limit=0,
	)
	if lock:
		# Hidden newer revisions may invalidate a visible cost but cannot expose a rate.
		rows = frappe.db.get_values(
			"Item Standard Cost",
			filters,
			["name", "item_code", "standard_rate"],
			order_by="item_code, effective_date desc",
			for_update=True,
			as_dict=True,
		)
	else:
		rows = visible
	allowed = {r.name for r in visible}
	latest = {r.item_code: r for r in reversed(rows)}
	return {
		code: format(Decimal(str(r.standard_rate)), "f")
		for code, r in latest.items()
		if r.name in allowed
		and 0 < r.standard_rate < 10**12
		and _precise(r.standard_rate, 6) == Decimal(str(r.standard_rate))
	}


def _reorder_levels(items, warehouses, precision):
	# Group-based rules need a complete group balance. Show only rules
	# scoped to an individual visible warehouse on this device.
	meta = frappe.get_meta("Item")
	if meta.get_field("reorder_levels").permlevel not in meta.get_permlevel_access("read"):
		return
	fields = {"warehouse", "warehouse_group", "warehouse_reorder_level"}
	if not fields.issubset(frappe.get_meta("Item Reorder").get_permitted_fieldnames(parenttype="Item")):
		return
	visible = {item.name: item for item in items}
	for rule in frappe.get_all(
		"Item Reorder",
		filters={
			"parenttype": "Item",
			"parentfield": "reorder_levels",
			"parent": ["in", list(visible)],
			"warehouse": ["in", warehouses],
			"warehouse_reorder_level": [">", 0],
		},
		fields=["parent", "warehouse", "warehouse_group", "warehouse_reorder_level"],
		limit=0,
	):
		if rule.warehouse_group and rule.warehouse_group != rule.warehouse:
			continue
		levels = visible[rule.parent].setdefault("reorder", {})
		level = _precise(rule.warehouse_reorder_level, precision)
		if level > Decimal(levels.get(rule.warehouse, "0")):
			levels[rule.warehouse] = format(level, "f")


def snapshot(company):
	from erpnext.accounts.local_trade_stock import variance_accounts

	if not can_access():
		return None
	comp = _company(company)
	if comp.is_group:
		return None
	warehouses = _warehouses(company)
	items = frappe.get_list(
		"Item",
		filters=ITEM_FILTERS,
		fields=[
			"name",
			"item_name",
			"stock_uom",
			"valuation_method",
			"has_serial_no",
			"has_batch_no",
			"has_expiry_date",
		],
		order_by="modified desc, name",
		limit=10001,
	)
	for row in items:
		row.valuation_method = row.valuation_method or comp.valuation_method
	standard = [row.name for row in items[:10000] if row.valuation_method == "Standard Cost"]
	rates = standard_rates(company, standard)
	variance = variance_accounts(company, list(rates)) if comp.enable_perpetual_inventory else {}
	visible = _add_units(
		[row for row in items[:10000] if row.valuation_method != "Standard Cost" or row.name in rates]
	)
	for row in visible:
		if row.name in rates:
			row.standard_rate = rates[row.name]
		if row.name in variance:
			row.variance_account = variance[row.name]
	precision = frappe.get_precision("Bin", "actual_qty")
	# Local arithmetic uses integer millionths. Never silently truncate higher-precision balances.
	if precision > 6:
		return None
	can_batch = local_lots.can_create()
	visible, limited = local_tracking.catalog(visible, company, warehouses, precision, can_batch)
	balances = []
	if visible and warehouses:
		_reorder_levels(visible, warehouses, precision)
		show_reserved = local_tracking._readable("Bin", ["reserved_stock"])
		balances = [
			{
				"item": row.item_code,
				"warehouse": row.warehouse,
				"qty": format(_precise(row.actual_qty, precision), "f"),
				**(
					{"reserved": format(_precise(row.reserved_stock, precision), "f")}
					if row.get("reserved_stock")
					else {}
				),
			}
			for row in frappe.get_list(
				"Bin",
				filters={
					"item_code": ["in", [i.name for i in visible]],
					"warehouse": ["in", warehouses],
					"actual_qty": ["!=", 0],
				},
				fields=["item_code", "warehouse", "actual_qty"]
				+ (["reserved_stock"] if show_reserved else []),
				order_by="item_code, warehouse",
				limit=0,
			)
		]
	return {
		"warehouses": warehouses,
		"items": visible,
		"balances": balances,
		"precision": precision,
		"can_move": _can_post(ENTRY, draft=True),
		"can_invoice": _can_post(ENTRY),
		"can_count": _can_post(COUNT, draft=True),
		"can_batch": can_batch,
		"limited": limited or len(items) > 10000 or len(standard) != len(rates),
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
	if any(item.get(k) != v for k, v in ITEM_FILTERS.items()):
		frappe.throw(_("راجع حركة هذا الصنف في النظام."))
	standard = (item.valuation_method or company.valuation_method) == "Standard Cost"
	if standard != ("standard_rate" in data):
		frappe.throw(_("تغيّرت طريقة تقييم المخزون. حدّث البيانات وراجع الحركة."))
	if standard:
		rate = standard_rates(company.name, [item.name], lock=True).get(item.name)
		if not rate or _number(data.standard_rate) != Decimal(rate):
			frappe.throw(_("تغيّرت التكلفة المعيارية. حدّث البيانات وراجع الحركة."))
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
	if (
		(before == after and not data.count_before)
		or min(after.values()) < 0
		or max(after.values()) >= 10**12
	):
		frappe.throw(_("راجع الكمية ورصيد المستودع."))
	rate = None
	scope = before[data.warehouse]
	if data.count_before:
		scope = _number(data.count_before.get("qty"), zero=True)
	if data.action == "receipt" or (data.action == "count" and not scope):
		rate = _number(data.rate)
	elif data.rate:
		frappe.throw(_("لا تدخل تكلفة لهذه الحركة."))
	if data.standard_rate:
		standard = _number(data.standard_rate)
		if rate and rate != standard:
			frappe.throw(_("استخدم التكلفة المعيارية المعتمدة للصنف."))
		if data.action == "count":
			# An explicit different rate would revalue stock company-wide on submit.
			rate = standard
	# Check company, item and warehouse access before the framework creates a missing Bin.
	for warehouse in sorted(before):
		get_or_make_bin(data.item, warehouse)
	if before != _locked_balances(data.item, before):
		frappe.throw(_("تغير رصيد المستودع. حدّث البيانات وراجع الحركة."))
	return after, rate


def _voucher(data, company, rate):
	# For offline days preserve the order reviewed on the device. Same-day and
	# legacy stock entries retain the server clock, avoiding phone clock skew.
	posting_time = data.recorded_time if data.recorded_time and data.date < today() else nowtime()
	if data.action == "count":
		doc = frappe.new_doc(COUNT)
		doc.update(
			{
				"purpose": COUNT,
				"company": company.name,
				"cost_center": company.cost_center,
				"posting_date": data.date,
				"posting_time": posting_time,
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
			posting_time=posting_time,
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
	if not _can_post(doctype, draft=True):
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
		or (doctype == COUNT and data.date != today() and not data.recorded_time)
		or (
			"recorded_time" in data
			and (
				not isinstance(data.recorded_time, str)
				or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]", data.recorded_time)
			)
		)
	):
		frappe.throw(_("راجع تاريخ الحركة ووقتها وعملة الشركة."))
	qty, item = _validate_item(data, company)
	tracked = bool(item.has_serial_no or item.has_batch_no)
	tracked_count = tracked and doctype == COUNT
	if tracked and data.unit != item.stock_uom:
		frappe.throw(_("استخدم وحدة المخزون لهذه الحركة."))
	if ("count_before" in data) != tracked_count or (
		tracked_count and not isinstance(data.count_before, dict)
	):
		frappe.throw(_("راجع بيانات الجرد والدفعة."))
	after, rate = _movement(data, qty)
	tracking = {data.item: data.tracking} if "tracking" in data else {}
	if tracked_count:
		counted = local_lots.validate_count(data, item, qty)
	else:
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
	if tracked_count:
		doc.items[0].qty = float(counted)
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
	if get_workflow_name(doctype, doc):
		from erpnext.accounts.local_approval import hold

		return hold(doc, key, data.operation, company.name)
	doc.check_permission("submit")
	doc.submit()
	if tracked_count:
		local_lots.verify_count(doc, data, counted)
	else:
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
	if (
		doctype == COUNT
		and data.standard_rate
		and frappe.db.exists(
			"Item Standard Cost",
			{"item_code": item.name, "company": company.name, "revaluation_entry": doc.name},
		)
	):
		frappe.throw(_("لا يمكن تغيير التكلفة المعيارية من الجرد المحلي."))
	if doctype == COUNT and data.reason:
		doc.add_comment(text=data.reason)
	return finish_posting(key, doctype, doc.name, data.operation, data.company)
