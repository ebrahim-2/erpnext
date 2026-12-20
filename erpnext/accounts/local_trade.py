# License: GNU General Public License v3. See license.txt
"""Reconcile local credit invoices using the normal ERPNext invoice and ledger controllers."""

import re
from collections import defaultdict
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import getdate, today

import erpnext
from erpnext.accounts import local_fx, local_taxes
from erpnext.accounts.default_accounts import (
	COST_OF_GOODS_SOLD,
	STOCK_RECEIVED_BUT_NOT_BILLED,
	get_default_account,
)
from erpnext.accounts.local_trade_stock import InvoiceStock
from erpnext.accounts.party import get_party_account
from erpnext.accounts.services.gl_validator import validate_accounting_period
from erpnext.accounts.utils import is_immutable_ledger_enabled
from erpnext.selling import local_sales

INVOICES = {"sale": "Sales Invoice", "purchase": "Purchase Invoice"}
LINE_FIELDS = {"code", "unit", "qty", "rate", "account"}
PACK_FIELDS = LINE_FIELDS | {"pack_unit", "pack_factor"}


def _authorize(actor, company, kind, date):
	if actor != frappe.session.user or actor == "Guest":
		raise frappe.PermissionError
	if (
		kind not in INVOICES
		or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date)
		or not getdate(date)
		or getdate(date) > getdate(today())
	):
		frappe.throw(_("تحقّق من نوع الفاتورة وتاريخ الترحيل."))
	frappe.has_permission(INVOICES[kind], "read", throw=True)
	return local_sales._company(company)


def _positive(value, quantity=False):
	pattern = r"[0-9]{1,9}" if quantity else r"[0-9]{1,12}"
	if (
		not isinstance(value, str)
		or not re.fullmatch(pattern + r"(?:\.[0-9]{1,6})?", value)
		or Decimal(value) <= 0
	):
		frappe.throw(_("تحقّق من الكمية والسعر والإجمالي."))
	return Decimal(value)


def _validate_packs(lines):
	"""Check the conversion reviewed offline, without converting stock quantities a second time."""
	from erpnext.stock.local_inventory import _units

	packed = [line for line in lines if "pack_unit" in line]
	if not packed:
		return
	names = {line["pack_unit"] for line in packed}
	whole = _units(names | {line["unit"] for line in packed})
	# Item read access was checked in bulk above. Lock only the relevant child
	# rows so an Item edit cannot change the conversion during posting.
	factors = {}
	for code, unit, factor in frappe.db.get_values(
		"UOM Conversion Detail",
		{
			"parenttype": "Item",
			"parentfield": "uoms",
			"parent": ["in", list({line["code"] for line in packed})],
			"uom": ["in", list(names)],
		},
		["parent", "uom", "conversion_factor"],
		order_by="name",
		for_update=True,
	):
		factors[code, unit] = Decimal(str(factor or 0))
	for line in packed:
		stock_unit, pack = line["unit"], line["pack_unit"]
		factor = _positive(line["pack_factor"])
		quantity = Decimal(line["qty"])
		if (
			pack == stock_unit
			or pack not in whole
			or stock_unit not in whole
			or factors.get((line["code"], pack)) != factor
			or (whole[pack] and quantity % factor)
			or (whole[stock_unit] and quantity % 1)
		):
			frappe.throw(_("راجع وحدة العبوة ومعامل التحويل والكمية. حدّث بيانات الأصناف قبل المزامنة."))


def _validate_lines(lines, company, sale, total, *, update_stock=False, adjustment=None):
	if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
		frappe.throw(_("Invalid items"))
	amount = Decimal(0)
	for row in lines:
		if (
			not isinstance(row, dict)
			or set(row) not in (LINE_FIELDS, PACK_FIELDS)
			or not all(isinstance(value, str) and value for value in row.values())
		):
			frappe.throw(_("Invalid items"))
		amount += _positive(row["qty"], quantity=True) * _positive(row["rate"])
	if adjustment is None and amount != total:
		frappe.throw(_("إجمالي الفاتورة لا يطابق مجموع الأصناف."))

	codes = {r["code"] for r in lines}
	items = frappe.get_list(
		"Item",
		filters={
			"name": ["in", list(codes)],
			"disabled": 0,
			"has_variants": 0,
			"is_fixed_asset": 0,
			"is_sales_item" if sale else "is_purchase_item": 1,
		},
		fields=["name", "stock_uom", "is_stock_item"],
		limit=len(codes),
	)
	accounts = {r["account"] for r in lines}
	available = frappe.get_list(
		"Account",
		filters={
			"name": ["in", list(accounts)],
			"company": company.name,
			"disabled": 0,
			"is_group": 0,
			"account_currency": company.default_currency,
		},
		fields=["name", "root_type"],
		limit=len(accounts),
	)
	units = {item.name: item.stock_uom for item in items}
	if units.keys() != codes or {a.name for a in available} != accounts:
		raise frappe.PermissionError
	_validate_packs(lines)
	profit_accounts = {a.name for a in available if a.root_type == ("Income" if sale else "Expense")}
	stock = set()
	if not sale and erpnext.is_perpetual_inventory_enabled(company.name):
		stock = {item.name for item in items if item.is_stock_item}
		if stock:
			purpose = COST_OF_GOODS_SOLD if update_stock else STOCK_RECEIVED_BUT_NOT_BILLED
			stock_account = get_default_account(company.name, purpose, required=True)
	for row in lines:
		if units[row["code"]] != row["unit"]:
			frappe.throw(_("Stock unit changed. Review this draft."))
		if row["account"] not in ({stock_account} if row["code"] in stock else profit_accounts):
			frappe.throw(_("راجع حساب الصنف في الفاتورة."))


def _validate_invoice(
	doc, company, sale, party, control, lines, total, currency, date, inventory=None, fx=None, adjustment=None
):
	rate = Decimal(fx["rate"]) if fx else Decimal(1)
	account_field = "income_account" if sale else "expense_account"
	if (
		doc.company != company
		or doc.get("customer" if sale else "supplier") != party
		or doc.get("debit_to" if sale else "credit_to") != control
		or getdate(doc.posting_date) != getdate(date)
		or doc.currency != currency
		or doc.party_account_currency != (fx["account_currency"] if fx else currency)
		or Decimal(str(doc.conversion_rate)) != rate
		or bool(doc.update_stock) != bool(inventory)
		or doc.is_return
		or doc.rounding_adjustment
		or Decimal(str(doc.grand_total)) != total
		or Decimal(str(doc.base_grand_total)) != total * rate
		or len(doc.items) != len(lines)
	):
		frappe.throw(_("تغيّرت بيانات الفاتورة أو إجماليها. راجع الفاتورة في النظام."))
	projection = local_taxes.amounts(lines, adjustment, rate)
	local_taxes.verify(doc, adjustment, projection)
	for item, line, net in zip(doc.items, lines, projection.net, strict=True):
		if (
			item.item_code != line["code"]
			or item.get(account_field) != line["account"]
			or (inventory and (item.warehouse != inventory.warehouse or item.stock_qty != item.qty))
			or item.uom != line["unit"]
			or item.stock_uom != item.uom
			or item.conversion_factor != 1
			or item.discount_amount
			or item.discount_percentage
			or Decimal(str(item.qty)) != Decimal(line["qty"])
			or Decimal(str(item.rate)) != Decimal(line["rate"])
			or Decimal(str(item.amount)) != Decimal(line["qty"]) * Decimal(line["rate"])
			or Decimal(str(item.net_amount)) != net
			or Decimal(str(item.base_net_amount)) != net * rate
		):
			frappe.throw(_("تغيّر سعر الصنف أو كميته أو حسابه. راجع الفاتورة في النظام."))


def _verify_ledger(
	doc,
	sale,
	control,
	party,
	lines,
	total,
	inventory=None,
	fx=None,
	expected_outstanding=None,
	adjustment=None,
):
	"""Compare both sides per account, allowing ERPNext to merge repeated lines."""
	rate = Decimal(fx["rate"]) if fx else Decimal(1)
	base = fx["base_currency"] if fx else doc.currency
	control_currency = fx["account_currency"] if fx else doc.currency
	party_total = total if control_currency == doc.currency else total * rate
	if expected_outstanding is None:
		expected_outstanding = party_total
	# Positive transaction values, with the side reversed for credit/debit notes.
	party_debit = sale != bool(doc.is_return)
	transactions = defaultdict(Decimal)
	transactions[(control, party, party_debit)] = total
	projection = local_taxes.amounts(lines, adjustment, rate)
	for line, net in zip(lines, projection.net, strict=True):
		transactions[(line["account"], "", not party_debit)] += net
	if adjustment:
		for tax, amount in zip(adjustment["rows"], projection.taxes, strict=True):
			if amount:
				transactions[(tax["account"], "", not party_debit)] += amount
	expected = defaultdict(Decimal, {k: value * rate for k, value in transactions.items()})
	if inventory:
		inventory.verify(doc, expected)
		if fx and not sale and inventory.account:
			# A standard-cost purchase splits the exact stock debit and the
			# purchase price variance in both currencies.
			transactions = {key: value / rate for key, value in expected.items()}

	# This exact voucher has passed read and submit permission checks. Inspect all its
	# GL rows internally, including any hidden by the user's report filters.
	rows = frappe.get_all(
		"GL Entry",
		filters={"voucher_type": doc.doctype, "voucher_no": doc.name, "is_cancelled": 0},
		fields=[
			"account",
			"party_type",
			"party",
			"debit",
			"credit",
			"debit_in_account_currency",
			"credit_in_account_currency",
			"account_currency",
			"transaction_currency",
			"transaction_exchange_rate",
			"debit_in_transaction_currency",
			"credit_in_transaction_currency",
			"company",
			"posting_date",
		],
	)
	actual = defaultdict(Decimal)
	foreign = defaultdict(Decimal)
	for row in rows:
		key = (row.account, row.party or "", bool(row.debit))
		if (
			row.company != doc.company
			or row.account_currency != (control_currency if row.account == control else base)
			or (
				row.account_currency == base
				and (
					row.debit_in_account_currency != row.debit or row.credit_in_account_currency != row.credit
				)
			)
			or (
				row.account_currency != base
				and (
					row.debit_in_account_currency != row.debit_in_transaction_currency
					or row.credit_in_account_currency != row.credit_in_transaction_currency
				)
			)
			or (row.account == control and row.party_type != ("Customer" if sale else "Supplier"))
			or getdate(row.posting_date) != getdate(doc.posting_date)
			or bool(row.debit) == bool(row.credit)
			or row.debit < 0
			or row.credit < 0
		):
			frappe.throw(_("راجع عملة القيد وتاريخه ومبالغه."))
		actual[key] += Decimal(str(row.debit or row.credit))
		if fx and key in transactions:
			if (
				row.transaction_currency != doc.currency
				or Decimal(str(row.transaction_exchange_rate or 0)) != rate
				or bool(row.debit_in_transaction_currency) != bool(row.debit)
				or bool(row.credit_in_transaction_currency) != bool(row.credit)
				or row.debit_in_transaction_currency < 0
				or row.credit_in_transaction_currency < 0
			):
				frappe.throw(_("راجع عملة الفاتورة وسعر الصرف في القيود."))
			foreign[key] += Decimal(
				str(row.debit_in_transaction_currency or row.credit_in_transaction_currency)
			)
	if (
		doc.docstatus != 1
		or actual != expected
		or (fx and foreign != transactions)
		or Decimal(str(doc.outstanding_amount)) != expected_outstanding
	):
		frappe.throw(_("القيود المحاسبية لا تطابق الفاتورة المحفوظة على الجهاز."))


@frappe.whitelist(methods=["POST"])
def post(
	actor: str,
	operation: str,
	company: str,
	date: str,
	currency: str,
	kind: str,
	party: str,
	lines: list,
	control: str,
	total: str,
	stock: dict | None = None,
	fx: dict | None = None,
	adjustment: dict | None = None,
	cash: dict | None = None,
):
	"""Submit and acknowledge atomically. A failed comparison aborts the entire request."""
	from erpnext.accounts import local_pos

	org = _authorize(actor, company, kind, date)
	doctype = INVOICES[kind]
	payload = ["trade.post", company, date, currency, kind, party, lines, control, total]
	if stock is not None:
		payload.append(stock)
	if fx is not None:
		payload.extend(["fx", fx])
	if adjustment is not None:
		payload.extend(["adjustment", adjustment])
	if cash is not None:
		payload.extend(["cash", cash])
	key, digest, previous = local_sales._check_receipt(actor, operation, doctype, payload, company=company)
	if previous:
		return local_pos.replay(previous, cash, company)
	if cash is not None:
		if kind != "sale" or fx:
			local_pos.invalid()
		local_pos.validate(cash, org, currency, date, _positive(total))

	frappe.has_permission(doctype, "create", throw=True)
	if not get_workflow_name(doctype):
		frappe.has_permission(doctype, "submit", throw=True)
	sale = kind == "sale"
	party_type = "Customer" if sale else "Supplier"
	counterparty = frappe.get_doc(party_type, party)
	counterparty.check_permission("read")
	account = frappe.get_doc("Account", control)
	account.check_permission("read")
	if (
		org.is_group
		or counterparty.disabled
		or counterparty.default_currency not in (None, "", currency, org.default_currency)
		or account.company != company
		or account.disabled
		or account.is_group
		or account.freeze_account == "Yes"
		or account.account_type != ("Receivable" if sale else "Payable")
		or control != get_party_account(party_type, party, company)
	):
		frappe.throw(_("تحقّق من الطرف وحسابه وعملة الشركة."))

	value = _positive(total)
	_validate_lines(lines, org, sale, value, update_stock=stock is not None, adjustment=adjustment)
	rate = local_fx.validate(org, currency, account.account_currency, value, lines, fx)
	local_taxes.validate(org, kind, lines, value, adjustment, rate)
	inventory = InvoiceStock(org, sale, lines, date, stock) if stock is not None else None
	if inventory and inventory.account and not sale:
		# A perpetual purchase with Update Stock debits the warehouse asset directly.
		lines = [{**line, "account": inventory.account} for line in lines]
	local_sales._reserve(key, digest)
	doc = frappe.new_doc(doctype)
	doc.update(
		{
			"company": company,
			"currency": currency,
			"conversion_rate": float(rate),
			"posting_date": date,
			"set_posting_time": 1,
			"update_stock": int(bool(inventory)),
			"customer" if sale else "supplier": party,
			"debit_to" if sale else "credit_to": control,
			"party_account_currency": account.account_currency,
			"items": [
				{
					"item_code": row["code"],
					"qty": float(row["qty"]),
					"rate": float(row["rate"]),
					"stock_uom": row["unit"],
					"uom": row["unit"],
					"conversion_factor": 1,
					"income_account" if sale else "expense_account": row["account"],
				}
				for row in lines
			],
		}
	)
	if fx:
		# Keep explicit transaction and base values, including minor units.
		doc.disable_rounded_total = 1
	if inventory:
		doc.posting_time = inventory.time
		for row in doc.items:
			row.warehouse = inventory.warehouse
	local_taxes.apply(doc, kind, adjustment)
	doc.set_missing_values()
	if inventory:
		inventory.apply(doc)
	doc.insert()
	doc.check_permission("read")
	_validate_invoice(
		doc, company, sale, party, control, lines, value, currency, date, inventory, fx, adjustment
	)
	if inventory:
		inventory.validate_prices(doc)
	if get_workflow_name(doctype, doc):
		from erpnext.accounts.local_approval import hold

		return hold(doc, key, operation, company)
	doc.check_permission("submit")
	doc.submit()
	doc.reload()
	_validate_invoice(
		doc, company, sale, party, control, lines, value, currency, date, inventory, fx, adjustment
	)
	_verify_ledger(doc, sale, control, party, lines, value, inventory, fx, adjustment=adjustment)
	ack = local_sales.finish_posting(key, doctype, doc.name, operation, company)
	if cash is not None:
		ack["payment"] = local_pos.settle(doc, cash, operation)
	return ack


@frappe.whitelist(methods=["POST"])
def reverse(actor: str, operation: str, company: str, date: str, original: str, kind: str):
	"""Cancel only the caller's submitted, still-unpaid invoice through its controller."""
	_authorize(actor, company, kind, date)
	doctype = INVOICES[kind]
	key, digest, previous = local_sales._check_receipt(
		actor, operation, doctype, ["trade.reverse", company, date, original, kind], company=company
	)
	if previous:
		return previous
	name = local_sales.original_posting(actor, original, doctype, company)
	doc = frappe.get_doc(doctype, name, for_update=True)
	doc.check_permission("read")
	doc.check_permission("cancel")
	if doc.owner != actor or doc.company != company:
		raise frappe.PermissionError
	if (
		doc.docstatus != 1
		or get_workflow_name(doctype, doc)
		or doc.update_stock
		or getdate(doc.posting_date) > getdate(date)
		or doc.outstanding_amount
		!= (doc.grand_total if doc.party_account_currency == doc.currency else doc.base_grand_total)
	):
		frappe.throw(_("راجع الفاتورة والمدفوعات المرتبطة بها قبل الإلغاء."))
	if is_immutable_ledger_enabled():
		validate_accounting_period(
			[frappe._dict(company=company, voucher_type=doctype, posting_date=getdate())]
		)
	local_sales._reserve(key, digest)
	doc.cancel()
	# A mutable ledger marks both sides cancelled, an immutable one keeps both active.
	active = frappe.get_all(
		"GL Entry",
		filters={"voucher_type": doctype, "voucher_no": name, "is_cancelled": 0},
		fields=[
			"account",
			"party",
			"debit",
			"credit",
			"debit_in_account_currency",
			"credit_in_account_currency",
			"debit_in_transaction_currency",
			"credit_in_transaction_currency",
		],
	)
	net = defaultdict(Decimal)
	for row in active:
		for suffix in ("", "_in_account_currency", "_in_transaction_currency"):
			net[(row.account, row.party or "", suffix)] += Decimal(str(row["debit" + suffix] or 0)) - Decimal(
				str(row["credit" + suffix] or 0)
			)
	if doc.docstatus != 2 or any(net.values()):
		frappe.throw(_("لم يكتمل عكس قيود الفاتورة."))
	return local_sales.finish_posting(key, doctype, doc.name, operation, company, action="reverse")
