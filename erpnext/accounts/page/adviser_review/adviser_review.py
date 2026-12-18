# License: GNU General Public License v3. See license.txt

import frappe
from frappe.utils import today

from erpnext.accounts.utils import get_fiscal_year

ACCOUNT_DEFAULTS = {
	"default_receivable_account": ("account_type", "Receivable"),
	"default_payable_account": ("account_type", "Payable"),
	"default_cash_account": ("account_type", "Cash"),
	"default_income_account": ("root_type", "Income"),
	"default_expense_account": ("root_type", "Expense"),
}


def _linked(doctype, name, **filters):
	if not name:
		return "missing"
	if not frappe.has_permission(doctype, "read"):
		return "restricted"
	# A filtered-out record may be disabled, restricted or belong to a different company.
	rows = frappe.get_list(doctype, filters={"name": name, **filters}, limit_page_length=1)
	return "ready" if rows else "review"


def _year(company):
	if not frappe.has_permission("Fiscal Year", "read"):
		return "restricted"
	year = get_fiscal_year(today(), company=company, raise_on_missing=False)
	return _linked("Fiscal Year", year[0] if year else None)


@frappe.whitelist()
def review(company: str):
	"""Read-only defaults for an operating company. Never infer that opening balances are correct."""
	frappe.only_for(("Accounts Manager", "System Manager"))
	doc = frappe.get_doc("Company", company)
	doc.check_permission("read")
	if doc.is_group:
		frappe.throw("اختر شركة تابعة بدلًا من مجموعة شركات.")

	leaf = {"company": company, "is_group": 0, "disabled": 0}
	checks = {
		"default_currency": _linked("Currency", doc.default_currency, enabled=1),
		"fiscal_year": _year(company),
		"cost_center": _linked("Cost Center", doc.cost_center, **leaf),
		"default_warehouse": _linked("Warehouse", doc.default_warehouse, **leaf),
	}
	for field, (key, value) in ACCOUNT_DEFAULTS.items():
		checks[field] = _linked("Account", doc.get(field), **leaf, **{key: value})

	return {"checks": checks, "currency": doc.default_currency}
