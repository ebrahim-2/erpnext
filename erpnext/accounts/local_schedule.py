# License: GNU General Public License v3. See license.txt
"""Collection plans are personal follow-ups, never edits to submitted invoices."""

import re
from datetime import date
from decimal import Decimal

import frappe
from frappe import _
from frappe.query_builder.functions import Cast_, Round, Sum
from frappe.utils import getdate, today

from erpnext.accounts.local_balances import _can_read
from erpnext.accounts.utils import get_currency_precision
from erpnext.selling import local_sales

PREFIX = "قسط تحصيل · "
INVOICE = "Sales Invoice"
PURCHASE = "Purchase Invoice"
SUPPLIER_PREFIX = "قسط سداد · "


def _can_list_plans(invoice_type=INVOICE):
	return _can_read(
		"ToDo", ["reference_type", "reference_name", "description", "date", "allocated_to", "status"]
	) and _can_read(invoice_type, ["outstanding_amount", "company"])


def _plans(company, invoice=None, invoice_type=INVOICE):
	if not _can_list_plans(invoice_type):
		return []
	filters = {
		"reference_type": invoice_type,
		"allocated_to": frappe.session.user,
		"owner": frappe.session.user,
		"status": "Open",
		"description": ["like", (SUPPLIER_PREFIX if invoice_type == PURCHASE else PREFIX) + "%"],
	}
	if invoice:
		filters["reference_name"] = invoice
	tasks = frappe.get_list(
		"ToDo",
		filters=filters,
		fields=["name", "reference_name", "description", "date"],
		order_by="date,name",
		limit=0,
	)
	if not tasks:
		return []
	visible = set(
		frappe.get_list(
			invoice_type,
			filters={
				"company": company,
				"docstatus": 1,
				"name": ["in", [t.reference_name for t in tasks]],
				"outstanding_amount": [">", 0],
			},
			pluck="name",
			limit=0,
		)
	)
	result = []
	for t in tasks:
		if t.reference_name in visible and t.date:
			result.append(
				{
					"name": t.name,
					"invoice": t.reference_name,
					"payable": invoice_type == PURCHASE,
					"date": str(t.date),
					"description": t.description,
				}
			)
	return result


def snapshot(company):
	enabled = (
		_can_list_plans()
		and frappe.has_permission("ToDo", "create")
		and _can_read(INVOICE, ["outstanding_amount", "company", "customer", "party_account_currency"])
	)
	payable = (
		_can_list_plans(PURCHASE)
		and frappe.has_permission("ToDo", "create")
		and _can_read(PURCHASE, ["outstanding_amount", "company", "supplier", "party_account_currency"])
	)
	return {
		"enabled": enabled,
		"payable": payable,
		"items": (_plans(company) if enabled else [])
		+ (_plans(company, invoice_type=PURCHASE) if payable else []),
	}


def _day(value):
	if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
		frappe.throw(_("راجع تاريخ القسط."))
	try:
		return date.fromisoformat(value)
	except ValueError:
		frappe.throw(_("راجع تاريخ القسط."))


def _validate_plan(rows, start, precision):
	if not isinstance(rows, list) or not 1 <= len(rows) <= 60:
		frappe.throw(_("راجع عدد الأقساط."))
	total = Decimal(0)
	previous = None
	for r in rows:
		if (
			not isinstance(r, dict)
			or set(r) != {"amount", "date"}
			or not isinstance(r["amount"], str)
			or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", r["amount"])
		):
			frappe.throw(_("راجع قيمة القسط."))
		amount = Decimal(r["amount"])
		day = _day(r["date"])
		if day < start or (previous and day <= previous) or amount <= 0 or round(amount, precision) != amount:
			frappe.throw(_("راجع مبالغ الأقساط وتواريخها."))
		previous = day
		total += amount
	return total


@frappe.whitelist(methods=["POST"])
def record(payload: dict):
	b = frappe._dict(payload)
	if b.actor != frappe.session.user or b.actor == "Guest":
		raise frappe.PermissionError
	if (
		set(b) - {"payable"}
		!= {"task", "actor", "company", "operation", "date", "currency", "source", "against", "code", "rows"}
		or not isinstance(b.get("payable", False), bool)
		or b.task != "schedule"
		or not all(isinstance(v, str) and len(v) <= 255 for k, v in b.items() if k not in ("rows", "payable"))
		or bool(b.source) == bool(b.against)
	):
		frappe.throw(_("راجع بيانات الفاتورة."))
	company = local_sales._company(b.company)
	key, digest, previous = local_sales._check_receipt(b.actor, b.operation, "ToDo", payload)
	if previous:
		return previous
	invoice_type = PURCHASE if b.payable else INVOICE
	if not _can_list_plans(invoice_type) or not _can_read(
		invoice_type,
		[
			"company",
			"supplier" if b.payable else "customer",
			"posting_date",
			"outstanding_amount",
			"party_account_currency",
		],
	):
		raise frappe.PermissionError
	name = b.against or local_sales.original_posting(b.actor, b.source, invoice_type, b.company)
	doc = frappe.get_doc(invoice_type, name, for_update=True)
	doc.check_permission("read")
	start = _day(b.date)
	total = _validate_plan(b.rows, start, get_currency_precision())
	if (
		b.currency != company.default_currency
		or b.company != doc.company
		or doc.docstatus != 1
		or doc.is_return
		or not getdate(doc.posting_date) <= start <= getdate(today())
		or b.code != (doc.party_account_currency or doc.currency)
		or total != Decimal(str(doc.outstanding_amount))
		or _plans(b.company, name, invoice_type)
	):
		frappe.throw(_("تغيّر الرصيد أو توجد خطة أقساط لهذه الفاتورة. راجع الأقساط."))
	local_sales._reserve(key, digest)
	first = None
	for index, row in enumerate(b.rows, 1):
		description = (
			(SUPPLIER_PREFIX if b.payable else PREFIX)
			+ f"{index}/{len(b.rows)} · {row['amount']} "
			+ {
				"YER": "ريال يمني قديم",
				"YRN": "ريال يمني جديد",
				"SAR": "ريال سعودي",
				"USD": "دولار أمريكي",
			}.get(b.code, b.code)
		)
		task = frappe.get_doc(
			{
				"doctype": "ToDo",
				"date": row["date"],
				"description": description,
				"reference_type": invoice_type,
				"reference_name": name,
				"allocated_to": b.actor,
				"assigned_by": b.actor,
			}
		).insert()
		first = first or task.name
	return local_sales.finish_posting(key, "ToDo", first, b.operation, b.company, action="schedule")


def party_snapshot(company, accounts, precision, day):
	"""Balances per visible party and currency, plus base-currency exposure for credit checks."""
	if not accounts or not _can_read("GL Entry", ["debit", "credit"]):
		return []
	gl = frappe.qb.DocType("GL Entry")
	by_name = {a.name: a for a in accounts}
	rows = (
		frappe.get_query(gl, fields=[gl.party_type, gl.party, gl.account], ignore_permissions=False)
		.where(gl.company == company.name)
		.where(gl.account.isin(list(by_name)))
		.where(gl.is_cancelled == 0)
		.where(gl.posting_date <= day)
		.where(gl.party_type.isin(["Customer", "Supplier"]))
		.where(gl.finance_book.isnull() | gl.finance_book.isin(["", company.default_finance_book or ""]))
		.select(
			Cast_(
				Sum(Round(gl.debit_in_account_currency, precision))
				- Sum(Round(gl.credit_in_account_currency, precision)),
				"varchar",
			).as_("balance"),
			Cast_(Sum(gl.debit) - Sum(gl.credit), "varchar").as_("base"),
		)
		.groupby(gl.party_type, gl.party, gl.account)
		.orderby(gl.party_type, gl.party, gl.account)
		.run(as_dict=True)
	)
	for r in rows:
		r.currency = by_name[r.account].account_currency or company.default_currency
		r.base = format(Decimal(r.base), f".{precision}f")
		r.balance = format(Decimal(r.balance), f".{precision}f")
	return rows


def credit_limits(company):
	meta = frappe.get_meta("Customer")
	if (
		not _can_read("Customer", ["customer_group"])
		or meta.get_field("credit_limits").permlevel not in meta.get_permlevel_access("read")
		or "credit_limit"
		not in frappe.get_meta("Customer Credit Limit").get_permitted_fieldnames(parenttype="Customer")
	):
		return {}
	customers = frappe.get_list(
		"Customer",
		fields=["name", "customer_group"],
		filters={"disabled": 0},
		order_by="modified desc, name",
		limit=5000,
	)
	if not customers:
		return {}

	def lookup(parent, names):
		if not names:
			return {}
		return {
			r.parent: r.credit_limit
			for r in frappe.get_all(
				"Customer Credit Limit",
				filters={"company": company.name, "parenttype": parent, "parent": ["in", names]},
				fields=["parent", "credit_limit"],
				limit=0,
			)
		}

	direct = lookup("Customer", [c.name for c in customers])
	groups = {}
	if frappe.has_permission("Customer Group", "read") and frappe.get_meta("Customer Group").get_field(
		"credit_limits"
	).permlevel in frappe.get_meta("Customer Group").get_permlevel_access("read"):
		groups = lookup("Customer Group", frappe.get_list("Customer Group", pluck="name", limit=0))
	default = company.credit_limit if _can_read("Company", ["credit_limit"]) else 0
	return {
		c.name: format(Decimal(str(limit)), "f")
		for c in customers
		if (limit := direct.get(c.name) or groups.get(c.customer_group) or default) and limit > 0
	}
