# License: GNU General Public License v3. See license.txt
"""One view across separate native party accounts. No postings bypass voucher validation."""

from decimal import Decimal

import frappe
from frappe import _
from frappe.query_builder.functions import Sum
from frappe.utils import flt, getdate, today

from erpnext.accounts.doctype.branch_exchange_rate.branch_exchange_rate import check_branch
from erpnext.accounts.page.exchange_calculator.exchange_calculator import _positive, calculate
from erpnext.accounts.party import get_party_account_currency
from erpnext.accounts.utils import get_currency_precision

TYPES = {"Customer": "Sales Invoice", "Supplier": "Purchase Invoice"}


@frappe.whitelist()
def profile(company: str, party_type: str, party: str):
	if party_type not in TYPES:
		raise frappe.PermissionError
	org = frappe.get_doc("Company", company)
	org.check_permission("read")
	frappe.get_doc(party_type, party).check_permission("read")
	frappe.has_permission("GL Entry", "read", throw=True)
	filters = {"company": company, "party_type": party_type}
	primary = party
	members = {party}
	if frappe.has_permission("Party Currency Link", "read"):
		parent = frappe.get_list(
			"Party Currency Link",
			filters={**filters, "linked_party": party},
			pluck="primary_party",
			limit=1,
		)
		if parent:
			primary = parent[0]
		links = frappe.get_list(
			"Party Currency Link",
			filters={**filters, "primary_party": primary},
			pluck="linked_party",
			limit=0,
		)
		members.update([primary, *links])
	visible = frappe.get_list(party_type, filters={"name": ["in", list(members)]}, pluck="name", limit=0)
	if set(visible) != members:
		raise frappe.PermissionError
	gl = frappe.qb.DocType("GL Entry")
	rows = (
		frappe.get_query(gl, fields=[gl.party, gl.account_currency], ignore_permissions=False)
		.where(gl.company == company)
		.where(gl.is_cancelled == 0)
		.where(gl.posting_date <= getdate())
		.where(gl.party_type == party_type)
		.where(gl.party.isin(visible))
		.where(gl.finance_book.isnull() | gl.finance_book.isin(["", org.default_finance_book or ""]))
		.select(Sum(gl.debit_in_account_currency) - Sum(gl.credit_in_account_currency))
		.groupby(gl.party, gl.account_currency)
	).run()
	precision = get_currency_precision()
	balances = [
		dict(party=name, currency=currency, balance=round(amount, precision))
		for name, currency, amount in rows
	]
	doc_type = TYPES[party_type]
	open_invoices = []
	if frappe.has_permission(doc_type, "read"):
		open_invoices = frappe.get_list(
			doc_type,
			filters={
				"company": company,
				"docstatus": 1,
				"is_return": 0,
				"outstanding_amount": [">", 0],
				party_type.lower(): ["in", visible],
			},
			fields=["name", party_type.lower(), "outstanding_amount", "party_account_currency", "due_date"],
			order_by="due_date asc,name asc",
			limit=51,
		)
	return {
		"primary": primary,
		"members": visible,
		"balances": balances,
		"invoices": open_invoices[:50],
		"more": len(open_invoices) > 50,
	}


def _rate(source, base, side, company, center, posting_date=None):
	if source == base:
		return Decimal(1), None
	quote = calculate(source, base, "1", side, posting_date or today(), company=company, cost_center=center)
	if quote.get("stale") or quote["source"] == "missing":
		frappe.throw(_("سعر الصرف مفقود أو قديم. راجع سعر اليوم قبل التسوية."))
	rate = Decimal(quote["rate"])
	rate = round(1 / rate if quote["inverse"] else rate, 9)
	if rate <= 0 or rate == 1:
		frappe.throw(_("لا يمكن تثبيت هذا السعر في قيد متعدد العملات. استخدم سندًا بعد مراجعة السعر."))
	return rate, quote["record"]


@frappe.whitelist(methods=["POST"])
def prepare(
	company: str,
	party_type: str,
	party: str,
	invoice: str,
	allocation: str,
	lines: list,
	cost_center: str = "",
	posting_date: str = "",
):
	"""Prepare an unsaved, editable journal with rates approved on the posting date."""
	frappe.has_permission("Journal Entry", "create", throw=True)
	day = getdate(posting_date or today())
	if not day or day > getdate():
		frappe.throw(_("راجع تاريخ التسوية."))
	if party_type not in TYPES or not 1 <= len(lines) <= 6:
		frappe.throw(_("اختر نوع الطرف وأدخل من دفعة إلى ست دفعات."))
	doc = frappe.get_doc(TYPES[party_type], invoice)
	doc.check_permission("read")
	org = frappe.get_doc("Company", company)
	org.check_permission("read")
	if cost_center:
		check_branch(company, cost_center)
	frappe.get_doc(party_type, party).check_permission("read")
	if (
		doc.company != company
		or doc.get(party_type.lower()) != party
		or doc.docstatus != 1
		or doc.is_return
		or doc.posting_date > day
	):
		frappe.throw(_("اختر فاتورة معتمدة للطرف والشركة المحددين."))
	base = org.default_currency
	currency = doc.party_account_currency
	sale = party_type == "Customer"
	control = doc.debit_to if sale else doc.credit_to
	frappe.get_doc("Account", control).check_permission("read")
	if get_party_account_currency(party_type, party, company) != currency:
		frappe.throw(_("راجع عملة حساب الطرف."))
	amount = _positive(allocation)
	if amount > Decimal(str(doc.outstanding_amount)):
		frappe.throw(_("المبلغ أكبر من المتبقي على الفاتورة."))
	names = set()
	for line in lines:
		if (
			not isinstance(line, dict)
			or not isinstance(line.get("account"), str)
			or not isinstance(line.get("amount"), str)
			or line["account"] in names
		):
			frappe.throw(_("اختر حسابًا مختلفًا لكل دفعة وأدخل المبلغ."))
		names.add(line["account"])
	accounts = frappe.get_list(
		"Account",
		filters={
			"company": company,
			"disabled": 0,
			"is_group": 0,
			"account_type": ["in", ["Cash", "Bank"]],
			"name": ["in", list(names)],
		},
		fields=["name", "account_currency"],
	)
	codes = {r.name: r.account_currency for r in accounts}
	if set(codes) != names:
		raise frappe.PermissionError
	rates = {}
	for code in {*codes.values(), currency}:
		side = "for_buying" if sale else "for_selling"
		rates[code] = _rate(code, base, side, company, cost_center, day.isoformat())
	precision = frappe.get_precision("Journal Entry Account", "debit", base)

	def value(number, rate):
		return Decimal(str(flt(float(number) * float(rate), precision)))

	def row(account, code, number, rate, debit, **kwargs):
		if (
			number
			!= round(number, frappe.get_precision("Journal Entry Account", "debit_in_account_currency", code))
			or value(number, rate) <= 0
			or Decimal(str(float(number))) != number
		):
			frappe.throw(_("تحقّق من دقة المبلغ وسعر الصرف."))
		return dict(
			account=account,
			account_currency=code,
			exchange_rate=float(rate),
			debit_in_account_currency=float(number) if debit else 0,
			credit_in_account_currency=0 if debit else float(number),
			debit=float(value(number, rate)) if debit else 0,
			credit=0 if debit else float(value(number, rate)),
			**kwargs,
		)

	total = Decimal(0)
	entries = []
	for line in lines:
		code = codes[line["account"]]
		rate = rates[code][0]
		number = _positive(line["amount"])
		total += value(number, rate)
		entries.append(row(line["account"], code, number, rate, sale))
	target = value(amount, rates[currency][0])
	if total != target:
		frappe.throw(
			_("مجموع الدفعات {0} والمطلوب {1} بعملة الشركة. راجع الدفعات وأسعار الصرف.").format(total, target)
		)
	original = Decimal(1) if currency == base else Decimal(str(doc.conversion_rate))
	entries.append(
		row(
			control,
			currency,
			amount,
			original,
			not sale,
			party_type=party_type,
			party=party,
			reference_type=doc.doctype,
			reference_name=invoice,
		)
	)
	gain = (total - value(amount, original)) * (1 if sale else -1)
	if gain:
		account = (
			org.exchange_gain_account if gain > 0 else org.exchange_loss_account
		) or org.exchange_gain_loss_account
		if not account:
			frappe.throw(_("حدّد حساب فروق الصرف في الشركة أولًا."))
		ledger = frappe.get_doc("Account", account)
		ledger.check_permission("read")
		if (
			ledger.company != company
			or ledger.disabled
			or ledger.is_group
			or ledger.account_currency != base
			or ledger.root_type not in ("Income", "Expense")
		):
			frappe.throw(_("راجع حساب فروق الصرف وعملته."))
		entries.append(
			row(account, base, abs(gain), Decimal(1), gain < 0, cost_center=cost_center or org.cost_center)
		)
	quotes = sorted({record for _, record in rates.values() if record})
	return dict(
		company=company,
		posting_date=day.isoformat(),
		base=base,
		total=total,
		gain=gain,
		accounts=entries,
		quotes=quotes,
		rates={
			code: {"rate": format(value, "f"), "quote": name or ""} for code, (value, name) in rates.items()
		},
		cost_center=cost_center or org.cost_center,
	)
