# License: GNU General Public License v3. See license.txt
"""Linked credit/debit notes for all or part of a local invoice."""

import re
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import getdate, nowtime

from erpnext.accounts import local_fx, local_pos, local_taxes, local_trade
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
from erpnext.accounts.local_trade_stock import InvoiceStock, _stock_value, variance_accounts
from erpnext.accounts.utils import get_currency_precision
from erpnext.controllers.sales_and_purchase_return import get_return_against_item_fields, make_return_doc
from erpnext.selling import local_sales
from erpnext.stock.local_inventory import _precise


def _original(data, company, doctype):
	name = local_sales.original_posting(data.actor, data.source, doctype, company.name)
	doc = frappe.get_doc(doctype, name, for_update=True)
	doc.check_permission("read")
	if doc.owner != data.actor or doc.company != company.name:
		raise frappe.PermissionError
	sale = data.trade == "sale"
	total = local_trade._positive(data.total)
	if (
		doc.docstatus != 1
		or doc.is_return
		or bool(doc.update_stock) != ("stock" in data)
		or doc.get("is_pos")
		or doc.get("is_paid")
		or doc.get("paid_amount")
		or company.is_group
		or getdate(doc.posting_date) > getdate(data.date)
		or (doc.outstanding_amount != 0 if data.cash else doc.outstanding_amount <= 0)
		or len(doc.items) != len(data.lines)
	):
		frappe.throw(_("راجع الفاتورة ورصيدها وحركة المخزون قبل الإرجاع."))
	if data.cash:
		local_pos.verify_paid(doc, data.date)
	frappe.get_doc("Customer" if sale else "Supplier", data.party).check_permission("read")
	account = frappe.get_doc("Account", data.control)
	account.check_permission("read")
	if account.company != company.name or account.disabled or account.is_group:
		frappe.throw(_("راجع حساب الطرف وعملته."))
	local_trade._validate_lines(
		data.lines, company, sale, total, update_stock=bool(doc.update_stock), adjustment=data.adjustment
	)
	rate = local_fx.validate(company, data.currency, account.account_currency, total, data.lines, data.fx)
	local_taxes.validate(company, data.trade, data.lines, total, data.adjustment, rate)
	return doc


def _remaining(source):
	# Lock all submitted notes for this already-authorized invoice, including those
	# posted by another cashier. Do not rely on the device's last known quantities.
	remaining = {r.name: Decimal(str(r.qty)) for r in source.items}
	notes = frappe.db.get_values(
		source.doctype,
		{"return_against": source.name, "docstatus": 1, "is_return": 1},
		"name",
		for_update=True,
		pluck=True,
	)
	if notes:
		reference = get_return_against_item_fields(source.doctype)
		for name, qty, factor in frappe.db.get_values(
			source.doctype + " Item",
			{"parent": ["in", notes]},
			[reference, "qty", "conversion_factor"],
			for_update=True,
		):
			if name not in remaining or qty >= 0 or not factor:
				frappe.throw(_("راجع المرتجعات السابقة في النظام."))
			remaining[name] += Decimal(str(qty)) * Decimal(str(factor))
	return remaining


def _selection(source, data):
	quantities = data.get("quantities", [r["qty"] for r in data.lines])
	if not isinstance(quantities, list) or len(quantities) != len(source.items):
		frappe.throw(_("حدّد الكمية المرتجعة لكل صنف."))
	remaining = _remaining(source)
	selected = {}
	precision = get_currency_precision()
	for item, line, raw in zip(source.items, data.lines, quantities, strict=True):
		if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,6})?", raw):
			frappe.throw(_("راجع الكمية المرتجعة."))
		qty = Decimal(raw)
		if not qty:
			continue
		amount = qty * Decimal(line["rate"])
		base = amount * Decimal(str(source.conversion_rate))
		if (
			qty > remaining[item.name]
			or _precise(qty, item.precision("qty")) != qty
			or round(amount, precision) != amount
			or round(base, precision) != base
		):
			frappe.throw(_("راجع الكمية المتبقية ودقة مبلغ المرتجع."))
		selected[item.name] = qty
	lines = [
		{**line, "qty": str(selected[row.name])}
		for row, line in zip(source.items, data.lines, strict=True)
		if row.name in selected
	]
	rate = Decimal(str(source.conversion_rate))
	projection = local_taxes.amounts(lines, data.adjustment, rate)
	total = projection.total
	base_total = total * rate
	credit = total if source.party_account_currency == source.currency else base_total
	if not total or (not data.cash and credit > Decimal(str(source.outstanding_amount))):
		frappe.throw(_("أدخل كمية للمرتجع دون تجاوز الرصيد المتبقي على الفاتورة."))
	return selected, total, base_total, credit, projection


def _inventory(data, company, source, selected):
	if not source.update_stock:
		return None
	if not isinstance(data.stock, dict):
		frappe.throw(_("راجع المستودع وأرصدة الأصناف المرتجعة."))
	stock = data.stock.copy()
	if company.enable_perpetual_inventory and data.trade == "purchase":
		stock.setdefault("account", source.items[0].expense_account)
	# Negative quantities invert the original flow: a sales return receives
	# stock, a purchase return issues it. Lock only bins affected by this note.
	signed = [
		{**line, "qty": str(-selected[row.name])}
		for row, line in zip(source.items, data.lines, strict=True)
		if row.name in selected
	]
	return InvoiceStock(company, data.trade == "sale", signed, data.date, stock)


class _SourceStock:
	"""Validate the original voucher's historical SLEs without comparing them to current bins."""

	def __init__(self, inventory):
		self.warehouse = inventory.warehouse
		self.account = inventory.account
		self.sale = inventory.sale

	def verify(self, source, expected):
		rows = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_type": source.doctype, "voucher_no": source.name, "is_cancelled": 0},
			fields=[
				"voucher_detail_no",
				"warehouse",
				"item_code",
				"actual_qty",
				"stock_value_difference",
				"valuation_rate",
			],
		)
		by_detail = {row.voucher_detail_no: row for row in rows}
		# Use the original posting date, including any lines excluded from this
		# partial note. Revaluation since then must not rewrite its purchase cost.
		history = frappe.db.get_values(
			"Item Standard Cost",
			{
				"company": source.company,
				"docstatus": 1,
				"item_code": ["in", [item.item_code for item in source.items]],
				"effective_date": ["<=", source.posting_date],
			},
			["item_code", "standard_rate"],
			order_by="effective_date asc",
		)
		rates = {code: Decimal(str(rate)) for code, rate in history}
		variance = variance_accounts(source.company, rates) if self.account and not self.sale else {}
		precision = frappe.get_precision("GL Entry", "debit_in_account_currency")
		for item in source.items:
			row = by_detail.get(item.name)
			if (
				len(rows) != len(source.items)
				or not row
				or row.warehouse != self.warehouse
				or row.item_code != item.item_code
				or row.actual_qty != (-item.qty if self.sale else item.qty)
				or (self.sale and row.stock_value_difference >= 0)
			):
				frappe.throw(_("راجع حركات المخزون للفاتورة الأصلية."))
			_stock_value(source, item, row, self.sale, self.account, rates, variance, expected)
			if self.sale and self.account:
				cost = _precise(-row.stock_value_difference, precision)
				expected[(item.expense_account, "", True)] += cost
				expected[(self.account, "", False)] += cost


def _make_note(source, selected, data, inventory, projection):
	note = make_return_doc(source.doctype, source.name)
	note.update(
		{
			"posting_date": data.date,
			"posting_time": inventory.time if inventory else nowtime(),
			"set_posting_time": 1,
			"update_stock": source.update_stock,
			"update_outstanding_for_self": int(bool(data.cash)),
			"payment_schedule": [],
			"payment_terms_template": None,
		}
	)
	reference = get_return_against_item_fields(source.doctype)
	for row in list(note.items):
		qty = selected.get(row.get(reference))
		if not qty:
			note.remove(row)
			continue
		if qty > -Decimal(str(row.qty)):
			frappe.throw(_("تجاوزت الكمية المرتجعة الكمية المتبقية."))
		row.qty = row.stock_qty = -float(qty)
		if data.trade == "purchase":
			row.received_qty = row.qty
		if inventory:
			row.warehouse = inventory.warehouse
	if inventory:
		inventory.apply(note)
	# Native outstanding validation runs before recalculation on insert. The
	# mapper's full total can otherwise turn a partial note into an unapplied one.
	if data.adjustment:
		note.apply_discount_on = "Net Total"
		note.discount_amount = -float(projection.discount)
		note.additional_discount_percentage = 0
		note.disable_rounded_total = 1
	note.calculate_taxes_and_totals()
	return note


def _validate_note(note, source, data, selected, total, base_total, projection):
	sale = data.trade == "sale"
	if (
		not note.is_return
		or note.return_against != source.name
		or bool(note.update_outstanding_for_self) != bool(data.cash)
		or note.update_stock != source.update_stock
		or note.company != source.company
		or note.get("customer" if sale else "supplier") != data.party
		or note.get("debit_to" if sale else "credit_to") != data.control
		or note.currency != source.currency
		or note.party_account_currency != source.party_account_currency
		or note.conversion_rate != source.conversion_rate
		or getdate(note.posting_date) != getdate(data.date)
		or note.rounding_adjustment
		or Decimal(str(note.grand_total)) != -total
		or Decimal(str(note.base_grand_total)) != -base_total
		or len(note.items) != len(selected)
	):
		frappe.throw(_("لا يطابق المرتجع الأصناف والمبالغ المحدّدة."))
	reference = get_return_against_item_fields(source.doctype)
	dimensions = ["cost_center", "project", *get_accounting_dimensions()]
	originals = [item for item in source.items if item.name in selected]
	local_taxes.verify(note, data.adjustment, projection)
	for row, item, net in zip(note.items, originals, projection.net, strict=True):
		qty = selected[item.name]
		if (
			row.get(reference) != item.name
			or row.item_code != item.item_code
			or row.uom != item.uom
			or row.conversion_factor != 1
			or Decimal(str(row.qty)) != -qty
			or row.rate != item.rate
			or Decimal(str(row.amount)) != -qty * Decimal(str(item.rate))
			or Decimal(str(row.net_amount)) != -net
			or Decimal(str(row.base_net_amount)) != -net * Decimal(str(note.conversion_rate))
			or row.expense_account != item.expense_account
			or (sale and row.income_account != item.income_account)
			or (source.update_stock and row.warehouse != item.warehouse)
			or any((row.get(k) or "") != (item.get(k) or "") for k in dimensions)
		):
			frappe.throw(_("راجع كميات المرتجع وأسعاره ووحداته."))


def _verify_allocation(source, note, data, credit, remaining):
	# Check the actual link and both balances, not only the note's grand total.
	entries = frappe.get_all(
		"Payment Ledger Entry",
		filters={"voucher_type": note.doctype, "voucher_no": note.name, "delinked": 0},
		fields=[
			"against_voucher_type",
			"against_voucher_no",
			"account",
			"party",
			"amount_in_account_currency",
		],
	)
	if (
		Decimal(str(source.outstanding_amount)) != remaining
		or any(
			r.against_voucher_type != source.doctype
			or r.against_voucher_no != source.name
			or r.account != data.control
			or r.party != data.party
			for r in entries
		)
		or sum(Decimal(str(r.amount_in_account_currency)) for r in entries) != -credit
	):
		frappe.throw(_("لم يُخصم مبلغ المرتجع من رصيد الفاتورة الأصلية."))


@frappe.whitelist(methods=["POST"])
def record(payload: dict):
	"""Submit one linked note and verify it atomically, preserving the original invoice."""
	data = frappe._dict(payload)
	if (
		data.task != "return"
		or not isinstance(data.lines, list)
		or not all(
			isinstance(data.get(k), str) and data[k]
			for k in (
				"actor",
				"operation",
				"date",
				"currency",
				"company",
				"source",
				"trade",
				"total",
				"party",
				"control",
			)
		)
	):
		frappe.throw(_("راجع بيانات المرتجع."))
	company = local_trade._authorize(data.actor, data.company, data.trade, data.date)
	doctype = local_trade.INVOICES[data.trade]
	key, digest, previous = local_sales._check_receipt(data.actor, data.operation, doctype, payload)
	if previous:
		return local_pos.replay(previous, data.cash, data.company)
	if "cash" in data:
		if data.trade != "sale" or data.fx:
			local_pos.invalid()
		local_pos.validate(data.cash, company, data.currency, data.date, None, refund=True)
	frappe.has_permission(doctype, "create", throw=True)
	if not get_workflow_name(doctype):
		frappe.has_permission(doctype, "submit", throw=True)
	sale = data.trade == "sale"
	source = _original(data, company, doctype)
	selected, total, base_total, credit, projection = _selection(source, data)
	inventory = _inventory(data, company, source, selected)
	original_lines = data.lines
	if inventory and inventory.account and not sale:
		original_lines = [{**line, "account": inventory.account} for line in original_lines]
	outstanding = Decimal(str(source.outstanding_amount))
	local_trade._validate_invoice(
		source,
		company.name,
		sale,
		data.party,
		data.control,
		original_lines,
		Decimal(data.total),
		data.currency,
		source.posting_date,
		inventory,
		data.fx,
		data.adjustment,
	)
	local_trade._verify_ledger(
		source,
		sale,
		data.control,
		data.party,
		original_lines,
		Decimal(data.total),
		_SourceStock(inventory) if inventory else None,
		data.fx,
		expected_outstanding=outstanding,
		adjustment=data.adjustment,
	)
	lines = [
		{**line, "qty": str(selected[row.name])}
		for row, line in zip(source.items, original_lines, strict=True)
		if row.name in selected
	]
	fx = {**data.fx, "base_total": format(base_total, "f")} if data.fx else None
	local_sales._reserve(key, digest)
	note = _make_note(source, selected, data, inventory, projection)
	note.insert()
	note.check_permission("read")
	_validate_note(note, source, data, selected, total, base_total, projection)
	if inventory:
		inventory.validate_prices(note)
	if get_workflow_name(doctype, note):
		from erpnext.accounts.local_approval import hold

		return hold(note, key, data.operation, company.name, action="reverse")
	note.check_permission("submit")
	note.submit()
	note.reload()
	source.reload()
	_validate_note(note, source, data, selected, total, base_total, projection)
	local_trade._verify_ledger(
		note,
		sale,
		data.control,
		data.party,
		lines,
		total,
		inventory,
		fx,
		expected_outstanding=-credit if data.cash else Decimal(0),
		adjustment=data.adjustment,
	)
	ack = local_sales.finish_posting(key, doctype, note.name, data.operation, company.name, action="reverse")
	if data.cash:
		if source.outstanding_amount:
			local_pos.invalid()
		ack["payment"] = local_pos.settle(note, data.cash, data.operation)
	else:
		_verify_allocation(source, note, data, credit, outstanding - credit)
	return ack
