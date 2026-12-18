# License: GNU General Public License v3. See license.txt
"""Match cached invoice adjustments to permitted ERPNext templates and native totals."""

import re
from collections import defaultdict
from decimal import ROUND_HALF_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, localcontext

import frappe
from frappe import _

from erpnext.accounts.local_balances import _can_read
from erpnext.accounts.services.taxes import get_taxes_and_charges
from erpnext.accounts.utils import get_currency_precision

TEMPLATES = {"sale": "Sales Taxes and Charges Template", "purchase": "Purchase Taxes and Charges Template"}


def _settings():
	method = frappe.get_system_settings("rounding_method")
	return {
		"precision": get_currency_precision(),
		"rounding": {"Commercial Rounding": "commercial", "Banker's Rounding": "even"}.get(method, "legacy"),
		"row_wise": bool(frappe.get_single_value("Accounts Settings", "round_row_wise_tax")),
	}


def _templates(company, kind, name=None):
	"""Only additive, exclusive taxes on the discounted net amount can be predicted here."""
	parent = TEMPLATES[kind]
	child = parent.removesuffix(" Template")
	fields = ["charge_type", "account_head", "included_in_print_rate", "rate"]
	if kind == "purchase":
		fields.extend(["category", "add_deduct_tax"])
	meta = frappe.get_meta(parent)
	if (
		not _can_read(parent, ["company", "disabled", "title", "is_default"])
		or meta.get_field("taxes").permlevel not in meta.get_permlevel_access("read")
		or not set(fields).issubset(frappe.get_meta(child).get_permitted_fieldnames(parenttype=parent))
		or not _can_read("Account", ["account_currency", "disabled", "is_group", "freeze_account"])
	):
		return []
	filters = {"company": company.name, "disabled": 0}
	if name:
		filters["name"] = name
	masters = frappe.get_list(
		parent,
		filters=filters,
		fields=["name", "title", "is_default"],
		order_by="is_default desc, title, name",
		limit=0,
	)
	if not masters:
		return []
	# Child tables have no independent permissions. Scope the single child query
	# to the readable templates and separately validate permitted tax accounts.
	grouped = defaultdict(list)
	rows = frappe.get_all(
		child,
		filters={"parenttype": parent, "parent": ["in", [r.name for r in masters]], "parentfield": "taxes"},
		fields=["parent", *fields],
		order_by="parent, idx",
		limit=0,
	)
	if not rows:
		return []
	accounts = {
		r.name
		for r in frappe.get_list(
			"Account",
			filters={
				"name": ["in", list({r.account_head for r in rows})],
				"company": company.name,
				"account_currency": company.default_currency,
				"is_group": 0,
				"disabled": 0,
			},
			fields=["name", "freeze_account"],
			limit=0,
		)
		if r.freeze_account != "Yes"
	}
	for r in rows:
		grouped[r.parent].append(r)

	result = []
	for master in masters:
		taxes = grouped[master.name]
		if not taxes or any(
			r.charge_type != "On Net Total"
			or r.included_in_print_rate
			or r.account_head not in accounts
			or not r.rate
			or r.rate < 0
			or (kind == "purchase" and (r.category != "Total" or r.add_deduct_tax != "Add"))
			or Decimal(str(r.rate)).normalize().as_tuple().exponent < -6
			for r in taxes
		):
			continue
		result.append(
			{
				"name": master.name,
				"title": master.title,
				"default": bool(master.is_default),
				"rows": [
					{"account": r.account_head, "rate": format(Decimal(str(r.rate)).normalize(), "f")}
					for r in taxes
				],
			}
		)
	return result


def snapshot(company):
	org = frappe.get_doc("Company", company)
	org.check_permission("read")
	return {
		**_settings(),
		"sale": _templates(org, "sale") if frappe.has_permission("Sales Invoice", "create") else [],
		"purchase": _templates(org, "purchase")
		if frappe.has_permission("Purchase Invoice", "create")
		else [],
	}


def _invalid():
	frappe.throw(_("راجع قيمة الخصم وقالب الضريبة وإجمالي الفاتورة."))


def validate(company, kind, lines, total, adjustment, rate):
	if adjustment is None:
		return
	settings = _settings()
	if (
		not isinstance(adjustment, dict)
		or set(adjustment) != {"template", "rows", "discount", "subtotal", *settings}
		or any(type(adjustment[k]) is not type(v) or adjustment[k] != v for k, v in settings.items())
		or not isinstance(adjustment["template"], str)
		or not all(
			isinstance(adjustment[k], str) and re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", adjustment[k])
			for k in ("discount", "subtotal")
		)
	):
		_invalid()
	template = adjustment["template"]
	if template:
		visible = _templates(company, kind, template)
		if len(visible) != 1 or visible[0]["rows"] != adjustment["rows"]:
			frappe.throw(_("تغيّر قالب الضريبة أو لم يعد متاحًا. زامن البيانات وراجع الفاتورة."))
	elif adjustment["rows"] != [] or not Decimal(adjustment["discount"]):
		_invalid()
	if sum(Decimal(l["qty"]) * Decimal(l["rate"]) for l in lines) != Decimal(adjustment["subtotal"]):
		_invalid()
	if amounts(lines, adjustment, rate).total != total:
		_invalid()


def amounts(lines, adjustment, rate=Decimal(1)):
	"""Project an invoice or its selected return quantities, before native recalculation."""
	gross = [Decimal(l["qty"]) * Decimal(l["rate"]) for l in lines]
	subtotal = sum(gross)
	if not adjustment:
		return frappe._dict(net=gross, taxes=[], discount=Decimal(0), total=subtotal)
	precision = adjustment["precision"]
	quantum = Decimal(1).scaleb(-precision)
	rounding = adjustment["rounding"]
	method = (
		ROUND_HALF_EVEN if rounding == "even" or (rounding == "legacy" and precision == 0) else ROUND_HALF_UP
	)

	def rounded(value):
		# Frappe's legacy method rounds negative half-cent residuals toward zero.
		if rounding == "legacy" and precision and value < 0:
			return value.quantize(quantum, rounding=ROUND_HALF_DOWN)
		return value.quantize(quantum, rounding=method)

	with localcontext() as context:
		context.prec = 64
		original = Decimal(adjustment["subtotal"])
		discount = Decimal(adjustment["discount"])
		if not 0 < subtotal <= original or discount >= original or rounded(discount) != discount:
			_invalid()
		if subtotal != original:
			# A partial return gets the same discount per unit. Never silently
			# shift a fraction of a currency unit to another credit note.
			discount = discount * subtotal / original
			if rounded(discount) != discount:
				frappe.throw(_("لا يمكن تقسيم خصم الفاتورة على هذه الكمية بدقة. راجع الكمية المرتجعة."))

		net = []
		allocated = Decimal(0)
		gross_so_far = Decimal(0)
		for value in gross:
			gross_so_far += value
			target = gross_so_far * (subtotal - discount) / subtotal
			line = rounded(value * (subtotal - discount) / subtotal)
			line += rounded(target - allocated - line)
			if line <= 0 or rounded(value) != value or rounded(line * rate) != line * rate:
				_invalid()
			net.append(line)
			allocated += line
		taxes = []
		for row in adjustment["rows"]:
			factor = Decimal(row["rate"]) / 100
			tax = (
				sum(rounded(n * factor) for n in net)
				if adjustment["row_wise"]
				else rounded(allocated * factor)
			)
			if rounded(tax * rate) != tax * rate:
				_invalid()
			taxes.append(tax)
		return frappe._dict(net=net, discount=discount, taxes=taxes, total=allocated + sum(taxes))


def apply(doc, kind, adjustment):
	if not adjustment:
		return
	doc.disable_rounded_total = 1
	doc.apply_discount_on = "Net Total"
	doc.discount_amount = float(adjustment["discount"])
	if template := adjustment["template"]:
		doc.taxes_and_charges = template
		doc.set("taxes", get_taxes_and_charges(TEMPLATES[kind], template))


def verify(doc, adjustment, projection):
	"""Verify the actual template and all amounts, including item override taxes."""
	sign = -1 if doc.is_return else 1
	rate = Decimal(str(doc.conversion_rate))
	rows = adjustment["rows"] if adjustment else []
	if (
		Decimal(str(doc.discount_amount or 0)) != sign * projection.discount
		or (projection.discount and doc.apply_discount_on != "Net Total")
		or (adjustment and (doc.taxes_and_charges or "") != adjustment["template"])
		or len(doc.taxes) != len(rows)
	):
		_invalid()
	for native, row, value in zip(doc.taxes, rows, projection.taxes, strict=True):
		if (
			native.account_head != row["account"]
			or native.charge_type != "On Net Total"
			or native.included_in_print_rate
			or Decimal(str(native.rate)) != Decimal(row["rate"])
			or Decimal(str(native.tax_amount_after_discount_amount)) != sign * value
			or Decimal(str(native.base_tax_amount_after_discount_amount)) != sign * value * rate
			or (
				doc.doctype == "Purchase Invoice"
				and (native.category != "Total" or native.add_deduct_tax != "Add")
			)
		):
			_invalid()
