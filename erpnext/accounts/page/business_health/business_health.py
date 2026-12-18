# License: GNU General Public License v3. See license.txt
"""Operational follow-up on today's open items and posted income and expenses."""

import frappe
from frappe.query_builder.functions import Max, Sum
from frappe.utils import add_days, get_first_day, getdate

from erpnext.accounts.utils import get_currency_precision


@frappe.whitelist()
def review(company: str):
	doc = frappe.get_doc("Company", company)
	doc.check_permission("read")
	today = getdate()
	result = {}
	for key, doctype, where, fields in (
		(
			"late",
			"Sales Invoice",
			{"docstatus": 1, "outstanding_amount": [">", 0], "due_date": ["<", today]},
			["customer_name", "due_date", "outstanding_amount", "party_account_currency"],
		),
		(
			"due",
			"Purchase Invoice",
			{"docstatus": 1, "outstanding_amount": [">", 0], "due_date": ["<=", add_days(today, 6)]},
			["supplier_name", "due_date", "outstanding_amount", "party_account_currency"],
		),
		(
			"cash",
			"Cashbox Close",
			{
				"docstatus": 1,
				"difference": ["!=", 0],
				"posting_date": ["between", [get_first_day(today), today]],
			},
			["account", "difference", "currency", "posting_date"],
		),
		(
			"transfers",
			"Remittance Record",
			{"status": ["in", ["قيد المتابعة", "جاهزة للاستلام"]]},
			["network", "reference_no", "follow_up_date"],
		),
	):
		if not frappe.has_permission(doctype, "read"):
			continue
		filters = {"company": company, **where}
		order = {"cash": "posting_date desc", "transfers": "follow_up_date asc"}.get(key, "due_date asc")
		result[key] = dict(
			doctype=doctype,
			filters=filters,
			rows=frappe.get_list(
				doctype,
				filters=filters,
				fields=["name", *fields],
				order_by=order + ", name asc",
				limit=11,
			),
		)
	if all(frappe.has_permission(dt, "read") for dt in ("Item", "Warehouse", "Bin", "Stock Ledger Entry")):
		result.update(_stock(company, today))
	if _can_view_profit():
		start = get_first_day(today)
		previous = get_first_day(add_days(start, -1))
		result["periods"] = [_profit(doc, start, today), _profit(doc, previous, add_days(start, -1))]
	return result


def _stock(company, today):
	warehouses = frappe.get_list(
		"Warehouse",
		filters={"company": company, "is_group": 0, "disabled": 0},
		pluck="name",
		limit=0,
	)
	if not warehouses:
		return {}
	bin_row = frappe.qb.DocType("Bin")
	item = frappe.qb.DocType("Item")
	items = (
		frappe.get_query(item, fields=[item.name], ignore_permissions=False)
		.where(item.disabled == 0)
		.where(item.is_stock_item == 1)
	)
	bins = (
		frappe.get_query(bin_row, fields=[bin_row.item_code], ignore_permissions=False)
		.where(bin_row.warehouse.isin(warehouses))
		.where(bin_row.item_code.isin(items))
		.groupby(bin_row.item_code)
		.select(Sum(bin_row.actual_qty).as_("qty"))
	)
	sle = frappe.qb.DocType("Stock Ledger Entry")
	last = (
		frappe.get_query(sle, fields=[sle.item_code], ignore_permissions=False)
		.where(sle.company == company)
		.where(sle.warehouse.isin(warehouses))
		.where(sle.is_cancelled == 0)
		.where(sle.posting_date <= today)
		.where(sle.actual_qty != 0)
		.groupby(sle.item_code)
		.select(Max(sle.posting_date).as_("last_date"))
	)
	base = (
		frappe.qb.from_(item)
		.inner_join(bins)
		.on(item.name == bins.item_code)
		.select(item.name, item.item_name, item.stock_uom, bins.qty, item.safety_stock)
	)
	low = base.where(item.safety_stock > 0).where(bins.qty <= item.safety_stock).orderby(bins.qty).limit(11)
	idle = (
		base.inner_join(last)
		.on(last.item_code == item.name)
		.select(last.last_date)
		.where(bins.qty > 0)
		.where(last.last_date <= add_days(today, -90))
		.orderby(last.last_date)
		.limit(11)
	)
	return {
		key: dict(doctype="Item", rows=query.run(as_dict=True))
		for key, query in (("low", low), ("idle", idle))
	}


def _can_view_profit():
	return all(frappe.has_permission(dt, "read") for dt in ("GL Entry", "Account"))


def _profit(company, start, end):
	# Actual posted amounts in the company's currency and default finance book only.
	gl = frappe.qb.DocType("GL Entry")
	account = frappe.qb.DocType("Account")
	accounts = frappe.get_query(account, fields=[account.name], ignore_permissions=False).where(
		account.company == company.name
	)
	rows = (
		frappe.get_query(gl, fields=[gl.account], ignore_permissions=False)
		.inner_join(account)
		.on(account.name == gl.account)
		.where(gl.company == company.name)
		.where(gl.account.isin(accounts))
		.where(account.root_type.isin(["Income", "Expense"]))
		.where(gl.posting_date[start:end])
		.where(gl.is_cancelled == 0)
		.where(gl.voucher_type != "Period Closing Voucher")
		.where(gl.finance_book.isnull() | gl.finance_book.isin(["", company.default_finance_book or ""]))
		.select(account.root_type, account.account_type, Sum(gl.credit) - Sum(gl.debit))
		.groupby(gl.account, account.root_type, account.account_type)
	).run()
	precision = get_currency_precision()
	income = sum(amount for _, root, _, amount in rows if root == "Income")
	expenses = -sum(amount for _, root, _, amount in rows if root == "Expense")
	exchange_accounts = {
		company.exchange_gain_loss_account,
		company.exchange_gain_account,
		company.exchange_loss_account,
	} - {None, ""}
	exchange = sum(amount for name, _, _, amount in rows if name in exchange_accounts)
	return dict(
		start=start,
		end=end,
		currency=company.default_currency,
		income=round(income, precision),
		expenses=round(expenses, precision),
		net=round(income - expenses, precision),
		margin=round(100 * (income - expenses) / income, 2) if income > 0 else None,
		exchange=round(exchange, precision) if exchange_accounts else None,
	)
