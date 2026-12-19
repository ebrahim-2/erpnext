# License: GNU General Public License v3. See license.txt
"""Reconcile company-currency orders and warehouse documents with their native controllers."""

from collections import defaultdict
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import getdate, today

from erpnext.accounts.local_trade import _positive
from erpnext.accounts.local_trade_stock import InvoiceStock
from erpnext.selling import local_sales

MODES = {
	"quotation": "Quotation",
	"salesOrder": "Sales Order",
	"purchaseOrder": "Purchase Order",
	"deliveryNote": "Delivery Note",
	"purchaseReceipt": "Purchase Receipt",
}
LINKS = {
	"salesOrder": ("Quotation", "prevdoc_docname", "quotation_item"),
	"deliveryNote": ("Sales Order", "against_sales_order", "so_detail"),
	"purchaseReceipt": ("Purchase Order", "purchase_order", "purchase_order_item"),
}
MOVES = {"deliveryNote", "purchaseReceipt"}


def _permitted(dt):
	return all(
		frappe.has_permission(dt, action) for action in ("read", "create", "submit")
	) and not get_workflow_name(dt)


def snapshot(company):
	if local_sales._company(company).is_group or not frappe.has_permission("Item"):
		return []
	available = [
		mode
		for mode, dt in MODES.items()
		if _permitted(dt)
		and frappe.has_permission("Supplier" if mode in ("purchaseOrder", "purchaseReceipt") else "Customer")
	]
	if (
		"salesOrder" in available
		and frappe.get_single_value("Stock Settings", "enable_stock_reservation")
		and _permitted("Stock Reservation Entry")
	):
		available.append("reserve")
	return available


def _check(condition):
	if not condition:
		frappe.throw(_("راجع المستند والطرف والكميات والأسعار والمستودع قبل المزامنة."))


def _lines(data, sale):
	_check(isinstance(data.lines, list) and 1 <= len(data.lines) <= 100)
	total = Decimal(0)
	for line in data.lines:
		_check(
			isinstance(line, dict)
			and set(line) == {"code", "qty", "unit", "rate", "account"}
			and all(isinstance(v, str) and v and len(v) <= 255 for v in line.values())
		)
		total += _positive(line["qty"], quantity=True) * _positive(line["rate"])
	_check(total == _positive(data.total))
	codes = {line["code"] for line in data.lines}
	_check(len(codes) == len(data.lines))
	filters = {
		"name": ["in", sorted(codes)],
		"disabled": 0,
		"has_variants": 0,
		"is_fixed_asset": 0,
		"is_sales_item" if sale else "is_purchase_item": 1,
	}
	items = frappe.get_list("Item", fields=["name", "stock_uom", "is_stock_item"], filters=filters, limit=0)
	units = {item.name: item.stock_uom for item in items}
	_check(all(units.get(row["code"]) == row["unit"] for row in data.lines))
	if any(i.is_stock_item for i in items) and data.mode != "quotation":
		_check(data.warehouse)
	if data.reserve or data.mode in MOVES:
		_check(all(i.is_stock_item for i in items))
	if data.warehouse:
		wh = frappe.get_doc("Warehouse", data.warehouse)
		wh.check_permission("read")
		_check(wh.company == data.company and not wh.is_group and not wh.disabled)


def _link(doc, data):
	if not data.source:
		return
	_check(data.mode in LINKS)
	dt, parent_field, line_field = LINKS[data.mode]
	name = local_sales.original_posting(data.actor, data.source, dt, data.company)
	source = frappe.get_doc(dt, name, for_update=True)
	source.check_permission("read")
	_check(
		source.company == data.company
		and source.docstatus == 1
		and source.currency == data.currency
		and source.get(
			"party_name" if dt == "Quotation" else "supplier" if dt == "Purchase Order" else "customer"
		)
		== data.party
		and source.status not in ("Closed", "Cancelled", "Completed", "Expired", "Lost", "On Hold")
		and getdate(source.transaction_date) <= getdate(data.date)
	)
	if dt == "Quotation":
		_check(not source.valid_till or getdate(source.valid_till) >= getdate(data.date))
		_check(not frappe.db.exists("Sales Order Item", {"prevdoc_docname": name, "docstatus": 1}))
	previous = {r.item_code: r for r in source.items}
	for item in doc.items:
		old = previous.get(item.item_code)
		_check(
			old
			and item.uom == old.uom
			and Decimal(str(old.rate)) == Decimal(str(item.rate))
			and (not old.warehouse or old.warehouse == data.warehouse or dt == "Quotation")
		)
		fulfilled = old.get("delivered_qty") if dt == "Sales Order" else old.get("received_qty")
		_check(Decimal(str(item.qty)) + Decimal(str(fulfilled or 0)) <= Decimal(str(old.qty)))
		item.set(parent_field, name)
		item.set(line_field, old.name)


def _verify(doc, data):
	party_field = (
		"party_name" if data.mode == "quotation" else "customer" if data.trade == "sale" else "supplier"
	)
	_check(
		doc.company == data.company
		and doc.get(party_field) == data.party
		and doc.currency == data.currency
		and getdate(doc.get("posting_date" if data.mode in MOVES else "transaction_date"))
		== getdate(data.date)
		and (data.mode != "quotation" or getdate(doc.valid_till) == getdate(data.due))
		and not doc.get("is_return")
		and len(doc.items) == len(data.lines)
		and Decimal(str(doc.grand_total)) == Decimal(data.total) == Decimal(str(doc.base_grand_total))
		and not doc.get("rounding_adjustment")
		and not doc.get("discount_amount")
		and not doc.get("total_taxes_and_charges")
	)
	for item, line in zip(doc.items, data.lines, strict=True):
		_check(
			item.item_code == line["code"]
			and item.uom == line["unit"]
			and item.conversion_factor == 1
			and Decimal(str(item.qty)) == Decimal(line["qty"])
			and Decimal(str(item.rate)) == Decimal(line["rate"])
			and (not data.warehouse or item.warehouse == data.warehouse)
		)
		if data.mode in ("salesOrder", "purchaseOrder"):
			_check(
				getdate(item.get("delivery_date" if data.mode == "salesOrder" else "schedule_date"))
				== getdate(data.due)
			)


def _verify_posting(doc, data, inventory):
	voucher = {"voucher_type": doc.doctype, "voucher_no": doc.name}
	if data.reserve:
		reserved = frappe.get_all(
			"Stock Reservation Entry",
			filters={**voucher, "docstatus": 1, "warehouse": data.warehouse},
			fields=["voucher_detail_no", "reserved_qty"],
			limit=0,
		)
		totals = defaultdict(Decimal)
		for row in reserved:
			totals[row.voucher_detail_no] += Decimal(str(row.reserved_qty))
		_check(totals == {r.name: Decimal(str(r.qty)) for r in doc.items})
	if inventory:
		inventory.verify(doc, defaultdict(Decimal))
		gl = frappe.get_all(
			"GL Entry", filters={**voucher, "is_cancelled": 0}, fields=["account", "debit", "credit"], limit=0
		)
		_check(sum(Decimal(str(r.debit)) - Decimal(str(r.credit)) for r in gl) == 0)
		if inventory.account:
			delta = sum(
				Decimal(str(r.debit)) - Decimal(str(r.credit)) for r in gl if r.account == inventory.account
			)
			sle = frappe.get_all(
				"Stock Ledger Entry", filters={**voucher, "is_cancelled": 0}, pluck="stock_value_difference"
			)
			_check(delta and delta == sum(Decimal(str(v)) for v in sle))


@frappe.whitelist(methods=["POST"])
def record(payload: dict):
	data = frappe._dict(payload)
	if data.actor != frappe.session.user or data.actor == "Guest":
		raise frappe.PermissionError
	fields = {
		"actor",
		"company",
		"operation",
		"currency",
		"date",
		"task",
		"trade",
		"party",
		"mode",
		"source",
		"warehouse",
		"due",
		"reserve",
		"lines",
		"total",
	}
	_check(isinstance(data.mode, str) and data.mode in MODES and data.task == "order")
	movement = data.mode in MOVES
	_check(
		set(data) == (fields | {"stock"} if movement else fields)
		and isinstance(data.reserve, bool)
		and all(isinstance(data[k], str) and len(data[k]) <= 255 for k in fields - {"lines", "reserve"})
		and all(data[k] for k in fields - {"lines", "reserve", "source", "warehouse"})
	)
	company = local_sales._company(data.company)
	dt = MODES[data.mode]
	key, digest, previous = local_sales._check_receipt(data.actor, data.operation, dt, payload)
	if previous:
		return previous
	rights = snapshot(company.name)
	if data.mode not in rights or (data.reserve and ("reserve" not in rights or data.mode != "salesOrder")):
		raise frappe.PermissionError
	sale = data.mode not in ("purchaseOrder", "purchaseReceipt")
	_check(
		data.trade == ("sale" if sale else "purchase")
		and data.currency == company.default_currency
		and data.date == str(getdate(data.date))
		and data.date <= today()
		and data.due == str(getdate(data.due))
		and data.due >= data.date
		and (not movement or data.due == data.date)
	)
	party = frappe.get_doc("Customer" if sale else "Supplier", data.party)
	party.check_permission("read")
	_check(not party.disabled and party.default_currency in ("", None, data.currency))
	_lines(data, sale)
	inventory = InvoiceStock(company, sale, data.lines, data.date, data.stock) if movement else None
	local_sales._reserve(key, digest)
	doc = frappe.new_doc(dt)
	doc.update(
		dict(
			company=data.company,
			currency=data.currency,
			conversion_rate=1,
			disable_rounded_total=1,
			ignore_pricing_rule=1,
			items=[],
		)
	)
	if data.mode == "quotation":
		doc.update(dict(quotation_to="Customer", party_name=data.party, valid_till=data.due))
	else:
		doc.set("customer" if sale else "supplier", data.party)
	if inventory:
		_check(inventory.warehouse == data.warehouse)
		doc.update(dict(posting_date=data.date, set_posting_time=1, posting_time=inventory.time))
	else:
		doc.transaction_date = data.date
	if data.mode == "salesOrder":
		doc.delivery_date = data.due
		doc.reserve_stock = int(data.reserve)
	if data.mode == "purchaseOrder":
		doc.schedule_date = data.due
	for line in data.lines:
		row = doc.append(
			"items",
			dict(
				item_code=line["code"],
				qty=float(line["qty"]),
				uom=line["unit"],
				stock_uom=line["unit"],
				conversion_factor=1,
				rate=float(line["rate"]),
				warehouse=data.warehouse or None,
			),
		)
		if data.mode == "salesOrder":
			row.delivery_date = data.due
			row.reserve_stock = int(data.reserve)
		if data.mode == "purchaseOrder":
			row.schedule_date = data.due
	_link(doc, data)
	doc.set_missing_values()
	if inventory:
		inventory.apply(doc)
	doc.insert()
	doc.check_permission("read")
	_verify(doc, data)
	if inventory:
		inventory.validate_prices(doc)
	doc.check_permission("submit")
	doc.submit()
	doc.reload()
	_check(doc.docstatus == 1)
	_verify(doc, data)
	_verify_posting(doc, data, inventory)
	return local_sales.finish_posting(key, dt, doc.name, data.operation, data.company)
