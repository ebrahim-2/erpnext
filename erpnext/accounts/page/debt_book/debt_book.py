# License: GNU General Public License v3. See license.txt

import frappe
from frappe.model import get_permitted_fields
from frappe.utils import add_days, date_diff, getdate, today

INVOICES = {"Customer": "Sales Invoice", "Supplier": "Purchase Invoice"}
PAGE_SIZE = 25
PROMISE = "وعد بالسداد"


def _invoice_type(party_type):
	if party_type not in INVOICES:
		frappe.throw("اختر عميلًا أو مورّدًا.")
	return INVOICES[party_type]


def _totals(doctype, filters):
	return frappe.get_list(
		doctype,
		filters=filters,
		fields=[
			"party_account_currency",
			{"SUM": "outstanding_amount", "as": "amount"},
			{"COUNT": "name", "as": "count"},
		],
		group_by="party_account_currency",
		order_by="party_account_currency asc",
		limit_page_length=0,
	)


def _promises(doctype, names):
	if not names or not frappe.has_permission("ToDo", "read"):
		return {}
	tasks = frappe.get_list(
		"ToDo",
		filters={
			"allocated_to": frappe.session.user,
			"reference_type": doctype,
			"reference_name": ["in", names],
			"status": "Open",
			"description": PROMISE,
		},
		fields=["reference_name", "name", "date"],
		order_by="creation asc",
		limit_page_length=0,
	)
	return {task.reference_name: task for task in tasks}


def _views(base, day):
	positive = {**base, "outstanding_amount": [">", 0]}
	result = {
		"open": positive,
		"overdue": {**positive, "due_date": ["<", day]},
		"credit": {**base, "outstanding_amount": ["<", 0]},
		"upcoming": {**positive, "due_date": [">", day]},
		"today": {**positive, "due_date": day},
		"unknown": {**positive, "due_date": ["is", "not set"]},
		"over90": {**positive, "due_date": ["<", add_days(day, -90)]},
	}
	for last in (30, 60, 90):
		result[f"to{last}"] = {
			**positive,
			"due_date": ["between", [add_days(day, -last), add_days(day, 29 - last)]],
		}
	return result


def _advances(company, party_type, party):
	"""Keep unallocated receipts and payments distinct from invoice credits."""
	customer = party_type == "Customer"
	currency = "paid_from_account_currency" if customer else "paid_to_account_currency"
	if not frappe.has_permission("Payment Entry", "read") or not {currency, "unallocated_amount"}.issubset(
		get_permitted_fields("Payment Entry")
	):
		return None
	rows = frappe.get_list(
		"Payment Entry",
		filters={
			"company": company,
			"docstatus": 1,
			"party_type": party_type,
			"party": party,
			"payment_type": "Receive" if customer else "Pay",
			"unallocated_amount": [">", 0],
		},
		fields=[currency, {"SUM": "unallocated_amount", "as": "amount"}],
		group_by=currency,
		order_by=currency,
		limit_page_length=0,
	)
	return [{"currency": r[currency], "amount": r["amount"]} for r in rows]


def _profile(company, party_type, party):
	if not party:
		return None
	doc = frappe.get_doc(party_type, party)
	doc.check_permission("read")
	doc.apply_fieldlevel_read_permissions()
	fields = get_permitted_fields(party_type, permission_type="read")
	profile = {"advances": _advances(company.name, party_type, party)}
	if "mobile_no" in fields:
		profile["mobile"] = getattr(doc, "mobile_no", None)
	# Only show the explicit limit set on this customer for this company. Group
	# limits, unbilled orders and delivery notes are evaluated by ERPNext at posting.
	if (
		party_type == "Customer"
		and "credit_limits" in fields
		and "credit_limit"
		in get_permitted_fields("Customer Credit Limit", parenttype="Customer", permission_type="read")
	):
		for item in getattr(doc, "credit_limits", None) or []:
			if (
				item.get("company") == company.name
				and item.get("credit_limit")
				and not isinstance(item.credit_limit, str)
			):
				profile["limit"] = {"amount": item.credit_limit, "currency": company.default_currency}
				break
	return profile


@frappe.whitelist()
def overview(
	company: str,
	customer: str = "",
	view: str = "open",
	start: int = 0,
	party_type: str = "Customer",
	supplier: str = "",
):
	"""Invoice exposure by party account currency. Unallocated payments are shown separately."""
	doctype = _invoice_type(party_type)
	frappe.has_permission(doctype, "read", throw=True)
	org = frappe.get_doc("Company", company)
	org.check_permission("read")
	party = customer if party_type == "Customer" else supplier
	if (party_type == "Customer" and supplier) or (party_type == "Supplier" and customer):
		frappe.throw("تحقّق من نوع الطرف.")
	profile = _profile(org, party_type, party)
	field = party_type.lower()
	base = {"company": company, "docstatus": 1}
	if party:
		base[field] = party
	as_of = today()
	filters = _views(base, as_of)
	if view not in filters or start < 0:
		frappe.throw("تحقّق من خيارات العرض.")
	rows = frappe.get_list(
		doctype,
		filters=filters[view],
		fields=[
			"name",
			field,
			field + "_name",
			"due_date",
			"posting_date",
			"outstanding_amount",
			"party_account_currency",
			"is_return",
		],
		order_by="due_date asc, name asc",
		limit_start=start,
		limit_page_length=PAGE_SIZE + 1,
	)
	promises = _promises(doctype, [row.name for row in rows])
	for row in rows:
		row.promise = promises.get(row.name)
		row.days_late = (
			max(0, date_diff(as_of, row.due_date)) if row.due_date and row.outstanding_amount > 0 else 0
		)
		row.overdue = bool(row.days_late)
		row.promise_late = bool(
			row.promise and row.promise.date and getdate(row.promise.date) < getdate(as_of)
		)
	summary = {key: _totals(doctype, filters[key]) for key in ("open", "overdue", "credit")}
	return {
		"totals": summary,
		"period_totals": None if view in summary else _totals(doctype, filters[view]),
		"profile": profile,
		"rows": rows[:PAGE_SIZE],
		"more": len(rows) > PAGE_SIZE,
		"page_size": PAGE_SIZE,
	}


@frappe.whitelist(methods=["POST"])
def record_promise(invoice: str, date: str, party_type: str = "Customer"):
	"""An individual reminder linked to the invoice, independent of its contractual due date."""
	doctype = _invoice_type(party_type)
	doc = frappe.get_doc(doctype, invoice, for_update=True)
	doc.check_permission("read")
	frappe.has_permission("ToDo", "create", throw=True)
	frappe.has_permission("ToDo", "read", throw=True)
	if not date or getdate(date) < getdate(today()):
		frappe.throw("اختر تاريخ اليوم أو تاريخًا لاحقًا.")
	if doc.docstatus != 1 or doc.outstanding_amount <= 0:
		frappe.throw("لا يوجد مبلغ مستحق على هذه الفاتورة.")
	if invoice in _promises(doctype, [invoice]):
		frappe.throw("لديك وعد مفتوح لهذه الفاتورة. افتحه لتعديل الموعد.")
	task = frappe.new_doc("ToDo")
	task.update(
		{
			"allocated_to": frappe.session.user,
			"assigned_by": frappe.session.user,
			"reference_type": doctype,
			"reference_name": invoice,
			"description": PROMISE,
			"date": getdate(date),
		}
	)
	task.insert()
	return task.name
