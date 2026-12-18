# License: GNU General Public License v3. See license.txt
"""Settle a customer or supplier invoice at the approved rates cached by the cashier."""

import re
from collections import defaultdict
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import add_days, getdate, today

from erpnext.accounts import local_journal
from erpnext.accounts.local_balances import RECENT_LIMIT, _can_read, _ledger
from erpnext.accounts.page.exchange_calculator.exchange_calculator import CURRENCIES
from erpnext.accounts.page.party_balances.party_balances import TYPES, prepare
from erpnext.accounts.utils import get_currency_precision
from erpnext.selling import local_sales

JOURNAL = local_journal.JOURNAL
SIDES = {"collection": "Customer", "payment": "Supplier"}


def _round_even(precision):
	method = frappe.get_system_settings("rounding_method") or "Banker's Rounding (legacy)"
	return method == "Banker's Rounding" or (not precision and method != "Commercial Rounding")


def _rates(base, fx, day):
	"""Match the Desk calculator's direct, reverse and stale-price precedence in bulk."""
	result = []
	settings = frappe.get_cached_doc("Accounts Settings")

	def append(row, code, side, price, inverse, center=""):
		price = Decimal(str(price or 0))
		if price <= 0:
			return
		rate = round(1 / price if inverse else price, 9)
		if rate <= 0 or rate == 1:
			return
		result.append(
			dict(
				currency=code,
				kind=side,
				center=center,
				quote=row["name"],
				date=str(row["date"]),
				expires=None
				if settings.allow_stale
				else str(add_days(getdate(row["date"]), settings.stale_days)),
				rate=format(rate.normalize(), "f"),
			)
		)

	for row in fx["quotes"]:
		if row["stale"]:
			continue
		inverse = row["from_currency"] == base
		code = row["to_currency"] if inverse else row["from_currency"]
		for side in SIDES:
			use_buying = (side == "collection") != inverse
			append(
				row,
				code,
				side,
				row["buying_rate" if use_buying else "selling_rate"],
				inverse,
				row["cost_center"],
			)

	fields = ["from_currency", "to_currency", "date", "exchange_rate", "for_buying", "for_selling"]
	if not _can_read("Currency Exchange", fields):
		return result
	cutoff = None if settings.allow_stale else add_days(getdate(day), -settings.stale_days)
	currencies = [base, *fx["currencies"]]
	rows = frappe.get_list(
		"Currency Exchange",
		filters={
			"date": ["<=", day],
			"from_currency": ["in", currencies],
			"to_currency": ["in", currencies],
		},
		fields=["name", *fields],
		order_by="date desc, for_selling asc, for_buying asc, name desc",
		limit=0,
	)
	latest = {}
	for row in rows:
		if cutoff and getdate(row.date) <= cutoff:
			continue
		if base not in {row.from_currency, row.to_currency} or row.from_currency == row.to_currency:
			continue
		inverse = row.from_currency == base
		code = row.to_currency if inverse else row.from_currency
		for side in SIDES:
			use_buying = (side == "collection") != inverse
			if row["for_buying" if use_buying else "for_selling"]:
				latest.setdefault((code, side, inverse), row)
	for code in fx["currencies"]:
		for side in SIDES:
			direct = latest.get((code, side, False))
			if row := direct or latest.get((code, side, True)):
				append(row, code, side, row.exchange_rate, not direct)
	return result


def _invoices(company, party_type, day):
	doctype = TYPES[party_type]
	party = party_type.lower()
	fields = [
		party,
		"posting_date",
		"due_date",
		"outstanding_amount",
		"conversion_rate",
		"currency",
		"party_account_currency",
		"debit_to" if party_type == "Customer" else "credit_to",
	]
	if not _can_read(doctype, fields) or not _can_read(party_type, ["disabled"]):
		return [], False
	rows = frappe.get_list(
		doctype,
		filters={
			"company": company,
			"docstatus": 1,
			"is_return": 0,
			"posting_date": ["<=", day],
			"outstanding_amount": [">", 0],
		},
		fields=["name", *fields],
		order_by="due_date,name",
		limit=501,
	)
	if not rows:
		return [], False
	visible = set(
		frappe.get_list(
			party_type,
			filters={"name": ["in", [r[party] for r in rows]], "disabled": 0},
			pluck="name",
			limit=0,
		)
	)
	for row in rows:
		for key in ("conversion_rate", "outstanding_amount"):
			row[key] = format(Decimal(str(row[key] or 0)), "f")
	return [r for r in rows[:500] if r[party] in visible], len(rows) > 500


def snapshot(company, fx):
	"""Only collect permitted cash accounts and invoices for a ledger-enabled profile."""
	if not fx or not frappe.has_permission(JOURNAL, "create") or not frappe.has_permission(JOURNAL, "read"):
		return None
	org = local_sales._company(company)
	base = org.default_currency
	if base not in CURRENCIES:
		return None
	day = today()
	precision = get_currency_precision()
	rates = _rates(base, fx, day)
	accounts = frappe.get_list(
		"Account",
		filters={
			"company": company,
			"is_group": 0,
			"disabled": 0,
			"account_type": ["in", ["Cash", "Bank"]],
			"account_currency": ["in", fx["currencies"]],
		},
		fields=["name", "account_currency", "account_type", "balance_must_be", "freeze_account"],
		order_by="name",
		limit=0,
	)
	accounts = [a for a in accounts if a.freeze_account != "Yes"]
	recent = _ledger(org, accounts, day, precision) if accounts else []
	invoices = []
	limited = False
	for party_type in TYPES:
		rows, more = _invoices(company, party_type, day)
		invoices.extend(rows)
		limited = limited or more
	gain = org.exchange_gain_account or org.exchange_gain_loss_account
	loss = org.exchange_loss_account or org.exchange_gain_loss_account
	allowed = frappe.get_list(
		"Account",
		filters={
			"name": ["in", [gain or "", loss or ""]],
			"company": company,
			"is_group": 0,
			"disabled": 0,
			"root_type": ["in", ["Income", "Expense"]],
			"account_currency": base,
		},
		pluck="name",
	)
	return dict(
		rates=rates,
		accounts=accounts,
		recent=recent[:RECENT_LIMIT],
		recent_limited=len(recent) > RECENT_LIMIT,
		invoices=invoices,
		limited=limited,
		gain=gain if gain in allowed else "",
		loss=loss if loss in allowed else "",
		round_even=_round_even(precision),
	)


def _number(value, scale=6):
	if (
		not isinstance(value, str)
		or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1," + str(scale) + r"})?", value)
		or Decimal(value) <= 0
	):
		frappe.throw(_("راجع المبلغ وسعر الصرف."))
	return Decimal(value)


def _validate(data):
	party_type = SIDES.get(data.kind) if isinstance(data.kind, str) else None
	if not party_type:
		frappe.throw(_("اختر قبضًا من عميل أو دفعًا لمورّد."))
	text = {
		"actor",
		"company",
		"date",
		"currency",
		"kind",
		"operation",
		"control",
		"amount",
		"outstanding",
		party_type.lower(),
	}
	if (
		set(data) != text | {"against", "source", "settlement"}
		or any(not isinstance(data[k], str) or not data[k].strip() or len(data[k]) > 255 for k in text)
		or not all(isinstance(data[k], str) and len(data[k]) <= 140 for k in ("against", "source"))
		or bool(data.against) == bool(data.source)
	):
		frappe.throw(_("راجع الفاتورة والطرف وبيانات التسوية."))
	s = data.settlement
	quote = {"currency", "rate", "quote", "value"}
	if (
		not isinstance(s, dict)
		or set(s)
		!= quote | {"payments", "original_rate", "total", "center", "gain_account", "precision", "round_even"}
		or not isinstance(s["center"], str)
		or len(s["center"]) > 140
		or not isinstance(s["payments"], list)
		or not 1 <= len(s["payments"]) <= 6
		or not isinstance(s["gain_account"], str)
		or not isinstance(s["precision"], int)
		or isinstance(s["precision"], bool)
		or not 0 <= s["precision"] <= 6
	):
		frappe.throw(_("راجع بيانات التسوية والفرع."))
	for line in s["payments"]:
		if (
			not isinstance(line, dict)
			or set(line) != quote | {"account", "amount"}
			or not isinstance(line["account"], str)
		):
			frappe.throw(_("اختر صندوقًا أو حسابًا بنكيًا لكل دفعة."))
		_number(line["amount"])
	_number(data.amount)
	_number(data.outstanding)
	return party_type


def _compare(data, expected):
	"""An approved quote, invoice valuation, account or rounding change requires review."""
	s = data.settlement
	precision = get_currency_precision()
	payments = s["payments"]
	rows = expected["accounts"]
	party = rows[len(payments)]
	gain_account = rows[-1]["account"] if expected["gain"] else ""
	if (
		data.currency != expected["base"]
		or data.currency not in CURRENCIES
		or s["precision"] != precision
		or s["round_even"] is not _round_even(precision)
		or _number(s["total"]) != expected["total"]
		or gain_account != s["gain_account"]
		or party["account"] != data.control
		or _number(s["original_rate"], 9) != Decimal(str(party["exchange_rate"]))
	):
		frappe.throw(_("تغيّر إجمالي التسوية أو حساب الطرف أو فرق الصرف. راجع العملية."))
	for pick, row in zip([*payments, s], rows[: len(payments) + 1], strict=True):
		code = row["account_currency"]
		approved = expected["rates"][code]
		if (
			pick["currency"] != code
			or pick["quote"] != approved["quote"]
			or _number(pick["rate"], 9) != Decimal(approved["rate"])
			or _number(pick["value"]) != Decimal(str(row["debit"] or row["credit"]))
		):
			frappe.throw(_("تغيّر سعر الصرف أو قيمة الدفعة. راجع التسوية."))


def _verify(doc, invoice, data, expected):
	if (
		doc.docstatus != 1
		or doc.company != data.company
		or getdate(doc.posting_date) != getdate(data.date)
		or len(doc.accounts) != len(expected["accounts"])
	):
		frappe.throw(_("راجِع القيد وتاريخ التسوية."))
	balances = {}
	foreign = {}
	for line in expected["accounts"]:
		key = (line["account"], line.get("party_type", ""), line.get("party", ""))
		balances[key] = Decimal(str(line["debit"])) - Decimal(str(line["credit"]))
		foreign[key] = Decimal(str(line["debit_in_account_currency"])) - Decimal(
			str(line["credit_in_account_currency"])
		)
	local_journal._check_ledger(doc, balances)
	actual = defaultdict(Decimal)
	for row in frappe.get_all(
		"GL Entry",
		filters={"voucher_type": JOURNAL, "voucher_no": doc.name, "is_cancelled": 0},
		fields=["account", "party", "party_type", "debit_in_account_currency", "credit_in_account_currency"],
	):
		actual[(row.account, row.party_type or "", row.party or "")] += Decimal(
			str(row.debit_in_account_currency)
		) - Decimal(str(row.credit_in_account_currency))
	if dict(actual) != foreign:
		frappe.throw(_("لم تتطابق الدفعات بعملة الحساب مع القيد."))
	entries = frappe.get_all(
		"Payment Ledger Entry",
		filters={"voucher_type": JOURNAL, "voucher_no": doc.name, "delinked": 0},
		fields=[
			"against_voucher_type",
			"against_voucher_no",
			"amount_in_account_currency",
			"account",
			"party",
		],
	)
	invoice.reload()
	if (
		not entries
		or any(
			r.against_voucher_type != invoice.doctype
			or r.against_voucher_no != invoice.name
			or r.account != data.control
			or r.party != data[SIDES[data.kind].lower()]
			for r in entries
		)
		or sum(Decimal(str(r.amount_in_account_currency)) for r in entries) != -Decimal(data.amount)
		or Decimal(str(invoice.outstanding_amount)) != Decimal(data.outstanding) - Decimal(data.amount)
	):
		frappe.throw(_("لم يتطابق رصيد الفاتورة بعد التسوية."))


@frappe.whitelist(methods=["POST"])
def post(payload: dict):
	"""Lock the invoice and replay the operator's confirmed allocation through a native Journal Entry."""
	data = frappe._dict(payload)
	party_type = _validate(data)
	org = local_journal._authorize(data.actor, data.company, "create")
	key, digest, previous = local_sales._check_receipt(data.actor, data.operation, JOURNAL, payload)
	if previous:
		return previous
	day = local_journal._date(data.date)
	doctype = TYPES[party_type]
	name = data.against or local_sales.original_posting(data.actor, data.source, doctype, data.company)
	invoice = frappe.get_doc(doctype, name, for_update=True)
	invoice.check_permission("read")
	if (
		org.is_group
		or invoice.company != org.name
		or invoice.docstatus != 1
		or Decimal(str(invoice.outstanding_amount)) != Decimal(data.outstanding)
	):
		frappe.throw(_("تغيّر رصيد الفاتورة. زامن البيانات وراجع الدفعة."))
	s = data.settlement
	result = prepare(
		company=data.company,
		party_type=party_type,
		party=data[party_type.lower()],
		invoice=name,
		allocation=data.amount,
		lines=s["payments"],
		cost_center=s["center"],
		posting_date=data.date,
	)
	_compare(data, result)
	account_names = {r["account"] for r in result["accounts"]}
	visible = frappe.get_list(
		"Account",
		filters={"name": ["in", list(account_names)], "company": data.company, "is_group": 0, "disabled": 0},
		fields=["name", "freeze_account"],
		limit=0,
	)
	if {r.name for r in visible if r.freeze_account != "Yes"} != account_names:
		frappe.throw(_("تغيّر حساب أو جُمّد. راجع حسابات التسوية."))
	local_sales._reserve(key, digest)
	doc = frappe.get_doc(
		dict(
			doctype=JOURNAL,
			company=org.name,
			posting_date=day,
			multi_currency=1,
			voucher_type=JOURNAL,
			accounts=result["accounts"],
		)
	).insert()
	doc.check_permission("read")
	if get_workflow_name(JOURNAL, doc):
		from erpnext.accounts.local_approval import hold

		return hold(doc, key, data.operation, org.name)
	doc.check_permission("submit")
	doc.submit()
	doc.reload()
	_verify(doc, invoice, data, result)
	return local_sales.finish_posting(key, JOURNAL, doc.name, data.operation, org.name)
