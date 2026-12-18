# License: GNU General Public License v3. See license.txt
"""Permitted foreign control accounts and indicative branch prices for offline credit invoices."""

import re
from decimal import Decimal, localcontext

import frappe
from frappe import _
from frappe.utils import add_days, getdate, today

from erpnext.accounts import default_accounts
from erpnext.accounts.local_balances import RECENT_LIMIT, _can_read, _ledger
from erpnext.accounts.page.exchange_calculator.exchange_calculator import CURRENCIES
from erpnext.accounts.utils import get_currency_precision
from erpnext.selling import local_sales


def _currencies(base):
	if not _can_read("Currency", ["enabled"]):
		return []
	return frappe.get_list(
		"Currency",
		filters={"enabled": 1, "name": ["in", sorted(CURRENCIES - {base})]},
		pluck="name",
		order_by="name",
		limit=0,
	)


def validate(company, currency, account_currency, total, lines, fx):
	"""An explicit rate converts one transaction unit to the company's currency."""
	base = company.default_currency
	if fx is None:
		if base != currency or account_currency != currency:
			frappe.throw(_("أدخل سعر الصرف وراجع عملة حساب الطرف."))
		return Decimal(1)
	if (
		not isinstance(fx, dict)
		or set(fx) != {"rate", "base_total", "base_currency", "account_currency"}
		or fx["base_currency"] != base
		or currency not in _currencies(base)
		or account_currency not in (base, currency)
		or fx["account_currency"] != account_currency
		or not isinstance(fx["rate"], str)
		or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9})?", fx["rate"])
		or not isinstance(fx["base_total"], str)
		or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", fx["base_total"])
	):
		frappe.throw(_("راجع سعر الصرف وعملة الفاتورة وحساب الطرف."))
	precision = get_currency_precision()
	rate = Decimal(fx["rate"])
	with localcontext() as context:
		context.prec = 64
		if (
			not 0 <= precision <= 6
			or rate <= 0
			or Decimal(str(float(rate))) != rate
			or total * rate != Decimal(fx["base_total"])
		):
			frappe.throw(_("لا يطابق الإجمالي بعملة الشركة سعر الصرف المدخل."))
		for row in lines:
			value = Decimal(row["qty"]) * Decimal(row["rate"])
			if value != round(value, precision) or value * rate != round(value * rate, precision):
				frappe.throw(_("تتجاوز قيمة الصنف دقة العملة بعد التحويل. راجع السعر والكمية."))
	return rate


def _quotes(company, currencies, day):
	fields = ["cost_center", "date", "from_currency", "to_currency", "buying_rate", "selling_rate"]
	if not _can_read("Branch Exchange Rate", fields) or not _can_read(
		"Cost Center", ["company", "disabled", "is_group"]
	):
		return []
	centers = frappe.get_list(
		"Cost Center", filters={"company": company.name, "is_group": 0, "disabled": 0}, pluck="name", limit=0
	)
	if not centers:
		return []
	settings = frappe.get_cached_doc("Accounts Settings")
	cutoff = None if settings.allow_stale else add_days(getdate(day), -settings.stale_days)
	latest = {}
	for row in frappe.get_list(
		"Branch Exchange Rate",
		filters={
			"company": company.name,
			"docstatus": 1,
			"cost_center": ["in", centers],
			"date": ["<=", day],
		},
		fields=["name", *fields],
		order_by="date desc, name",
		limit=0,
	):
		pair = {row.from_currency, row.to_currency}
		if company.default_currency not in pair or not pair.intersection(currencies):
			continue
		key = (row.cost_center, *sorted(pair))
		if key in latest:
			continue
		for side in ("buying_rate", "selling_rate"):
			row[side] = format(Decimal(str(row[side])).normalize(), "f")
		row.stale = bool(cutoff and getdate(row.date) <= cutoff)
		latest[key] = row
	return list(latest.values())


def _read_mapping(doctype):
	# Table fields are not in get_permitted_fields(), which only lists columns.
	meta = frappe.get_meta(doctype)
	return (
		frappe.has_permission(doctype, "read")
		and meta.get_field("accounts").permlevel in meta.get_permlevel_access("read")
		and "account" in frappe.get_meta("Party Account").get_permitted_fieldnames(parenttype=doctype)
	)


def _configured(doctype, names, company):
	# Party Account is a child table. Only use rows of readable parent documents.
	if not names:
		return {}
	return {
		row.parent: row.account
		for row in frappe.get_all(
			"Party Account",
			filters={"company": company, "parenttype": doctype, "parent": ["in", list(names)]},
			fields=["parent", "account"],
		)
	}


def _parties(company, doctype, accounts):
	sale = doctype == "Customer"
	parent = doctype + " Group"
	group_field = frappe.scrub(parent)
	fields = [group_field, "disabled"]
	if (
		not _can_read(doctype, fields)
		or not _read_mapping(doctype)
		or not frappe.has_permission("Sales Invoice" if sale else "Purchase Invoice", "create")
	):
		return []
	parties = frappe.get_list(
		doctype,
		filters={"disabled": 0},
		fields=["name", group_field],
		order_by="modified desc, name",
		limit=1000,
	)
	if not parties:
		return []
	names = [r.name for r in parties]
	configured = _configured(doctype, names, company.name)
	groups = {r[group_field] for r in parties if r[group_field] and not configured.get(r.name)}
	visible = set()
	if groups and _read_mapping(parent):
		visible = set(frappe.get_list(parent, filters={"name": ["in", list(groups)]}, pluck="name", limit=0))
	group_accounts = _configured(parent, visible, company.name)
	default = company.get_default_account(default_accounts.RECEIVABLE if sale else default_accounts.PAYABLE)

	# Match the existing-ledger currency rule in find_party_account. If several
	# historical controls would be possible, defer the transaction to Desk.
	history = {}
	for row in frappe.get_list(
		"GL Entry",
		filters={
			"company": company.name,
			"docstatus": 1,
			"is_cancelled": 0,
			"party_type": doctype,
			"party": ["in", names],
		},
		fields=["party", "account", "account_currency"],
		group_by="party,account,account_currency",
		order_by="party",
		limit=0,
	):
		history.setdefault(row.party, set()).add((row.account, row.account_currency))
	allow_base = frappe.db.get_single_value(
		"Accounts Settings", "allow_multi_currency_invoices_against_single_party_account"
	)
	result = []
	for party in parties:
		group = party[group_field]
		if group and group not in visible and not configured.get(party.name):
			continue
		control = configured.get(party.name) or group_accounts.get(group) or default
		previous = history.get(party.name)
		if (
			previous
			and control in accounts
			and any(c != accounts[control].account_currency for _, c in previous)
		):
			if len(previous) != 1:
				continue
			control = next(iter(previous))[0]
		account = accounts.get(control)
		if account and account.account_type == ("Receivable" if sale else "Payable"):
			mapping = dict(name=party.name, account=account.name, currency=account.account_currency)
			if account.account_currency == company.default_currency and not previous and not allow_base:
				mapping["can_fx"] = False
			result.append(mapping)
	return result


def snapshot(company):
	org = local_sales._company(company)
	precision = get_currency_precision()
	if (
		org.is_group
		or not 0 <= precision <= 6
		or not _can_read(
			"Account",
			["account_type", "account_currency", "is_group", "disabled", "freeze_account", "balance_must_be"],
		)
		or not _can_read(
			"GL Entry",
			[
				"party",
				"party_type",
				"account",
				"account_currency",
				"debit_in_account_currency",
				"credit_in_account_currency",
				"posting_date",
				"is_cancelled",
				"finance_book",
				"voucher_type",
				"voucher_no",
			],
		)
	):
		return None
	currencies = _currencies(org.default_currency)
	if not currencies:
		return None
	day = today()
	accounts = frappe.get_list(
		"Account",
		filters={
			"company": company,
			"disabled": 0,
			"is_group": 0,
			"account_type": ["in", ["Receivable", "Payable"]],
			"account_currency": ["in", [org.default_currency, *currencies]],
		},
		fields=["name", "account_type", "account_currency", "freeze_account", "balance_must_be"],
		order_by="name",
		limit=0,
	)
	by_name = {a.name: a for a in accounts if a.freeze_account != "Yes"}
	foreign = [a for a in by_name.values() if a.account_currency != org.default_currency]
	recent = _ledger(org, foreign, day, precision) if foreign else []
	return {
		"recent": recent[:RECENT_LIMIT],
		"recent_limited": len(recent) > RECENT_LIMIT,
		"currencies": currencies,
		"accounts": foreign,
		"customers": _parties(org, "Customer", by_name),
		"suppliers": _parties(org, "Supplier", by_name),
		"quotes": _quotes(org, currencies, day),
	}
