# License: GNU General Public License v3. See license.txt
"""Full credit and debit notes for unpaid local credit invoices."""

from collections import defaultdict
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import getdate, nowtime

from erpnext.accounts import local_trade
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
from erpnext.controllers.sales_and_purchase_return import get_return_against_item_fields, make_return_doc
from erpnext.selling import local_sales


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
		or doc.update_stock
		or doc.get("is_pos")
		or doc.get("is_paid")
		or doc.get("paid_amount")
		or company.is_group
		or company.default_currency != data.currency
		or getdate(doc.posting_date) > getdate(data.date)
		or Decimal(str(doc.outstanding_amount)) != total
		or get_workflow_name(doctype, doc)
		or frappe.db.exists(doctype, {"return_against": doc.name, "is_return": 1, "docstatus": 1})
	):
		frappe.throw(_("راجع الفاتورة. يلزم أن تكون معتمدة وغير مسددة ودون مرتجعات سابقة."))
	frappe.get_doc("Customer" if sale else "Supplier", data.party).check_permission("read")
	frappe.get_doc("Account", data.control).check_permission("read")
	local_trade._validate_lines(data.lines, company, sale, total)
	local_trade._validate_invoice(
		doc, company.name, sale, data.party, data.control, data.lines, total, data.currency, doc.posting_date
	)
	local_trade._verify_ledger(doc, sale, data.control, data.party, data.lines, total)
	return doc


def _validate_note(note, source, data):
	sale = data.trade == "sale"
	if (
		not note.is_return
		or note.return_against != source.name
		or note.update_outstanding_for_self
		or note.update_stock
		or note.company != source.company
		or note.get("customer" if sale else "supplier") != data.party
		or note.get("debit_to" if sale else "credit_to") != data.control
		or note.currency != source.currency
		or note.party_account_currency != source.currency
		or note.conversion_rate != 1
		or getdate(note.posting_date) != getdate(data.date)
		or note.taxes
		or note.rounding_adjustment
		or note.discount_amount
		or note.grand_total != -source.grand_total
		or note.base_grand_total != -source.base_grand_total
		or len(note.items) != len(source.items)
	):
		frappe.throw(_("لا يطابق المرتجع كامل الفاتورة الأصلية."))
	reference = get_return_against_item_fields(source.doctype)
	for row, item in zip(note.items, source.items, strict=True):
		if (
			row.get(reference) != item.name
			or row.item_code != item.item_code
			or row.uom != item.uom
			or row.conversion_factor != 1
			or row.qty != -item.qty
			or row.rate != item.rate
			or row.net_amount != -item.net_amount
		):
			frappe.throw(_("راجع كميات المرتجع وأسعاره ووحداته."))


def _verify_reversal(source, note):
	# Read all entries of these two authorized documents, including rows hidden by report filters.
	dimensions = [
		"account",
		"party_type",
		"party",
		"cost_center",
		"project",
		"finance_book",
		*get_accounting_dimensions(),
	]
	entries = frappe.get_all(
		"GL Entry",
		filters={
			"voucher_type": source.doctype,
			"voucher_no": ["in", [source.name, note.name]],
			"is_cancelled": 0,
		},
		fields=[
			*dimensions,
			"voucher_no",
			"company",
			"posting_date",
			"account_currency",
			"debit",
			"credit",
			"debit_in_account_currency",
			"credit_in_account_currency",
		],
	)
	net = defaultdict(Decimal)
	for row in entries:
		doc = note if row.voucher_no == note.name else source
		if (
			row.company != doc.company
			or row.account_currency != doc.currency
			or getdate(row.posting_date) != getdate(doc.posting_date)
			or row.debit != row.debit_in_account_currency
			or row.credit != row.credit_in_account_currency
			or bool(row.debit) == bool(row.credit)
			or row.debit < 0
			or row.credit < 0
		):
			frappe.throw(_("راجع مبالغ المرتجع وتاريخ الترحيل والعملة."))
		key = tuple(row.get(field) or "" for field in dimensions)
		# Match debits to credits separately so additional, offsetting postings cannot slip through.
		net[(key, bool(row.debit) == (doc is source))] += Decimal(str(row.debit)) - Decimal(str(row.credit))
	if (
		note.docstatus != 1
		or note.outstanding_amount
		or source.outstanding_amount
		or not net
		or any(net.values())
		or not frappe.db.exists(
			"Payment Ledger Entry",
			{
				"voucher_type": note.doctype,
				"voucher_no": note.name,
				"against_voucher_type": source.doctype,
				"against_voucher_no": source.name,
				"delinked": 0,
			},
		)
	):
		frappe.throw(_("لم تُسوَّ الفاتورة الأصلية بالكامل. راجع قيود المرتجع."))


@frappe.whitelist(methods=["POST"])
def record(payload: dict):
	"""Use a new linked voucher, preserving the submitted original and the actor's replay key."""
	data = frappe._dict(payload)
	if data.task != "return" or not all(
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
	):
		frappe.throw(_("راجع بيانات المرتجع."))
	company = local_trade._authorize(data.actor, data.company, data.trade, data.date)
	doctype = local_trade.INVOICES[data.trade]
	key, digest, previous = local_sales._check_receipt(data.actor, data.operation, doctype, payload)
	if previous:
		return previous
	for permission in ("create", "submit"):
		frappe.has_permission(doctype, permission, throw=True)
	source = _original(data, company, doctype)
	local_sales._reserve(key, digest)
	note = make_return_doc(doctype, source.name)
	note.update(
		{
			"posting_date": data.date,
			"posting_time": nowtime(),
			"set_posting_time": 1,
			"update_stock": 0,
			"update_outstanding_for_self": 0,
		}
	)
	note.insert()
	note.check_permission("read")
	note.check_permission("submit")
	if get_workflow_name(doctype, note):
		frappe.throw(_("يحتاج هذا المرتجع إلى موافقة داخل النظام."))
	_validate_note(note, source, data)
	note.submit()
	note.reload()
	source.reload()
	_validate_note(note, source, data)
	_verify_reversal(source, note)
	return local_sales.finish_posting(key, doctype, note.name, data.operation, company.name, action="reverse")
