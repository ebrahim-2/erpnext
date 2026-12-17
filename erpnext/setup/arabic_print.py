# Copyright (c) 2026, ERPNext contributors
# License: GNU General Public License v3. See license.txt

import base64
import re
from copy import copy
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path

import frappe
from frappe import _
from frappe.utils import cint, escape_html

RIAL_SYMBOLS = {"YER": "ر.ي.ق", "YRN": "ر.ي.ج"}
RIALS = {"YER": "ريال يمني قديم", "YRN": "ريال يمني جديد"}


def setup_rials():
	"""Keep ledger keys and rates untouched. YRN is a private, local code."""
	if not frappe.db.exists("Currency", "YRN"):
		frappe.get_doc(
			{
				"doctype": "Currency",
				"currency_name": "YRN",
				"symbol": RIAL_SYMBOLS["YRN"],
				"enabled": 1,
				"fraction": "Fils",
				"fraction_units": 100,
				"smallest_currency_fraction_value": 0.01,
			}
		).insert()

	for code, symbol in RIAL_SYMBOLS.items():
		if frappe.db.exists("Currency", code):
			doc = frappe.get_doc("Currency", code)
			if doc.symbol != symbol:
				doc.symbol = symbol
				doc.save()


def company_logo(company):
	if not isinstance(company, str) or not company:
		return
	logo = frappe.db.get_value("Company", company, "company_logo", cache=True)
	# Branding is public. Do not embed arbitrary remote URLs or private attachments.
	if logo and re.fullmatch(r"/(?:files|assets)/[\w ./()%+-]+", logo) and ".." not in logo:
		return logo


def system_logo():
	if frappe.is_setup_complete():
		return company_logo(frappe.db.get_single_value("Global Defaults", "branding_company"))


def website_brand(context):
	if logo := system_logo():
		context.favicon = context.splash_image = context.app_logo = logo
		if frappe.request and frappe.request.path.rstrip("/") == "/login":
			context.logo = logo


def browser_print_css():
	# Browser print previews load local assets without sending font data on each Desk boot.
	return _font_css(False) + frappe.render_template("templates/arabic_print.css", {})


def arabic_print_fonts():
	return _font_css()


@lru_cache(maxsize=2)
def _font_css(embed=True):
	rules = []
	for weight in (400, 700):
		for prefix in ("latin-", ""):
			path = Path(frappe.get_app_path("erpnext", "public", "fonts", "ibm-plex-sans-arabic"))
			file = f"{prefix}{weight}.woff2"
			url = f"/assets/erpnext/fonts/ibm-plex-sans-arabic/{file}"
			if embed:
				url = "data:font/woff2;base64," + base64.b64encode((path / file).read_bytes()).decode()
			rules.append(
				f'@font-face{{font-family:"IBM Plex Sans Arabic";font-weight:{weight};' f"src:url({url});}}"
			)
	return "\n".join(rules)


def amount_words(doc, field):
	"""Format the same amount selected by the transaction, without editing stored text."""
	base = field == "base_in_words"
	prefix = "base_" if base else ""
	currency = doc.get("company_currency" if base else "currency")
	if field == "total_amount_in_words":
		amount, currency = doc.total_amount, doc.total_amount_currency
	elif doc.doctype == "Payment Entry":
		received = doc.payment_type == "Receive"
		amount = doc.get(prefix + ("received_amount" if received else "paid_amount"))
		if not base:
			currency = doc.paid_to_account_currency if received else doc.paid_from_account_currency
	else:
		amount = doc.get(prefix + "grand_total")
		rounded = doc.get(prefix + "rounded_total")
		if (
			rounded is not None
			and hasattr(doc, "is_rounded_total_disabled")
			and not doc.is_rounded_total_disabled()
		):
			amount = rounded
	if amount is None or not currency:
		return
	return print_money_words(amount, currency)


def print_money_words(amount, currency):
	from num2words import num2words

	if currency not in RIALS or frappe.local.lang != "ar":
		return frappe.utils.money_in_words(abs(amount), currency)
	value = abs(Decimal(str(amount))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
	whole = int(value)
	fils = int((value - whole) * 100)
	words = num2words(whole, lang="ar").replace(" و ", " و")
	unit = RIALS[currency]
	adjective = "قديم" if currency == "YER" else "جديد"
	# The header distinguishes old and new rials. Both have 100 fils.
	if whole == 1:
		words = unit + " واحد"
	elif whole == 2:
		words = f"ريالان يمنيان {adjective}ان"
	elif 3 <= whole % 100 <= 10:
		words += f" ريالات يمنية {adjective}ة"
	elif whole % 100 == 0:
		words += " " + unit
	else:
		words += f" ريالًا يمنيًا {adjective}ًا"
	if fils:
		words += " و" + num2words(fils, lang="ar").replace(" و ", " و") + " فلسًا"
	return f"{words} فقط لا غير"


def print_document_words(doc, field="in_words"):
	if frappe.local.lang == "ar" and doc.get(field):
		return amount_words(doc, field) or doc.get(field)
	return doc.get(field) or ""


def localize_heading(field):
	# Only translate fixed headings. A customer's name can itself match a label.
	html = field.get("html", "")
	labels = (
		"Billed To",
		"Bill From",
		"Bill To",
		"Company",
		"Delivery Note",
		"Party Name",
		"Purchase Order",
		"Quotation",
		"Request for Quotation",
		"Sales Order",
		"Supplier",
		"Credit Note",
		"Debit Note",
		"POS Invoice",
		"Sales Invoice",
		"Purchase Invoice",
	)
	for label in labels:
		pattern = r"(^|>)(\s*)" + label + r"(?=\s*:?\s*(?:<|$))"
		if not re.search(pattern, html) and not ("if doc.is_return" in html and f'"{label}"' in html):
			continue
		field["_html"] = re.sub(
			pattern,
			lambda match: match[0].replace(label, escape_html(_(label))),
			field["_html"],
			count=1,
		)


def localize_layout(doc, layout):
	values = print_values(doc)
	for section in layout.get("sections", []):
		for column in section.get("columns", []):
			for field in column.get("fields", []):
				if field.get("_hidden"):
					continue
				name = field.get("fieldname")
				if name in values:
					field["_value"] = escape_html(values[name]).replace("\n", "<br>")
				if name in ("paid_from_account_type", "paid_to_account_type") and doc.get(name):
					field["_value"] = escape_html(_(doc.get(name)))
				if (
					name == "name"
					and field.get("label") == doc.doctype
					and doc.doctype in ("Sales Invoice", "Purchase Invoice")
				):
					field["label"] = "رقم الفاتورة"
				if field.get("_html"):
					localize_heading(field)
				for cell in field.get("table_columns") or []:
					if cell.get("fieldname") == "idx" and cell.get("label") == "No":
						cell["label"] = "#"
					if cell.get("fieldname") == "item_code" and cell.get("label") == "Code":
						cell["label"] = "رمز الصنف"


def print_values(doc):
	"""Translate generated fields for this print only. Leave custom notes and stored records intact."""
	values = {}
	for field in ("in_words", "base_in_words", "total_amount_in_words"):
		if doc.get(field) and (words := amount_words(doc, field)):
			values[field] = words
	if doc.doctype == "Payment Entry" and doc.get("remarks") and not doc.custom_remarks:
		payment = copy(doc)
		payment.set_remarks()
		values["remarks"] = payment.remarks
	return values


def presentation(
	doc=None, layout=None, filters=None, letterhead=None, no_letterhead=None, legacy_format=None
):
	if frappe.local.lang != "ar" or legacy_format in ("Arabic Payment Voucher", "Arabic Sales Invoice"):
		return
	if legacy_format in ("Cheque Printing Format", "IRS 1099 Form") or legacy_format in (
		"POS Invoice",
		"Return POS Invoice",
	):
		# Preprinted forms and receipt rolls have fixed dimensions.
		return {
			"font_css": arabic_print_fonts(),
			"css": '.print-format, .print-format * {font-family:"IBM Plex Sans Arabic",sans-serif !important;}',
		}
	if doc and layout:
		localize_layout(doc, layout)
	source = doc or filters or {}
	company = source.get("company")
	if isinstance(company, list):
		company = company[0] if len(company) == 1 else None
	if not isinstance(company, str):
		company = None
	currency = (
		source.get("presentation_currency") or source.get("currency") or source.get("total_amount_currency")
	)
	if doc and doc.doctype == "Payment Entry":
		currency = (
			doc.paid_to_account_currency if doc.payment_type == "Receive" else doc.paid_from_account_currency
		)
	if not doc and not currency and company:
		currency = frappe.db.get_value("Company", company, "default_currency")
	brand = company if not letterhead and not cint(no_letterhead) else None
	header = frappe.render_template(
		"templates/arabic_print_header.html",
		{
			"company": brand,
			"logo": company_logo(brand),
			"currency": RIALS.get(currency) if isinstance(currency, str) else None,
			"title": _(doc.doctype) if doc and not doc.get("is_return") else None,
		},
	)
	return {
		"header": header,
		"field_values": print_values(doc) if doc and legacy_format else {},
		"font_css": arabic_print_fonts(),
		"css": frappe.render_template("templates/arabic_print.css", {}),
	}
