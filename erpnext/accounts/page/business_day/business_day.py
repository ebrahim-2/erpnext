# License: GNU General Public License v3. See license.txt

import frappe
from frappe.utils import getdate


@frappe.whitelist()
def get_overview(company: str, posting_date: str):
	"""Submitted activity by posting date, restricted to documents the caller can read."""
	frappe.get_doc("Company", company).check_permission("read")
	if not posting_date:
		frappe.throw("اختر تاريخًا لعرض الملخص.")
	filters = {"company": company, "posting_date": getdate(posting_date), "docstatus": 1}
	sections = {}
	for key, doctype in (("sales", "Sales Invoice"), ("purchases", "Purchase Invoice")):
		if frappe.has_permission(doctype, "read"):
			# Returns already carry signed amounts. Never subtract them a second time.
			sections[key] = _section(doctype, filters, "currency", "grand_total", include_net=True)

	if frappe.has_permission("Payment Entry", "read"):
		# On a cross-currency transaction use the side that actually moved cash.
		sections["receipts"] = _section(
			"Payment Entry",
			{**filters, "payment_type": "Receive"},
			"paid_to_account_currency",
			"received_amount",
		)
		sections["payments"] = _section(
			"Payment Entry", {**filters, "payment_type": "Pay"}, "paid_from_account_currency", "paid_amount"
		)
	return sections


def _section(doctype, filters, currency_field, amount_field, include_net=False):
	fields = [
		currency_field,
		{"COUNT": "name", "as": "count"},
		{"SUM": amount_field, "as": "amount"},
	]
	if include_net:
		fields.append({"SUM": "net_total", "as": "net"})
	rows = frappe.get_list(
		doctype,
		filters=filters,
		fields=fields,
		group_by=currency_field,
		order_by=currency_field + " asc",
		limit=0,
	)
	return {"doctype": doctype, "filters": filters, "currency_field": currency_field, "rows": rows}


@frappe.whitelist()
def details(company: str, posting_date: str):
	from erpnext.accounts.page.business_health.business_health import _can_view_profit, _profit

	doc = frappe.get_doc("Company", company)
	doc.check_permission("read")
	day = getdate(posting_date)
	result = {}
	if _can_view_profit():
		result["profit"] = _profit(doc, day, day)
	if frappe.has_permission("Sales Invoice", "read"):
		result["sales"] = frappe.get_list(
			"Sales Invoice",
			filters={"company": company, "posting_date": day, "docstatus": 1, "is_return": 0},
			fields=["currency", {"SUM": "grand_total", "as": "total"}, {"SUM": "paid_amount", "as": "paid"}],
			group_by="currency",
			order_by="currency asc",
			limit=0,
		)
	return result
