# License: GNU General Public License v3. See license.txt
"""Account reconciliation evidence. Only standard vouchers may change balances."""

import hashlib
import json
import re
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate, now_datetime

from erpnext.accounts.page.my_money.my_money import _balances
from erpnext.accounts.utils import get_currency_precision


class CashboxClose(Document):
	def validate(self):
		company = frappe.get_doc("Company", self.company)
		company.check_permission("read")
		account = frappe.get_doc("Account", self.account)
		account.check_permission("read")
		frappe.has_permission("GL Entry", "read", throw=True)
		if (
			company.is_group
			or account.company != company.name
			or account.is_group
			or account.disabled
			or account.account_type not in ("Cash", "Bank")
		):
			frappe.throw(_("اختر حسابًا نقديًا أو بنكيًا نشطًا للشركة."))
		if not self.posting_date or getdate(self.posting_date) > getdate():
			frappe.throw(_("أدخل تاريخ اليوم أو تاريخًا سابقًا للجرد."))
		self.shift_name = " ".join((self.shift_name or "").split())
		if not self.shift_name:
			frappe.throw(_("أدخل اسم الوردية."))
		self.currency = account.account_currency or company.default_currency
		raw = str(self.count_input if self.count_input is not None else "").strip().replace("٫", ".")
		if not re.fullmatch(r"-?\d{1,12}(?:\.\d{1,6})?", raw):
			frappe.throw(_("أدخل الرصيد الفعلي دون فواصل الآلاف."))
		actual = Decimal(raw)
		precision = get_currency_precision()
		if actual != round(actual, precision) or (actual < 0 and account.account_type == "Cash"):
			frappe.throw(_("تحقّق من إشارة المبلغ وعدد المنازل العشرية."))
		balances = _balances(company, getdate(self.posting_date), [self.account], require_complete=True)
		expected = Decimal(str(balances.get(self.account, 0)))
		for field, value in (
			("expected_amount", expected),
			("counted_amount", actual),
			("difference", actual - expected),
		):
			if Decimal(str(float(value))) != value:
				frappe.throw(_("يتجاوز المبلغ دقة النظام."))
			self.set(field, float(value))

		self.received_at = None
		if self.handover_to:
			user = frappe.get_doc("User", self.handover_to)
			user.check_permission("read")
			if (
				account.account_type != "Cash"
				or not user.enabled
				or user.user_type != "System User"
				or self.handover_to == frappe.session.user
				and self.docstatus == 0
			):
				frappe.throw(_("اختر موظفًا آخر لاستلام الصندوق النقدي."))
		self.close_key = None
		self.approved_at = self.approved_by = None
		self.counted_by = frappe.session.user

	def before_submit(self):
		previous = self.get_doc_before_save()
		if not previous or previous.docstatus != 0:
			frappe.throw(_("احفظ مسودة الجرد وراجع الفرق قبل الاعتماد."))
		for field in (
			"company",
			"account",
			"currency",
			"shift_name",
			"handover_to",
			"posting_date",
			"expected_amount",
			"counted_amount",
		):
			if previous.get(field) != self.get(field) and str(previous.get(field)) != str(self.get(field)):
				frappe.throw(_("تغيّرت بيانات الجرد أو الرصيد. احفظ المسودة مجددًا وراجع الفرق قبل الاعتماد."))
		if self.difference and not (self.notes or "").strip():
			frappe.throw(_("وضّح سبب الفرق قبل اعتماد الجرد."))
		key = json.dumps([self.company, self.account, str(self.posting_date), self.shift_name.casefold()])
		self.close_key = hashlib.sha256(key.encode()).hexdigest()
		if frappe.db.exists(self.doctype, {"close_key": self.close_key}):
			frappe.throw(_("سبق اعتماد جرد هذا الحساب لهذه الوردية في التاريخ نفسه."))
		self.counted_by = previous.counted_by
		self.approved_by = frappe.session.user
		self.approved_at = now_datetime()

	def on_cancel(self):
		if self.get_doc_before_save().received_at:
			frappe.throw(_("لا يمكن إلغاء جرد تسلّمه موظف آخر."))
		self.db_set("close_key", None)


@frappe.whitelist(methods=["POST"])
def accept_handover(name: str, amount: str):
	"""Only the designated cashier may acknowledge a reviewed, submitted count."""
	doc = frappe.get_doc("Cashbox Close", name, for_update=True)
	doc.check_permission("read")
	doc.check_permission("write")
	frappe.get_doc("Company", doc.company).check_permission("read")
	frappe.get_doc("Account", doc.account).check_permission("read")
	if doc.docstatus != 1 or doc.handover_to != frappe.session.user or doc.counted_by == frappe.session.user:
		raise frappe.PermissionError
	value = amount.strip().replace("٫", ".")
	if not re.fullmatch(r"\d{1,15}(?:\.\d{1,6})?", value) or Decimal(value) != Decimal(
		str(doc.counted_amount)
	):
		frappe.throw(_("المبلغ لا يطابق الجرد. راجع مسؤول الوردية قبل الاستلام."))
	if not doc.received_at:
		# Acknowledge only the timestamp on the locked count. The next cashier
		# has write permission but may not submit or revise the manager's close.
		doc.db_set("received_at", now_datetime(), notify=True)
	return str(doc.received_at)
