# License: GNU General Public License v3. See license.txt
"""Offline physical cash counts. Native Cashbox Close remains the only approval path."""

import re
from datetime import date
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import getdate, today

from erpnext.accounts.local_balances import _amount, _can_read
from erpnext.accounts.page.my_money.my_money import _balances
from erpnext.accounts.utils import get_currency_precision
from erpnext.selling import local_sales

CLOSE = "Cashbox Close"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
FIELDS = {
	"task",
	"operation",
	"actor",
	"company",
	"account",
	"currency",
	"date",
	"shift",
	"counted",
	"expected",
	"notes",
	"depends",
}


def _readable():
	return (
		_can_read(
			CLOSE, ["account", "shift_name", "posting_date", "currency", "counted_amount", "expected_amount"]
		)
		and _can_read("Account", ["account_type", "account_currency", "disabled"])
		and _can_read(
			"GL Entry",
			[
				"account",
				"posting_date",
				"debit_in_account_currency",
				"credit_in_account_currency",
				"finance_book",
				"is_cancelled",
			],
		)
	)


def snapshot(company):
	"""Include cash accounts in their own currencies, even when the local journal is base-only."""
	if not _readable() or not frappe.has_permission(CLOSE, "create"):
		return None
	org = local_sales._company(company)
	precision = get_currency_precision()
	if org.is_group or not 0 <= precision <= 6:
		return None
	accounts = frappe.get_list(
		"Account",
		filters={"company": company, "account_type": "Cash", "is_group": 0, "disabled": 0},
		fields=["name", "account_currency"],
		order_by="name",
		limit=0,
	)
	if not accounts:
		return None
	day = today()
	names = [r.name for r in accounts]
	# Never expose or attest a balance calculated from partial GL permissions.
	try:
		balances = _balances(org, getdate(day), names, require_complete=True)
	except frappe.PermissionError:
		return None
	for r in accounts:
		r.account_currency = r.account_currency or org.default_currency
		r.balance = _amount(str(balances.get(r.name, 0)), precision)
	shifts = frappe.get_list(
		CLOSE,
		filters={"company": company, "account": ["in", names], "posting_date": day, "docstatus": ["<", 2]},
		fields=["name", "account", "shift_name", "docstatus"],
		order_by="name",
		limit=0,
	)
	return {"accounts": accounts, "as_of": day, "precision": precision, "shifts": shifts}


def _validate(b):
	if b.get("actor") != frappe.session.user or frappe.session.user == "Guest":
		raise frappe.PermissionError
	if (
		set(b) != FIELDS
		or b.get("task") != "cash_count"
		or not all(
			isinstance(b[k], str) and 0 < len(b[k]) <= 140 and b[k].strip() == b[k]
			for k in FIELDS - {"notes", "depends"}
		)
		or not UUID.fullmatch(b["operation"])
		or not isinstance(b["depends"], list)
		or len(b["depends"]) > 5000
		or not all(isinstance(op, str) and UUID.fullmatch(op) for op in b["depends"])
		or len(set(b["depends"])) != len(b["depends"])
		or b["operation"] in b["depends"]
		or not isinstance(b["notes"], str)
		or len(b["notes"]) > 500
		or re.search(r"[<>\x00]", b["notes"] + b["shift"])
		or " ".join(b["shift"].split()) != b["shift"]
	):
		frappe.throw(_("تحقّق من بيانات جرد الصندوق والوردية."))
	try:
		day = date.fromisoformat(b["date"])
	except ValueError:
		day = None
	if not day or day.isoformat() != b["date"] or day > getdate():
		frappe.throw(_("راجع تاريخ الجرد."))
	precision = get_currency_precision()
	if (
		not 0 <= precision <= 6
		or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", b["counted"])
		or not re.fullmatch(r"-?[0-9]{1,21}(?:\.[0-9]{1,6})?", b["expected"])
	):
		frappe.throw(_("أدخل المبلغ الفعلي دون فواصل الآلاف."))
	counted, expected = Decimal(b["counted"]), Decimal(b["expected"])
	if counted != round(counted, precision) or expected != round(expected, precision):
		frappe.throw(_("راجع عدد المنازل العشرية للمبلغ."))
	if counted != expected and not b["notes"].strip():
		frappe.throw(_("وضّح سبب الفرق قبل إرسال الجرد للمراجعة."))
	return day, counted, expected


@frappe.whitelist(methods=["POST"])
def record(payload: dict):
	day, counted, expected = _validate(payload)
	if not _readable():
		raise frappe.PermissionError
	org = local_sales._company(payload["company"])
	operation = payload["operation"]
	key, digest, previous = local_sales._check_receipt(payload["actor"], operation, CLOSE, payload)
	if previous:
		return previous
	frappe.has_permission(CLOSE, "create", throw=True)
	account = frappe.get_doc("Account", payload["account"], for_update=True)
	account.check_permission("read")
	if (
		org.is_group
		or account.company != org.name
		or account.is_group
		or account.disabled
		or account.account_type != "Cash"
		or (account.account_currency or org.default_currency) != payload["currency"]
	):
		frappe.throw(_("راجع الصندوق والشركة وعملة الحساب."))
	if set(local_sales._confirmed(org.name, payload["depends"])) != set(payload["depends"]):
		frappe.throw(_("زامن حركات الصندوق المرتبطة بالجرد أولًا."))
	# Serialize offline counts for this account, including drafts from other devices.
	# Only disclose the conflict, never another cashier's count.
	if frappe.db.get_value(
		CLOSE,
		{
			"company": org.name,
			"account": account.name,
			"posting_date": day,
			"shift_name": payload["shift"],
			"docstatus": ["<", 2],
		},
		for_update=True,
	):
		frappe.throw(_("يوجد جرد لهذا الصندوق والوردية في التاريخ نفسه. راجعه في النظام."))
	balances = _balances(org, day, [account.name], require_complete=True)
	if Decimal(str(balances.get(account.name, 0))) != expected:
		frappe.throw(_("تغيّر رصيد الصندوق منذ الجرد. راجع الحركات وسجّل جردًا جديدًا."))
	local_sales._reserve(key, digest)
	doc = frappe.get_doc(
		{
			"doctype": CLOSE,
			"company": org.name,
			"account": account.name,
			"posting_date": day,
			"count_input": payload["counted"],
			"shift_name": payload["shift"],
			"notes": payload["notes"],
		}
	).insert()
	doc.check_permission("read")
	if (
		doc.docstatus != 0
		or doc.currency != payload["currency"]
		or doc.counted_by != payload["actor"]
		or Decimal(str(doc.counted_amount)) != counted
		or Decimal(str(doc.expected_amount)) != expected
		or Decimal(str(doc.difference)) != counted - expected
	):
		frappe.throw(_("تغيّرت بيانات الجرد. راجع الصندوق والمبالغ قبل إعادة المحاولة."))
	return local_sales.finish_posting(key, CLOSE, doc.name, operation, org.name, action="cash_count")
