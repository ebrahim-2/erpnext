# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.query_builder.functions import Count, Round, Sum
from frappe.utils import getdate

from erpnext.accounts.utils import get_currency_precision


@frappe.whitelist()
def get_overview(company: str, as_of: str | None = None):
	"""Show posted cash and bank balances in each account's own currency."""
	company_doc = frappe.get_doc("Company", company)
	company_doc.check_permission("read")
	frappe.has_permission("Account", throw=True)
	frappe.has_permission("GL Entry", throw=True)
	date = getdate(as_of)
	accounts = frappe.get_list(
		"Account",
		filters={"company": company, "is_group": 0, "account_type": ["in", ["Cash", "Bank"]]},
		fields=["name", "account_type", "account_currency", "disabled"],
		order_by="account_type desc, name asc",
		limit_page_length=0,
	)
	if accounts:
		balances = _balances(company_doc, date, [account.name for account in accounts])
		wallets = _wallets(company, [a.name for a in accounts])
		closures = {}
		if frappe.has_permission("Cashbox Close"):
			for close in frappe.get_list(
				"Cashbox Close",
				filters={
					"company": company,
					"posting_date": date,
					"docstatus": ["<", 2],
					"account": ["in", [a.name for a in accounts]],
				},
				fields=[
					"name",
					"account",
					"shift_name",
					"docstatus",
					"currency",
					"difference",
					"expected_amount",
				],
				order_by="modified desc",
				limit_page_length=0,
			):
				closures.setdefault(close.account, []).append(close)
		for account in accounts:
			account.wallets = wallets.get(account.name, [])
			account.closures = closures.get(account.name, [])
			account.balance = balances.get(account.name, 0)
			account.account_currency = account.account_currency or company_doc.default_currency

	remittances = []
	if frappe.has_permission("Remittance Record"):
		remittances = frappe.get_list(
			"Remittance Record",
			filters={"company": company, "posting_date": ["<=", date]},
			fields=[
				"name",
				"network",
				"reference_no",
				"direction",
				"status",
				"sent_amount",
				"sent_currency",
				"received_amount",
				"received_currency",
			],
			order_by="posting_date desc, modified desc",
			limit_page_length=10,
		)
	return {"accounts": accounts, "remittances": remittances}


def _wallets(company, names):
	"""Display enabled Phone payment methods beside their company ledger, once per account."""
	if not frappe.has_permission("Mode of Payment"):
		return {}
	mode = frappe.qb.DocType("Mode of Payment")
	link = frappe.qb.DocType("Mode of Payment Account")
	records = (
		frappe.get_query(mode, fields=[mode.name], ignore_permissions=False)
		.inner_join(link)
		.on((link.parent == mode.name) & (link.parenttype == "Mode of Payment"))
		.select(link.default_account)
		.where(mode.enabled == 1)
		.where(mode.type == "Phone")
		.where(link.company == company)
		.where(link.default_account.isin(names))
		.orderby(mode.name)
	).run()
	wallets = {}
	for name, account in records:
		wallets.setdefault(account, []).append(name)
	return wallets


def _balances(company, date, names, *, require_complete=False):
	# Match the chart of accounts' rounding, including unassigned and default-book entries.
	gle = frappe.qb.DocType("GL Entry")
	precision = get_currency_precision()
	amount = Sum(Round(gle.debit_in_account_currency, precision)) - Sum(
		Round(gle.credit_in_account_currency, precision)
	)
	books = ["", company.default_finance_book or ""]
	scope = (
		(gle.company == company.name)
		& gle.account.isin(names)
		& (gle.posting_date <= date)
		& (gle.is_cancelled == 0)
		& (gle.finance_book.isnull() | gle.finance_book.isin(books))
	)
	rows = (
		frappe.get_query(gle, fields=[gle.account], ignore_permissions=False)
		.select(amount.as_("balance"), Count(gle.name).as_("entries"))
		.where(scope)
		.groupby(gle.account)
	).run()
	if require_complete:
		# After authorizing this company, account and GL access, compare only the count.
		# Never publish an unrestricted balance or certify a partial set of entries.
		total = frappe.qb.from_(gle).select(Count(gle.name)).where(scope).run()[0][0]
		if sum(count for _, _, count in rows) != total:
			frappe.throw(_("يلزم الاطلاع على جميع حركات هذا الحساب لاعتماد الجرد."), frappe.PermissionError)
	return {account: balance for account, balance, _ in rows}
