# License: GNU General Public License v3. See license.txt
"""Local work profiles, replay protection, draft sales, and cash receipts."""

import hashlib
import json
import re
from decimal import Decimal
from uuid import UUID

import frappe
from frappe import _
from frappe.sessions import get_csrf_token
from frappe.utils import cint, get_system_timezone, getdate, today

RECEIPT = "Offline Sales Receipt"
INVOICE = "Sales Invoice"
PAYMENT = "Payment Entry"


def _can_collect():
	return all(frappe.has_permission(dt) for dt in (PAYMENT, "Account")) and frappe.has_permission(
		PAYMENT, "create"
	)


def check_profile():
	"""Block disabled work profiles at reconnect. Standard permissions still apply to every request."""
	revoked = frappe.conf.get("local_revoked_profiles")
	profile = (
		frappe.get_request_header("X-ERPNext-Profile")
		if revoked or getattr(frappe.local, "request", None)
		else None
	)
	if profile and (
		(revoked and profile in revoked) or frappe.db.get_value("Local Work Device", profile, "revoked")
	):
		frappe.local.response_headers["X-ERPNext-Profile-Revoked"] = "1"
		raise frappe.PermissionError


def _profile_access():
	from erpnext.stock.local_inventory import can_access

	frappe.has_permission("Company", throw=True)
	if can_access() or (frappe.has_permission("Account") and frappe.has_permission("GL Entry")):
		return
	_authorize()


def _authorize():
	for doctype in (INVOICE, "Company", "Customer"):
		frappe.has_permission(doctype, throw=True)
	if not _can_collect():
		frappe.has_permission(INVOICE, "create", throw=True)
		frappe.has_permission("Item", throw=True)


def _company(company):
	doc = frappe.get_doc("Company", company)
	doc.check_permission("read")
	return doc


@frappe.whitelist(methods=["GET"])
def session():
	check_profile()
	_profile_access()
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return {
		"user": frappe.session.user,
		"companies": frappe.get_list("Company", fields=["name"], order_by="name", limit_page_length=500),
		"default": frappe.defaults.get_user_default("Company"),
		"csrf": get_csrf_token(),
	}


@frappe.whitelist(methods=["POST"])
def snapshot(
	company: str,
	pending: list | None = None,
	versions: dict | None = None,
	invoices: list | None = None,
	waiting: list | None = None,
):
	from erpnext.accounts import (
		local_approval,
		local_cash_count,
		local_fx,
		local_operations,
		local_payment,
		local_pos,
		local_schedule,
		local_settlement,
		local_taxes,
		local_timeline,
	)
	from erpnext.accounts.local_balances import get_books
	from erpnext.accounts.page.business_day.business_day import get_overview
	from erpnext.selling import local_masters, local_orders
	from erpnext.stock import local_inventory

	check_profile()
	_profile_access()
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	can_read_sales = frappe.has_permission(INVOICE) and frappe.has_permission("Customer")
	currency = _company(company).default_currency
	customers = (
		frappe.get_list(
			"Customer",
			filters={"disabled": 0},
			fields=["name", "customer_name", "default_currency"],
			order_by="modified desc, name",
			limit_page_length=5001,
		)
		if frappe.has_permission("Customer")
		else []
	)
	can_sell = bool(
		can_read_sales and frappe.has_permission(INVOICE, "create") and frappe.has_permission("Item")
	)
	items = (
		frappe.get_list(
			"Item",
			filters={"disabled": 0, "is_sales_item": 1, "has_variants": 0, "is_fixed_asset": 0},
			fields=["name", "item_name", "stock_uom"],
			order_by="modified desc, name",
			limit_page_length=10001,
		)
		if can_sell
		else []
	)
	recent = (
		frappe.get_list(
			INVOICE,
			filters={"company": company},
			fields=["name", "customer_name", "posting_date", "grand_total", "currency", "docstatus"],
			order_by="modified desc, name",
			limit_page_length=50,
		)
		if can_read_sales
		else []
	)
	_add_reference_prices(items, currency, customers[:5000])
	_add_stock(items, company)
	for row in items:
		row["unit"] = _(row.stock_uom)
	books = get_books(company)
	if books["can_read_ledger"]:
		books["day"] = {}
		for key, section in get_overview(company, books["as_of"]).items():
			books["day"][key] = [
				{"currency": r[section["currency_field"]], "amount": format(Decimal(str(r.amount or 0)), "f")}
				for r in section["rows"]
			]
	data = {
		"user": frappe.session.user,
		"company": company,
		"currency": currency,
		"can_sell": can_sell,
		"time_zone": get_system_timezone(),
		"offline_hours": min(720, max(1, cint(frappe.conf.get("local_offline_hours", 24)))),
		"inventory": None if books["sales_only"] else local_inventory.snapshot(company),
		"cash_count": local_cash_count.snapshot(company) if books["can_read_ledger"] else None,
		"masters": None if books["sales_only"] else local_masters.snapshot(company),
		"books": books,
		"fx": local_fx.snapshot(company) if books["can_read_ledger"] else None,
		"taxes": local_taxes.snapshot(company) if books["can_read_ledger"] else None,
		"approvals": {"rules": {}, "items": [], "statuses": {}}
		if books["sales_only"]
		else local_approval.snapshot(company, waiting or []),
		"open_invoices": _open_invoices(company, invoices or []) if books["can_read_ledger"] else [],
		"payables": local_payment.snapshot(company) if books["permissions"]["payment"] else None,
		"confirmed": _confirmed(company, pending or []),
		"collections": _collection_snapshot(company)
		if can_read_sales and not books["sales_only"] and _can_collect()
		else None,
		"customers": customers[:5000],
		"items": items[:10000],
		"recent": recent,
		"timeline": local_timeline.snapshot(company, currency) if books["can_read_ledger"] else [],
		"limited": len(customers) > 5000 or len(items) > 10000,
	}
	data["orders"] = local_orders.snapshot(company) if books["can_read_ledger"] else []
	data["pos"] = local_pos.snapshot(company) if books["can_read_ledger"] else None
	data["schedule"] = local_schedule.snapshot(company) if books["can_read_ledger"] else None
	data["operations"] = local_operations.snapshot(data) if books["can_read_ledger"] else {}
	data["settlement"] = (
		local_settlement.snapshot(company, data["fx"]) if books["permissions"]["journal"] else None
	)
	if data["inventory"] and books["can_read_ledger"]:
		from erpnext.stock.local_valuation import add_valuation

		add_valuation(company, data["inventory"], books, data["open_invoices"])
	return _compact(data, versions or {})


def _compact(data, versions):
	"""Re-evaluate permissions every time, omit unchanged large sections on the wire."""
	result = dict(data, versions={})
	for section in (
		"orders",
		"pos",
		"schedule",
		"operations",
		"customers",
		"items",
		"books",
		"fx",
		"taxes",
		"settlement",
		"approvals",
		"recent",
		"timeline",
		"collections",
		"payables",
		"inventory",
		"masters",
		"cash_count",
	):
		digest = hashlib.sha256(frappe.as_json(data[section], indent=None).encode()).hexdigest()
		result["versions"][section] = digest
		if versions.get(section) == digest:
			del result[section]
	return result


def _open_invoices(company, operations):
	"""Outstanding in control currency, restricted to this profile's submitted invoices.

	Collection and payment lists omit invoices without a matching cash account.
	Returning goods does not require a cash account or payment permissions.
	"""
	from erpnext.accounts.local_balances import _can_read

	if not all(isinstance(op, str) for op in operations):
		frappe.throw(_("Invalid request ID"))
	keys = [_operation_key(frappe.session.user, op) for op in operations]
	result = []
	for index in range(0, len(keys), 500):
		receipts = frappe.get_all(
			RECEIPT,
			filters={"name": ["in", keys[index : index + 500]], "company": company, "action": "post"},
			fields=["voucher_type", "invoice_id"],
			limit=0,
		)
		for doctype, party, control in (
			(INVOICE, "customer", "debit_to"),
			("Purchase Invoice", "supplier", "credit_to"),
		):
			names = [r.invoice_id for r in receipts if r.voucher_type == doctype]
			fields = [
				"currency",
				"party_account_currency",
				"outstanding_amount",
				party,
				control,
				"due_date",
				"posting_date",
			]
			if not names or not _can_read(doctype, fields):
				continue
			for row in frappe.get_list(
				doctype,
				filters={
					"name": ["in", names],
					"company": company,
					"docstatus": 1,
					"is_return": 0,
					"outstanding_amount": [">", 0],
				},
				fields=["name", *fields],
				order_by="name",
				limit=0,
			):
				row.outstanding_amount = format(Decimal(str(row.outstanding_amount)), "f")
				result.append(row)
	return result


def _confirmed(company, pending):
	"""Avoid counting accepted operations twice after a lost response and a fresh download."""
	if not all(isinstance(op, str) for op in pending):
		frappe.throw(_("Invalid request ID"))
	keys = {_operation_key(frappe.session.user, op): op for op in pending}
	names = list(keys)
	# Private receipts have no Desk read access. Return only UUIDs supplied by this actor.
	return [
		keys[name]
		for batch in (names[i : i + 500] for i in range(0, len(keys), 500))
		for name in frappe.get_all(
			RECEIPT,
			filters={"name": ["in", batch], "company": company, "action": ["in", ["post", "reverse"]]},
			pluck="name",
		)
	]


def _add_stock(items, company):
	"""Last known physical quantities only. Do not infer availability or reserve inventory."""
	if not items or not all(frappe.has_permission(dt) for dt in ("Warehouse", "Bin")):
		return
	warehouses = frappe.get_list(
		"Warehouse",
		filters={"company": company, "is_group": 0, "disabled": 0},
		pluck="name",
		limit_page_length=0,
	)
	if not warehouses:
		return
	by_code = {item.name: item for item in items}
	for row in frappe.get_list(
		"Bin",
		filters={"warehouse": ["in", warehouses], "item_code": ["in", list(by_code)]},
		fields=["item_code", {"SUM": "actual_qty", "as": "quantity"}],
		group_by="item_code",
		order_by="item_code",
		limit_page_length=0,
	):
		by_code[row.item_code]["stock"] = row.quantity


def _add_reference_prices(items, currency, customers=None):
	"""Cache eligible unit suggestions. Cashiers still review explicit invoice rates."""
	from erpnext.accounts.local_balances import _can_read

	fields = [
		"name",
		"item_code",
		"price_list",
		"uom",
		"price_list_rate",
		"customer",
		"valid_from",
		"valid_upto",
	]
	if not items or not _can_read("Item Price", fields) or not frappe.has_permission("Price List"):
		return
	default = frappe.db.get_single_value("Selling Settings", "selling_price_list")
	allowed = frappe.get_list(
		"Price List", filters={"currency": currency, "selling": 1, "enabled": 1}, pluck="name", limit=0
	)
	if not allowed:
		return
	visible = {r.name for r in customers or []}
	by_code = {item.name: item for item in items}
	prices = frappe.get_list(
		"Item Price",
		filters={
			"price_list": ["in", allowed],
			"item_code": ["in", list(by_code)],
			"currency": currency,
			"selling": 1,
			"batch_no": ["is", "not set"],
			"packing_unit": 0,
			"valid_from": ["<=", today()],
		},
		fields=fields,
		order_by="valid_from desc, modified desc, name",
		limit_page_length=20000,
	)
	seen = set()
	for price in prices:
		item = by_code[price.item_code]
		key = (item.name, price.price_list, price.customer or "", price.uom)
		if (
			key in seen
			or not price.uom
			or (price.valid_upto and getdate(price.valid_upto) < getdate())
			or (price.customer and price.customer not in visible)
			or not price.price_list_rate
			or price.price_list_rate <= 0
		):
			continue
		seen.add(key)
		item.setdefault("prices", []).append(
			dict(
				name=price.name,
				uom=price.uom,
				list=price.price_list,
				customer=price.customer or "",
				rate=format(Decimal(str(price.price_list_rate)), "f"),
				start=str(price.valid_from),
				end=str(price.valid_upto or ""),
				default=price.price_list == default,
			)
		)
		if price.uom == item.stock_uom and price.price_list == default and not price.customer:
			item["reference"] = price.price_list_rate


def _validate_lines(lines):
	if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
		frappe.throw(_("Invalid items"))
	for row in lines:
		if (
			not isinstance(row, dict)
			or not isinstance(row.get("code"), str)
			or not row["code"]
			or not isinstance(row.get("unit"), str)
			or not row["unit"]
			or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,6})?", str(row.get("qty")))
			or float(row["qty"]) <= 0
		):
			frappe.throw(_("Invalid quantity"))


@frappe.whitelist(methods=["POST"])
def save_draft(
	actor: str, operation: str, company: str, customer: str, currency: str, date: str, lines: list
):
	_authorize()
	if actor != frappe.session.user:
		raise frappe.PermissionError
	_validate_lines(lines)
	frappe.has_permission(INVOICE, "create", throw=True)
	company_doc = _company(company)
	payload = [company, customer, currency, date, lines]
	key, digest, previous = _check_receipt(
		actor, operation, INVOICE, payload, company=company, sale_draft=True
	)
	if previous:
		return previous
	if company_doc.default_currency != currency or not date or getdate(date) > getdate(today()):
		frappe.throw(_("Check the posting date and currency"))
	party = frappe.get_doc("Customer", customer)
	party.check_permission("read")
	if party.disabled or party.default_currency not in (None, "", currency):
		frappe.throw(_("Check the customer and currency"))
	codes = {row["code"] for row in lines}
	allowed = frappe.get_list(
		"Item",
		filters={"name": ["in", list(codes)], "disabled": 0, "is_sales_item": 1, "has_variants": 0},
		fields=["name", "stock_uom"],
		limit_page_length=len(codes),
	)
	if {item.name for item in allowed} != codes:
		raise frappe.PermissionError

	units = {item.name: item.stock_uom for item in allowed}
	if any(units[row["code"]] != row["unit"] for row in lines):
		frappe.throw(_("Stock unit changed. Review this draft."))

	_reserve(key, digest)
	doc = frappe.new_doc(INVOICE)
	doc.update(
		{
			"company": company,
			"customer": customer,
			"currency": currency,
			"posting_date": date,
			"set_posting_time": 1,
			"items": [{"item_code": row["code"], "qty": float(row["qty"])} for row in lines],
		}
	)
	doc.set_missing_values()
	doc.insert()
	doc.check_permission("read")
	frappe.db.set_value(RECEIPT, key, "invoice_id", doc.name)
	return {"name": doc.name, "operation": operation}


def _operation_key(actor, operation):
	if not isinstance(operation, str):
		frappe.throw(_("Invalid request ID"))
	try:
		operation_id = UUID(operation)
	except ValueError:
		frappe.throw(_("Invalid request ID"))
	return hashlib.sha256(f"{actor}:{operation_id}".encode()).hexdigest()


def original_posting(actor, original, doctype, company):
	if actor != frappe.session.user:
		raise frappe.PermissionError
	row = frappe.db.get_value(
		RECEIPT,
		_operation_key(actor, original),
		["company", "action", "voucher_type", "invoice_id"],
		as_dict=True,
	)
	if (
		not row
		or row.action != "post"
		or row.company != company
		or row.voucher_type != doctype
		or not row.invoice_id
	):
		frappe.throw(_("لا يوجد ترحيل مطابق لهذه العملية في حسابك."))
	return row.invoice_id


def finish_posting(key, doctype, name, operation, company, action="post"):
	frappe.db.set_value(
		RECEIPT, key, {"company": company, "invoice_id": name, "voucher_type": doctype, "action": action}
	)
	return {"name": name, "operation": operation}


def _check_receipt(actor, operation, doctype, payload, *, company=None, sale_draft=False):
	check_profile()
	if actor != frappe.session.user:
		raise frappe.PermissionError
	key = _operation_key(actor, operation)
	digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
	previous = frappe.db.get_value(
		RECEIPT, key, ["payload_hash", "invoice_id", "voucher_type", "action"], as_dict=True
	)
	if previous:
		if digest != previous.payload_hash or previous.voucher_type not in (None, "", doctype):
			frappe.throw(_("Conflicting request"))
		doc = frappe.get_doc(doctype, previous.invoice_id)
		doc.check_permission("read")
		ack = {"name": doc.name, "operation": operation}
		if previous.action in ("post", "reverse") and doc.docstatus == 0 and doc.meta.is_submittable:
			ack["waiting"] = True
		return key, digest, ack

	# Re-check the current operator policy for queued work from an older
	# download. Confirming an already accepted receipt above writes nothing.
	if isinstance(payload, dict):
		company = payload.get("company")
	if not isinstance(company, str) or not company:
		raise frappe.PermissionError
	if not sale_draft and frappe.db.get_value(
		"Local Operator Policy", {"user": actor, "company": company}, "sales_only"
	):
		frappe.throw(_("ملف المبيعات يسمح بحفظ مسودات البيع فقط. راجع المسؤول."), frappe.PermissionError)

	# A queued request for review may not silently become a direct post when
	# the workflow is removed or edited before reconnection.
	if getattr(frappe.local, "request", None) and (stamp := frappe.get_request_header("X-ERPNext-Workflow")):
		from erpnext.accounts.local_approval import policy

		if stamp != policy(doctype):
			frappe.throw(_("تغيّر مسار الموافقة. حدّث البيانات وراجع المستند."))
	return key, digest, None


def _reserve(key, digest):
	# Reserve the unique key before touching the invoice. Both writes use one request transaction.
	# A concurrent duplicate rolls back and can safely replay with the same operation ID.
	receipt = frappe.get_doc({"doctype": RECEIPT, "name": key, "payload_hash": digest})
	receipt.db_insert()


def _collection_snapshot(company):
	cash = frappe.get_list(
		"Account",
		filters={"company": company, "account_type": "Cash", "is_group": 0, "disabled": 0},
		fields=["name", "account_currency"],
		order_by="name",
		limit_page_length=100,
	)
	due = (
		frappe.get_list(
			INVOICE,
			filters={
				"company": company,
				"docstatus": 1,
				"is_return": 0,
				"outstanding_amount": [">", 0],
				"party_account_currency": ["in", list({a.account_currency for a in cash})],
			},
			fields=[
				"name",
				"customer",
				"customer_name",
				"debit_to",
				"posting_date",
				"due_date",
				"outstanding_amount",
				"party_account_currency",
				"currency",
			],
			order_by="due_date asc, name",
			limit_page_length=501,
		)
		if cash
		else []
	)
	return {
		"cash": cash,
		"due": [r for r in due[:500] if r.party_account_currency == r.currency],
		"limited": len(due) > 500,
	}


@frappe.whitelist(methods=["POST"])
def save_collection(
	actor: str,
	operation: str,
	company: str,
	customer: str,
	currency: str,
	date: str,
	against: str,
	amount: str,
	account: str,
	outstanding: str,
):
	"""Capture one provisional cash receipt, never submit or infer an exchange rate."""
	return _receive(
		actor, operation, company, customer, currency, date, against, amount, account, outstanding
	)


@frappe.whitelist(methods=["POST"])
def post_collection(
	actor: str,
	operation: str,
	company: str,
	customer: str,
	currency: str,
	date: str,
	against: str,
	amount: str,
	account: str,
	outstanding: str,
	control: str,
	source: str = "",
):
	return _receive(
		actor,
		operation,
		company,
		customer,
		currency,
		date,
		against,
		amount,
		account,
		outstanding,
		post=True,
		control=control,
		source=source,
	)


def _receive(
	actor,
	operation,
	company,
	customer,
	currency,
	date,
	against,
	amount,
	account,
	outstanding,
	*,
	post=False,
	control="",
	source="",
):
	from frappe.model.workflow import get_workflow_name

	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	_authorize()
	if actor != frappe.session.user or not _can_collect():
		raise frappe.PermissionError
	comp = _company(company)
	payload = [PAYMENT, company, customer, currency, date, against, amount, account, outstanding]
	if post:
		frappe.has_permission("GL Entry", throw=True)
		payload = ["post", control, source, *payload]
	key, digest, previous = _check_receipt(actor, operation, PAYMENT, payload, company=company)
	if previous:
		return previous
	if any(not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", x) for x in (amount, outstanding)):
		frappe.throw(_("Invalid amount"))
	if post:
		if bool(source) == bool(against) or comp.default_currency != currency:
			frappe.throw(_("راجع سند القبض في النظام."))
		if source:
			against = original_posting(actor, source, INVOICE, company)
		frappe.get_doc("Account", control).check_permission("read")
	value = Decimal(amount)
	doc = frappe.get_doc(INVOICE, against, for_update=True)
	doc.check_permission("read")
	cash = frappe.get_doc("Account", account)
	cash.check_permission("read")
	party = frappe.get_doc("Customer", customer)
	party.check_permission("read")
	if (
		(
			post
			and (doc.debit_to != control or party.disabled or cash.freeze_account == "Yes" or comp.is_group)
		)
		or doc.docstatus != 1
		or doc.is_return
		or doc.company != company
		or cash.company != company
		or cash.is_group
		or cash.disabled
		or cash.account_type != "Cash"
		or doc.customer != customer
		or not date
		or not getdate(doc.posting_date) <= getdate(date) <= getdate(today())
		or not doc.party_account_currency == doc.currency == cash.account_currency == currency
		or not Decimal(str(doc.outstanding_amount)) == Decimal(outstanding) >= value > 0
	):
		frappe.throw(_("Review the invoice balance, date and cash account"))
	_reserve(key, digest)
	pe = get_payment_entry(
		INVOICE, against, bank_account=account, party_amount=float(value), reference_date=date
	)
	if (
		pe.payment_type != "Receive"
		or pe.paid_to != account
		or pe.deductions
		or len(pe.references) != 1
		or pe.references[0].reference_name != against
		or pe.paid_from_account_currency != currency
		or pe.paid_to_account_currency != currency
	):
		frappe.throw(_("Review the payment terms in ERPNext"))
	pe.posting_date = date
	pe.bank_account = None
	pe.mode_of_payment = None
	pe.insert()
	if (
		Decimal(str(pe.paid_amount)) != value
		or Decimal(str(pe.received_amount)) != value
		or Decimal(str(pe.references[0].allocated_amount)) != value
		or pe.difference_amount
		or pe.unallocated_amount
	):
		frappe.throw(_("Review the payment terms in ERPNext"))
	pe.check_permission("read")
	if post:
		if pe.paid_from != control or pe.paid_to != account or getdate(pe.posting_date) != getdate(date):
			frappe.throw(_("راجع سند القبض في النظام."))
		if get_workflow_name(PAYMENT, pe):
			from erpnext.accounts.local_approval import hold

			return hold(pe, key, operation, company)
		pe.check_permission("submit")
		pe.submit()
		_verify_collection(pe, doc, Decimal(outstanding) - value, value)
		return finish_posting(key, PAYMENT, pe.name, operation, company)
	frappe.db.set_value(RECEIPT, key, "invoice_id", pe.name)
	return {"name": pe.name, "operation": operation}


def _verify_collection(pe, invoice, balance, value):
	from collections import defaultdict

	# Read all GL rows for this authorized voucher only. Report filters could hide extra rows.
	rows = frappe.get_all(
		"GL Entry",
		filters={"voucher_type": PAYMENT, "voucher_no": pe.name, "is_cancelled": 0},
		fields=["company", "account", "account_currency", "debit", "credit", "party_type", "party"],
	)
	expected = (
		{(pe.paid_to, "", ""): value, (invoice.debit_to, "Customer", invoice.customer): -value}
		if value
		else {}
	)
	net = defaultdict(Decimal)
	for r in rows:
		if r.company != invoice.company or r.account_currency != invoice.currency:
			frappe.throw(_("راجع سند القبض في النظام."))
		net[(r.account, r.party_type or "", r.party or "")] += Decimal(str(r.debit)) - Decimal(str(r.credit))
	invoice.reload()
	if (
		(value and len(rows) != 2)
		or {k: v for k, v in net.items() if v} != expected
		or Decimal(str(invoice.outstanding_amount)) != balance
	):
		frappe.throw(_("قيود السند لا تطابق المبلغ والحسابات المحلية."))


@frappe.whitelist(methods=["POST"])
def reverse_collection(actor: str, operation: str, company: str, date: str, original: str):
	"""Reverse only a matching receipt submitted from this user's local work profile."""
	from frappe.model.workflow import get_workflow_name

	check_profile()
	_profile_access()
	if actor != frappe.session.user:
		raise frappe.PermissionError
	_company(company)
	frappe.has_permission(PAYMENT, "cancel", throw=True)
	key, digest, previous = _check_receipt(
		actor, operation, PAYMENT, ["reverse", company, date, original], company=company
	)
	if previous:
		return previous
	name = original_posting(actor, original, PAYMENT, company)
	pe = frappe.get_doc(PAYMENT, name, for_update=True)
	pe.check_permission("read")
	pe.check_permission("cancel")
	if (
		pe.company != company
		or pe.owner != actor
		or pe.party_type != "Customer"
		or len(pe.references) != 1
		or pe.references[0].reference_doctype != INVOICE
		or pe.docstatus != 1
		or pe.payment_type != "Receive"
		or get_workflow_name(PAYMENT, pe)
		or not date
		or not getdate(pe.posting_date) <= getdate(date) <= getdate(today())
	):
		frappe.throw(_("راجع سند القبض في النظام."))
	from erpnext.accounts.services.gl_validator import validate_accounting_period
	from erpnext.accounts.utils import is_immutable_ledger_enabled

	invoice = frappe.get_doc(INVOICE, pe.references[0].reference_name, for_update=True)
	invoice.check_permission("read")
	frappe.get_doc("Customer", pe.party).check_permission("read")
	for account in [pe.paid_to, pe.paid_from]:
		frappe.get_doc("Account", account).check_permission("read")
	if (
		invoice.docstatus != 1
		or invoice.customer != pe.party
		or invoice.debit_to != pe.paid_from
		or invoice.currency != _company(company).default_currency
	):
		frappe.throw(_("راجع سند القبض في النظام."))
	if is_immutable_ledger_enabled():
		validate_accounting_period(
			[frappe._dict(company=company, voucher_type=PAYMENT, posting_date=getdate())]
		)
	balance = Decimal(str(invoice.outstanding_amount)) + Decimal(str(pe.received_amount))
	_reserve(key, digest)
	pe.cancel()
	_verify_collection(pe, invoice, balance, Decimal(0))
	return finish_posting(key, PAYMENT, name, operation, company, action="reverse")
