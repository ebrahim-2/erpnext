# License: GNU General Public License v3. See license.txt
"""Read-only accounting baseline for the encrypted offline workspace.

The snapshot provides a posting window and a permission hint. Document controllers
must check the actual transaction again whenever the device reconnects.
"""

from decimal import Decimal

import frappe
from frappe import _
from frappe.model import get_permitted_fields
from frappe.model.workflow import get_workflow_name
from frappe.query_builder import Order
from frappe.query_builder.functions import Cast_, Round, Sum
from frappe.utils import add_days, getdate, today

from erpnext.accounts import default_accounts
from erpnext.accounts.utils import get_currency_precision, get_fiscal_year
from erpnext.stock import get_company_stock_accounts, get_warehouse_account

VOUCHERS = {
	"journal": "Journal Entry",
	"sale": "Sales Invoice",
	"purchase": "Purchase Invoice",
	"collection": "Payment Entry",
}
DEFAULTS = {
	"receivable": default_accounts.RECEIVABLE,
	"payable": default_accounts.PAYABLE,
	"cash": default_accounts.CASH,
	"income": default_accounts.INCOME,
	"expense": default_accounts.COST_OF_GOODS_SOLD,
}
RECENT_LIMIT = 200


def _can_read(doctype, fields):
	return frappe.has_permission(doctype, "read") and set(fields).issubset(
		get_permitted_fields(doctype, permission_type="read")
	)


def _rights(enabled, *, allow_requests=False):
	rights = {}
	for kind, doctype in VOUCHERS.items():
		workflow = get_workflow_name(doctype)
		visible = enabled and frappe.has_permission(doctype, "read")
		read = visible and not workflow
		submit = frappe.has_permission(doctype, "create") and (
			(read and frappe.has_permission(doctype, "submit")) or (visible and workflow and allow_requests)
		)
		if submit and kind in ("sale", "purchase"):
			submit = frappe.has_permission("Item") and frappe.has_permission(
				"Customer" if kind == "sale" else "Supplier"
			)
		if kind == "collection":
			rights["payment"] = bool(
				submit and frappe.has_permission("Supplier") and frappe.has_permission("Purchase Invoice")
			)
			rights["cancel_payment"] = bool(read and frappe.has_permission(doctype, "cancel"))
			submit = submit and frappe.has_permission("Customer") and frappe.has_permission("Sales Invoice")
		rights[kind] = bool(submit)
		rights["cancel_" + kind] = bool(read and frappe.has_permission(doctype, "cancel"))
	return rights


def _window(company, day):
	year = get_fiscal_year(day, company=company.name, raise_on_missing=False)
	if not year:
		return None, None

	# Apply the same company-wide cut-off as validate_against_pcv. Return only
	# the resulting posting window, never the closing voucher or its contents.
	closed = frappe.db.get_value(
		"Period Closing Voucher",
		{"docstatus": 1, "company": company.name},
		[{"MAX": "period_end_date"}],
	)
	first, last = getdate(year[1]), getdate(year[2])
	for cutoff in (closed, company.accounts_frozen_till_date):
		if cutoff:
			first = max(first, add_days(getdate(cutoff), 1))
	if first > last:
		return None, None
	return first.isoformat(), last.isoformat()


def _closures(company, start, end):
	"""Return only blocks relevant to this user, company, fiscal year and voucher type."""
	period = frappe.qb.DocType("Accounting Period")
	doc = frappe.qb.DocType("Closed Document")
	query = (
		frappe.get_query(
			period,
			fields=[period.start_date, period.end_date, period.exempted_role],
			ignore_permissions=False,
		)
		.inner_join(doc)
		.on(doc.parent == period.name)
		.select(doc.document_type)
		.where(period.company == company)
		.where(period.disabled == 0)
		.where(period.start_date <= end)
		.where(period.end_date >= start)
		.where(doc.closed == 1)
		.where(doc.document_type.isin(list(VOUCHERS.values())))
		.orderby(period.start_date, doc.document_type)
	)
	roles = frappe.get_roles()
	kinds = {doctype: kind for kind, doctype in VOUCHERS.items()}
	return [
		{
			"kind": kinds[row.document_type],
			"from_date": max(start, getdate(row.start_date).isoformat()),
			"to_date": min(end, getdate(row.end_date).isoformat()),
		}
		for row in query.run(as_dict=True)
		if not row.exempted_role or row.exempted_role not in roles
	]


def _amount(value, precision):
	return format(Decimal(value or 0), f".{precision}f")


def _ledger(company, accounts, day, precision):
	"""Match get_balance_on's per-entry rounding and include the default finance book."""
	gle = frappe.qb.DocType("GL Entry")
	books = [""]
	if company.default_finance_book:
		books.append(company.default_finance_book)

	def scoped(fields):
		return (
			frappe.get_query(gle, fields=fields, ignore_permissions=False)
			.where(gle.company == company.name)
			.where(gle.account.isin([row.name for row in accounts]))
			.where(gle.is_cancelled == 0)
			.where(gle.posting_date <= day)
			.where(gle.finance_book.isnull() | gle.finance_book.isin(books))
		)

	# MariaDB's driver converts DECIMAL results to binary floats. Cast to text
	# after rounding in SQL so large balances retain their minor currency units.
	debit = Round(gle.debit_in_account_currency, precision)
	credit = Round(gle.credit_in_account_currency, precision)
	amount = Cast_(Sum(debit) - Sum(credit), "varchar")
	balances = dict(scoped([gle.account]).select(amount.as_("balance")).groupby(gle.account).run())
	for account in accounts:
		account.balance = _amount(balances.get(account.name), precision)

	recent = (
		scoped([gle.posting_date, gle.account, gle.voucher_type, gle.voucher_no, gle.party_type, gle.party])
		.select(Cast_(debit, "varchar").as_("debit"), Cast_(credit, "varchar").as_("credit"))
		.orderby(gle.posting_date, gle.creation, gle.name, order=Order.desc)
		.limit(RECENT_LIMIT + 1)
		.run(as_dict=True)
	)
	for row in recent:
		row.date = getdate(row.pop("posting_date")).isoformat()
		for side in ("debit", "credit"):
			row[side] = _amount(row[side], precision)
	return recent


def _catalog(doctype, fields, filters, limit):
	if not _can_read(doctype, fields):
		return [], False
	rows = frappe.get_list(
		doctype,
		filters={"disabled": 0, **filters},
		fields=fields,
		order_by="modified desc, name",
		limit_page_length=limit + 1,
	)
	return rows[:limit], len(rows) > limit


def _warehouse_accounts(company, accounts):
	"""Resolve visible warehouses just as Purchase Invoice does for update_stock."""
	if not company.enable_perpetual_inventory or company.enable_item_wise_inventory_account:
		return {}
	visible = {r.name for r in accounts if r.account_type == "Stock" and r.root_type == "Asset"}
	fields = ["company", "parent_warehouse", "account", "is_group", "disabled"]
	if not visible or not _can_read("Warehouse", fields):
		return {}

	warehouses = frappe.get_list(
		"Warehouse",
		filters={"company": company.name},
		fields=["name", *fields],
		order_by="lft, rgt",
		limit=0,
	)
	# The single-stock-account fallback must consider every account in the
	# company to detect ambiguity, but only permitted accounts can be returned.
	stock_accounts = get_company_stock_accounts(company.name)
	parents = {}
	result = {}
	for warehouse in warehouses:
		if not warehouse.account and warehouse.parent_warehouse and warehouse.parent_warehouse not in parents:
			# A missing ancestor can override the default. Never guess its mapping.
			continue
		warehouse.account = get_warehouse_account(
			warehouse, parents, raise_error=False, stock_accounts=stock_accounts
		)
		if warehouse.is_group:
			parents[warehouse.name] = warehouse
		elif not warehouse.disabled and warehouse.account in visible:
			result[warehouse.name] = warehouse.account
	return result


def _profit_snapshot(company, accounts, day, precision):
	if not accounts or not _can_read("GL Entry", ["debit", "credit"]):
		return None
	types = {r.name: r.root_type for r in accounts if r.root_type in ("Income", "Expense")}
	if not types:
		return None
	gl = frappe.qb.DocType("GL Entry")
	base = Cast_(Sum(Round(gl.debit, precision)) - Sum(Round(gl.credit, precision)), "varchar")
	rows = (
		frappe.get_query(gl, fields=[gl.account], ignore_permissions=False)
		.where(gl.company == company.name)
		.where(gl.account.isin(list(types)))
		.where(gl.posting_date == day)
		.where(gl.is_cancelled == 0)
		.where(gl.voucher_type != "Period Closing Voucher")
		.where(gl.finance_book.isnull() | gl.finance_book.isin(["", company.default_finance_book or ""]))
		.select(base.as_("balance"))
		.groupby(gl.account)
		.orderby(gl.account)
		.run()
	)
	return [
		{"account": account, "root": types[account], "balance": _amount(balance, precision)}
		for account, balance in rows
	]


def get_books(company: str):
	from erpnext.accounts.local_schedule import credit_limits, party_snapshot

	doc = frappe.get_doc("Company", company)
	doc.check_permission("read")
	day = today()
	precision = get_currency_precision()
	# Device money uses integer millionths. Never truncate companies that
	# configure finer currency precision.
	supported = 0 <= precision <= 6
	policy = frappe.db.get_value(
		"Local Operator Policy",
		dict(company=company, user=frappe.session.user),
		["sales_only", "allow_cancel"],
		as_dict=True,
	)
	sales_only = bool(policy and policy.sales_only)
	ledger_access = (
		supported
		and not sales_only
		and _can_read(
			"Account", ["account_type", "root_type", "account_currency", "freeze_account", "disabled"]
		)
		and _can_read(
			"GL Entry",
			[
				"account",
				"debit_in_account_currency",
				"credit_in_account_currency",
				"posting_date",
				"finance_book",
				"is_cancelled",
				"voucher_type",
				"voucher_no",
				"party_type",
				"party",
			],
		)
	)
	leaves = []
	accounts = []
	recent = []
	start = end = None
	closed = []
	if ledger_access:
		leaves = frappe.get_list(
			"Account",
			filters={
				"company": company,
				"is_group": 0,
			},
			fields=[
				"name",
				"account_type",
				"root_type",
				"balance_must_be",
				"disabled",
				"freeze_account",
				"account_currency",
			],
			order_by="name",
			limit_page_length=0,
		)
		accounts = [
			row
			for row in leaves
			if not row.disabled
			and row.freeze_account != "Yes"
			and row.account_currency == doc.default_currency
		]
	if accounts:
		recent = _ledger(doc, accounts, day, precision)
		start, end = _window(doc, day)
		if start and _can_read("Accounting Period", ["start_date", "end_date", "exempted_role"]):
			closed = _closures(company, start, end)
		else:
			start = end = None

	permissions = _rights(bool(start and start <= day and not doc.is_group), allow_requests=True)
	if policy and not policy.allow_cancel:
		for key in permissions:
			if key.startswith("cancel_"):
				permissions[key] = False
	visible = {row.name for row in accounts}

	def default(purpose):
		name = doc.get_default_account(purpose)
		return name if name in visible else ""

	suppliers = []
	buy_items = []
	supplier_limit = item_limit = False
	if permissions["journal"] or permissions["purchase"]:
		suppliers, supplier_limit = _catalog(
			"Supplier", ["name", "supplier_name", "default_currency"], {}, 5000
		)
	if permissions["purchase"]:
		buy_items, item_limit = _catalog(
			"Item",
			["name", "item_name", "stock_uom", "is_stock_item"],
			{"has_variants": 0, "is_purchase_item": 1, "is_fixed_asset": 0},
			10000,
		)
		for item in buy_items:
			item["unit"] = _(item.stock_uom)
		_purchase_history(company, suppliers, buy_items)

	return {
		"currency": doc.default_currency,
		"precision": precision,
		"as_of": day,
		"from_date": start,
		"to_date": end,
		"closed": closed + [{**c, "kind": "payment"} for c in closed if c["kind"] == "collection"],
		"permissions": permissions,
		"can_read_ledger": bool(ledger_access),
		"sales_only": sales_only,
		"can_open": bool(
			permissions["journal"]
			and not frappe.db.exists("Period Closing Voucher", {"docstatus": 1, "company": company})
		),
		"accounts": accounts,
		"profit": _profit_snapshot(doc, leaves, day, precision),
		"party_balances": party_snapshot(doc, leaves, precision, day),
		"credit_limits": credit_limits(doc) if ledger_access else {},
		"defaults": {key: default(purpose) for key, purpose in DEFAULTS.items()},
		"perpetual": bool(doc.enable_perpetual_inventory),
		"warehouse_accounts": _warehouse_accounts(doc, accounts)
		if permissions["purchase"] or permissions["sale"]
		else {},
		"stock_account": default(default_accounts.STOCK_RECEIVED_BUT_NOT_BILLED)
		if doc.enable_perpetual_inventory
		else "",
		"recent": recent[:RECENT_LIMIT],
		"recent_limit": RECENT_LIMIT,
		"recent_limited": len(recent) > RECENT_LIMIT,
		"partial": frappe.session.user != "Administrator" or not accounts or len(leaves) != len(accounts),
		"unsupported_precision": not supported,
		"suppliers": suppliers,
		"buy_items": buy_items,
		"limited": supplier_limit or item_limit,
	}


def _purchase_history(company, suppliers, items):
	"""Only read child prices from submitted invoices visible to this operator."""
	headers = ["name", "supplier", "posting_date", "currency"]
	fields = ["parent", "item_code", "uom", "rate"]
	if not items or not suppliers or not _can_read("Purchase Invoice", headers):
		return
	if not set(fields).issubset(
		get_permitted_fields("Purchase Invoice Item", parenttype="Purchase Invoice", permission_type="read")
	):
		return
	invoices = frappe.get_list(
		"Purchase Invoice",
		filters={
			"company": company,
			"docstatus": 1,
			"is_return": 0,
			"supplier": ["in", [s.name for s in suppliers]],
		},
		fields=headers,
		order_by="posting_date desc,creation desc",
		limit=500,
	)
	if not invoices or not all(r.supplier and r.posting_date and r.currency for r in invoices):
		return
	by_item = {i.name: i for i in items}
	by_invoice = {i.name: i for i in invoices}
	rows = frappe.get_all(
		"Purchase Invoice Item",
		filters={
			"parenttype": "Purchase Invoice",
			"parent": ["in", list(by_invoice)],
			"item_code": ["in", list(by_item)],
		},
		fields=fields,
		order_by="creation desc,idx",
		limit=10000,
	)
	for row in sorted(rows, key=lambda r: by_invoice[r.parent].posting_date, reverse=True):
		inv = by_invoice[row.parent]
		history = by_item[row.item_code].setdefault("history", [])
		if len(history) < 30:
			history.append([inv.supplier, str(inv.posting_date), _(row.uom), str(row.rate), inv.currency])
