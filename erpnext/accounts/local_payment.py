# License: GNU General Public License v3. See license.txt
"""Reconcile a supplier cash payment against exactly one purchase invoice."""

import re
from collections import defaultdict
from datetime import date as Date
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import getdate

from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.local_balances import _can_read
from erpnext.accounts.services.gl_validator import validate_accounting_period
from erpnext.accounts.utils import is_immutable_ledger_enabled
from erpnext.selling import local_sales

INVOICE = "Purchase Invoice"
PAYMENT = "Payment Entry"
FIELDS = [
	"name",
	"supplier",
	"supplier_name",
	"credit_to",
	"outstanding_amount",
	"currency",
	"posting_date",
	"due_date",
]


def _can_read_payment():
	return (
		frappe.has_permission(PAYMENT)
		and frappe.has_permission("Supplier")
		and frappe.has_permission("Account")
		and _can_read("GL Entry", ["account", "debit", "credit", "party", "party_type"])
		and _can_read(INVOICE, FIELDS)
	)


def snapshot(company):
	"""Cache only eligible open invoices, visible suppliers and accessible payable accounts."""
	if (
		not _can_read_payment()
		or not frappe.has_permission(PAYMENT, "create")
		or not (get_workflow_name(PAYMENT) or frappe.has_permission(PAYMENT, "submit"))
	):
		return []
	org = local_sales._company(company)
	if org.is_group:
		return []
	currency = org.default_currency
	rows = frappe.get_list(
		INVOICE,
		fields=FIELDS,
		filters={
			"company": company,
			"currency": currency,
			"party_account_currency": currency,
			"docstatus": 1,
			"is_return": 0,
			"posting_date": ["<=", getdate()],
			"outstanding_amount": [">", 0],
		},
		or_filters={"on_hold": 0, "release_date": ["<=", getdate()]},
		order_by="due_date asc, name asc",
		limit=500,
	)
	if not rows:
		return []
	suppliers = set(
		frappe.get_list(
			"Supplier",
			filters={"name": ["in", list({r.supplier for r in rows})], "disabled": 0},
			pluck="name",
			limit=500,
		)
	)
	accounts = set(
		frappe.get_list(
			"Account",
			filters={
				"name": ["in", list({r.credit_to for r in rows})],
				"company": company,
				"disabled": 0,
				"is_group": 0,
				"account_type": "Payable",
				"account_currency": currency,
			},
			pluck="name",
			limit=500,
		)
	)
	return [row for row in rows if row.supplier in suppliers and row.credit_to in accounts]


def _authorize(actor, company, actions):
	if actor != frappe.session.user or actor == "Guest" or not _can_read_payment():
		raise frappe.PermissionError
	for action in actions:
		frappe.has_permission(PAYMENT, action, throw=True)
	return local_sales._company(company)


def _day(date):
	try:
		day = Date.fromisoformat(date)
	except ValueError:
		frappe.throw(_("تحقّق من تاريخ سند الدفع."))
	if day.isoformat() != date or day > getdate():
		frappe.throw(_("تحقّق من تاريخ سند الدفع."))
	return day


def _amount(amount):
	if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", amount) or Decimal(amount) <= 0:
		frappe.throw(_("Invalid amount"))
	return Decimal(amount)


def _linked_accounts(company, supplier, control, account, currency):
	party = frappe.get_doc("Supplier", supplier)
	party.check_permission("read")
	if party.disabled or party.default_currency not in (None, "", currency):
		frappe.throw(_("راجع المورّد وعملته قبل الدفع."))
	for name, kind in ((control, "Payable"), (account, "Cash")):
		doc = frappe.get_doc("Account", name)
		doc.check_permission("read")
		if (
			doc.disabled
			or doc.is_group
			or doc.account_type != kind
			or doc.company != company
			or doc.account_currency != currency
		):
			frappe.throw(_("راجع حساب المورّد والصندوق."))


def _check_payment(pe, invoice, account, value, day):
	if (
		pe.company != invoice.company
		or pe.payment_type != "Pay"
		or pe.party_type != "Supplier"
		or pe.party != invoice.supplier
		or pe.paid_from != account
		or pe.paid_to != invoice.credit_to
		or not pe.paid_from_account_currency == pe.paid_to_account_currency == invoice.currency
		or getdate(pe.posting_date) != day
		or pe.deductions
		or pe.taxes
		or pe.unallocated_amount
		or pe.difference_amount
		or len(pe.references) != 1
		or pe.references[0].reference_doctype != INVOICE
		or pe.references[0].reference_name != invoice.name
		or Decimal(str(pe.references[0].allocated_amount)) != value
		or Decimal(str(pe.paid_amount)) != value
		or Decimal(str(pe.received_amount)) != value
	):
		frappe.throw(_("Review the payment terms in ERPNext"))


def _check_effect(pe, invoice, balance, value):
	# Scope the full ledger check to this authorized payment, including any extra rows added by hooks.
	rows = frappe.get_all(
		"GL Entry",
		filters={"voucher_type": PAYMENT, "voucher_no": pe.name, "is_cancelled": 0},
		fields=["company", "account", "debit", "credit", "party_type", "party", "account_currency"],
	)
	expected = {}
	if value:
		expected = {(pe.paid_from, "", ""): -value, (invoice.credit_to, "Supplier", invoice.supplier): value}
	net = defaultdict(Decimal)
	for row in rows:
		if row.company != invoice.company or row.account_currency != invoice.currency:
			frappe.throw(_("راجع الشركة وعملة سند الدفع."))
		net[(row.account, row.party_type or "", row.party or "")] += Decimal(str(row.debit)) - Decimal(
			str(row.credit)
		)
	invoice.reload()
	if (
		(value and len(rows) != 2)
		or {k: v for k, v in net.items() if v} != expected
		or Decimal(str(invoice.outstanding_amount)) != balance
	):
		frappe.throw(_("راجع رصيد فاتورة الشراء وقيود سند الدفع."))


@frappe.whitelist(methods=["POST"])
def post(
	actor: str,
	operation: str,
	company: str,
	date: str,
	currency: str,
	supplier: str,
	against: str,
	source: str,
	control: str,
	account: str,
	amount: str,
	outstanding: str,
):
	org = _authorize(actor, company, ("create",))
	payload = [
		"supplier.post",
		company,
		date,
		currency,
		supplier,
		against,
		source,
		control,
		account,
		amount,
		outstanding,
	]
	key, digest, previous = local_sales._check_receipt(actor, operation, PAYMENT, payload, company=company)
	if previous:
		return previous
	day = _day(date)
	value = _amount(amount)
	balance = _amount(outstanding)
	if org.is_group or org.default_currency != currency or bool(source) == bool(against):
		frappe.throw(_("راجع الشركة وعملة الفاتورة ومرجعها."))
	if source:
		against = local_sales.original_posting(actor, source, INVOICE, company)
	invoice = frappe.get_doc(INVOICE, against, for_update=True)
	invoice.check_permission("read")
	if (
		invoice.company != company
		or invoice.docstatus != 1
		or invoice.is_return
		or invoice.supplier != supplier
		or invoice.credit_to != control
		or not invoice.currency == invoice.party_account_currency == currency
		or day < getdate(invoice.posting_date)
		or invoice.invoice_is_blocked()
		or (invoice.on_hold and day < getdate(invoice.release_date))
		or not Decimal(str(invoice.outstanding_amount)) == balance >= value
	):
		frappe.throw(_("Review the invoice balance, date and cash account"))
	_linked_accounts(company, supplier, control, account, currency)
	local_sales._reserve(key, digest)
	pe = get_payment_entry(
		INVOICE, against, bank_account=account, party_amount=float(value), reference_date=day
	)
	pe.posting_date = day
	pe.bank_account = None
	pe.party_bank_account = None
	pe.mode_of_payment = None
	pe.insert()
	pe.check_permission("read")
	_check_payment(pe, invoice, account, value, day)
	if get_workflow_name(PAYMENT, pe):
		from erpnext.accounts.local_approval import hold

		return hold(pe, key, operation, company)
	pe.check_permission("submit")
	pe.submit()
	pe.reload()
	_check_payment(pe, invoice, account, value, day)
	_check_effect(pe, invoice, balance - value, value)
	return local_sales.finish_posting(key, PAYMENT, pe.name, operation, company)


@frappe.whitelist(methods=["POST"])
def reverse(actor: str, operation: str, company: str, date: str, original: str):
	org = _authorize(actor, company, ("cancel",))
	key, digest, previous = local_sales._check_receipt(
		actor, operation, PAYMENT, ["supplier.reverse", company, date, original], company=company
	)
	if previous:
		return previous
	day = _day(date)
	name = local_sales.original_posting(actor, original, PAYMENT, company)
	pe = frappe.get_doc(PAYMENT, name, for_update=True)
	pe.check_permission("read")
	pe.check_permission("cancel")
	if (
		pe.owner != actor
		or pe.company != company
		or pe.docstatus != 1
		or pe.payment_type != "Pay"
		or pe.party_type != "Supplier"
		or get_workflow_name(PAYMENT, pe)
		or getdate(pe.posting_date) > day
		or len(pe.references) != 1
		or pe.references[0].reference_doctype != INVOICE
	):
		frappe.throw(_("راجع سند الدفع في النظام قبل إلغائه."))
	invoice = frappe.get_doc(INVOICE, pe.references[0].reference_name, for_update=True)
	invoice.check_permission("read")
	if invoice.docstatus != 1 or invoice.currency != org.default_currency:
		frappe.throw(_("راجع فاتورة الشراء قبل إلغاء سند الدفع."))
	_linked_accounts(company, pe.party, pe.paid_to, pe.paid_from, org.default_currency)
	value = Decimal(str(pe.paid_amount))
	_check_payment(pe, invoice, pe.paid_from, value, getdate(pe.posting_date))
	balance = Decimal(str(invoice.outstanding_amount))
	if is_immutable_ledger_enabled():
		validate_accounting_period(
			[frappe._dict(company=company, voucher_type=PAYMENT, posting_date=getdate())]
		)
	local_sales._reserve(key, digest)
	pe.cancel()
	_check_effect(pe, invoice, balance + value, Decimal(0))
	return local_sales.finish_posting(key, PAYMENT, name, operation, company, action="reverse")
