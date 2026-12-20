# License: GNU General Public License v3. See license.txt
"""Cash checkout and refunds use a Sales Invoice and Payment Entry in one transaction."""

import re
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import getdate

from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.utils import get_currency_precision
from erpnext.selling import local_sales


def snapshot(company):
	return bool(
		frappe.has_permission("GL Entry")
		and all(
			not get_workflow_name(dt)
			and all(frappe.has_permission(dt, p) for p in ("read", "create", "submit"))
			for dt in ("Payment Entry", "Sales Invoice")
		)
	)


def invalid():
	frappe.throw(_("راجع صندوق البيع والوردية والمبلغ النقدي وحالة الفاتورة."))


def validate(cash, company, currency, day, total, *, refund=False):
	if not snapshot(company.name):
		raise frappe.PermissionError
	fields = {"account", "shift", "payment"}
	if not refund:
		fields.add("tendered")
	if (
		not isinstance(cash, dict)
		or set(cash) != fields
		or not all(
			isinstance(v, str)
			and v
			and len(v) <= 140
			and v == v.strip()
			and not re.search(r"[<>\x00-\x1f]", v)
			for v in cash.values()
		)
	):
		invalid()
	local_sales._operation_key(frappe.session.user, cash["payment"])
	if not refund:
		if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", cash["tendered"]):
			invalid()
		tendered = Decimal(cash["tendered"])
		if tendered < total or round(tendered, get_currency_precision()) != tendered:
			invalid()
	account = frappe.get_doc("Account", cash["account"], for_update=True)
	account.check_permission("read")
	if (
		account.account_type != "Cash"
		or account.company != company.name
		or account.disabled
		or account.is_group
		or account.freeze_account == "Yes"
		or not account.account_currency == currency == company.default_currency
		or cash["shift"] != " ".join(cash["shift"].split())
	):
		invalid()
	# A count in review reserves the same shift just like a submitted close.
	names = frappe.db.get_values(
		"Cashbox Close",
		{"company": company.name, "account": account.name, "posting_date": day, "docstatus": ["<", 2]},
		"shift_name",
		pluck=True,
	)
	if any(s.casefold() == cash["shift"].casefold() for s in names):
		frappe.throw(_("أُغلقت الوردية أو أُرسلت للمراجعة. راجع الجرد قبل الترحيل."))


def verify_paid(source, day):
	"""Credits and write-offs also zero a balance but are not proof of payment."""
	refs = frappe.get_all(
		"Payment Entry Reference",
		filters={
			"parenttype": "Payment Entry",
			"reference_doctype": source.doctype,
			"reference_name": source.name,
			"docstatus": 1,
		},
		fields=["parent", "allocated_amount"],
	)
	if not refs:
		invalid()
	paid = set(
		frappe.get_list(
			"Payment Entry",
			filters={
				"name": ["in", [r.parent for r in refs]],
				"company": source.company,
				"party_type": "Customer",
				"party": source.customer,
				"payment_type": "Receive",
				"docstatus": 1,
				"posting_date": ["<=", day],
			},
			pluck="name",
			limit=0,
		)
	)
	if sum(Decimal(str(r.allocated_amount)) for r in refs if r.parent in paid) != Decimal(
		str(source.grand_total)
	):
		invalid()


def _receipt(cash, invoice, operation, company):
	return local_sales._check_receipt(
		frappe.session.user,
		cash["payment"],
		"Payment Entry",
		["cash", operation, invoice, cash],
		company=company,
	)


def replay(ack, cash, company):
	if cash is not None:
		_, _, previous = _receipt(cash, ack["name"], ack["operation"], company)
		if not previous:
			invalid()
		ack["payment"] = previous["name"]
	return ack


def settle(invoice, cash, operation):
	"""A failed comparison raises before either voucher or receipt can be committed."""
	key, digest, previous = _receipt(cash, invoice.name, operation, invoice.company)
	if previous:
		invalid()
	local_sales._reserve(key, digest)
	value = Decimal(str(invoice.grand_total))
	refund = bool(invoice.is_return)
	if not value or (value < 0) != refund or Decimal(str(invoice.outstanding_amount)) != value:
		invalid()
	pe = get_payment_entry(
		"Sales Invoice", invoice.name, bank_account=cash["account"], reference_date=invoice.posting_date
	)
	pe.posting_date = invoice.posting_date
	pe.mode_of_payment = None
	pe.bank_account = None
	pe.custom_remarks = 1
	pe.remarks = _("وردية") + " " + cash["shift"] + " · " + invoice.name
	pe.insert()
	pe.check_permission("read")
	pe.check_permission("submit")
	pe.submit()
	pe.reload()
	invoice.reload()
	expected = (cash["account"], invoice.debit_to) if refund else (invoice.debit_to, cash["account"])
	if (
		pe.docstatus != 1
		or pe.payment_type != ("Pay" if refund else "Receive")
		or (pe.paid_from, pe.paid_to) != expected
		or pe.party != invoice.customer
		or pe.company != invoice.company
		or getdate(pe.posting_date) != getdate(invoice.posting_date)
		or len(pe.references) != 1
		or pe.references[0].reference_name != invoice.name
		or pe.references[0].reference_doctype != invoice.doctype
		or pe.unallocated_amount
		or pe.difference_amount
		or pe.deductions
		or Decimal(str(pe.references[0].allocated_amount)) != value
		or Decimal(str(pe.paid_amount)) != abs(value)
		or pe.received_amount != pe.paid_amount
		or invoice.outstanding_amount
	):
		invalid()
	# Compare every GL row for this authorized voucher, including hidden account rows.
	rows = frappe.get_all(
		"GL Entry",
		filters={"voucher_type": "Payment Entry", "voucher_no": pe.name, "is_cancelled": 0},
		fields=["account", "debit", "credit", "company", "account_currency", "party_type", "party"],
	)
	if (
		len(rows) != 2
		or any(r.company != invoice.company or r.account_currency != invoice.currency for r in rows)
		or {
			(r.account, r.party_type or "", r.party or ""): Decimal(str(r.debit)) - Decimal(str(r.credit))
			for r in rows
		}
		!= {(cash["account"], "", ""): value, (invoice.debit_to, "Customer", invoice.customer): -value}
	):
		invalid()
	local_sales.finish_posting(key, pe.doctype, pe.name, cash["payment"], invoice.company, action="cash")
	return pe.name
