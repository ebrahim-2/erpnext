# License: GNU General Public License v3. See license.txt

import hashlib
import json
from collections import defaultdict
from decimal import Decimal
from math import isfinite
from unicodedata import normalize

import frappe
from frappe import _
from frappe.model import get_permitted_fields
from frappe.model.document import Document
from frappe.utils import flt, get_datetime, getdate

from erpnext.accounts.party import get_party_account

RECORD = "Remittance Record"
PAYMENT = "Payment Entry"
JOURNAL = "Journal Entry"
CLOSED = {"ملغاة", "مرفوضة", "مرتجعة"}
DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def _read(doctype, name):
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	return doc


def _normalized(value):
	return " ".join(normalize("NFKC", value).translate(DIGITS).casefold().split())


def _account(company, name, currency):
	doc = _read("Account", name)
	if doc.disabled or doc.is_group or doc.company != company or doc.account_currency != currency:
		frappe.throw(_("تحقّق من الشركة وعملة الحساب وصلاحيته."))
	return doc


class RemittanceRecord(Document):
	def validate(self):
		_read("Company", self.company)
		self.network = (self.network or "").strip()
		self.reference_no = (self.reference_no or "").strip()
		if not self.network or not self.reference_no:
			frappe.throw(_("أدخل اسم الشبكة ورقم الحوالة."))
		key = json.dumps([self.company, _normalized(self.network), _normalized(self.reference_no)])
		self.reference_key = hashlib.sha256(key.encode()).hexdigest()
		self.check_unique("reference_key")
		self.validate_status()
		for field in ("sent_amount", "received_amount", "fee"):
			amount = flt(self.get(field), self.precision(field))
			if not isfinite(amount) or amount < 0:
				frappe.throw(_("تحقّق من المبالغ والعمولة."))
			self.set(field, amount)
		if not self.sent_amount:
			frappe.throw(_("أدخل مبلغ الإرسال."))
		if self.status == "تم الاستلام" and not self.received_amount:
			frappe.throw(_("أدخل المبلغ المستلم."))
		if self.received_amount and not self.received_currency:
			frappe.throw(_("اختر عملة الاستلام."))
		if self.fee and not self.fee_currency:
			frappe.throw(_("اختر عملة العمولة."))
		if self.proof:
			if not self.proof.startswith("/private/files/") or not frappe.db.exists(
				"File", {"file_url": self.proof, "is_private": 1}
			):
				frappe.throw(_("استخدم مرفقًا خاصًا لإشعار الحوالة."))
			frappe.get_doc({"doctype": "File", "file_url": self.proof}).validate_private_file_access()
		if self.customer and self.direction != "واردة" or self.supplier and self.direction != "صادرة":
			frappe.throw(_("اختر العميل للحوالة الواردة أو المورّد للحوالة الصادرة."))
		if self.customer or self.supplier:
			_read("Customer" if self.customer else "Supplier", self.customer or self.supplier)
		for field, doctype in (("payment_entry", PAYMENT), ("fee_entry", JOURNAL)):
			self.set(field, self.get(field) or None)
			before = self.get_doc_before_save()
			if before and before.get(field) and before.get(field) != self.get(field):
				if _read(doctype, before.get(field)).docstatus == 1:
					frappe.throw(_("لا يمكن فك ارتباط سند أو قيد معتمد. راجع المحاسب أولًا."))
			if self.get(field):
				self.check_unique(field)
				self.match(doctype, _read(doctype, self.get(field)))

	def check_unique(self, field):
		existing = frappe.db.get_value(self.doctype, {field: self.get(field)}, "name")
		if existing and existing != self.name:
			if field == "reference_key":
				frappe.throw(_("سُجل هذا الرقم مسبقًا لدى الشبكة نفسها لهذه الشركة."))
			frappe.throw(_("المستند مرتبط بحوالة أخرى."))

	def validate_status(self):
		before = self.get_doc_before_save()
		if before and before.status in CLOSED and self.status != before.status:
			frappe.throw(_("لا يمكن إعادة فتح حوالة ملغاة أو مرفوضة أو مرتجعة."))
		if before and before.status == "تم الاستلام" and self.status not in ("تم الاستلام", "مرتجعة"):
			frappe.throw(_("بعد الاستلام يمكن تسجيل الإرجاع فقط."))
		if self.status in CLOSED and not (self.close_reason or "").strip():
			frappe.throw(_("اكتب سبب الإرجاع أو الرفض أو الإلغاء."))
		if self.status in CLOSED or self.status == "تم الاستلام":
			self.follow_up_date = None
		if self.follow_up_date and getdate(self.follow_up_date) < getdate(self.posting_date):
			frappe.throw(_("حدّد موعد متابعة من تاريخ الحوالة أو بعده."))
		if self.received_on and (
			self.status not in ("تم الاستلام", "مرتجعة")
			or not getdate(self.posting_date) <= getdate(self.received_on) <= getdate()
		):
			frappe.throw(_("تحقّق من حالة الحوالة وتاريخ الاستلام."))

	def match(self, doctype, voucher):
		if voucher.company != self.company or voucher.docstatus == 2:
			frappe.throw(_("اختر مستندًا غير ملغى للشركة نفسها."))
		if doctype == PAYMENT:
			self.validate_payment(voucher)
		else:
			self.validate_fee(voucher)

	def validate_payment(self, payment):
		if self.status in CLOSED:
			frappe.throw(_("لا يمكن ربط حوالة ملغاة أو مرفوضة أو مرتجعة بسند."))
		incoming = self.direction == "واردة"
		if incoming and self.status != "تم الاستلام":
			frappe.throw(_("أكّد استلام الحوالة الواردة قبل ربطها بسند قبض."))
		if reason := _payment_issue(self, payment):
			frappe.throw(reason)

	def validate_fee(self, journal):
		if len(journal.accounts) != 2 or journal.voucher_type != JOURNAL:
			frappe.throw(_("اختر قيد عمولة مستقلًا من حسابين."))
		accounts = {
			row.account: _account(self.company, row.account, self.fee_currency) for row in journal.accounts
		}
		if not _fee_matches(self, journal.voucher_type, journal.accounts, accounts):
			frappe.throw(_("راجع حساب مصروف العمولة ومبلغها وعملتها وحساب الدفع."))


def _payment_issue(record, payment):
	incoming = record.direction == "واردة"
	if payment.payment_type != ("Receive" if incoming else "Pay"):
		return _("اختر سند قبض للحوالة الواردة أو سند دفع للحوالة الصادرة.")
	party = record.customer if incoming else record.supplier
	if party and (payment.party != party or payment.party_type != ("Customer" if incoming else "Supplier")):
		return _("الطرف في السند مختلف عن الطرف في الحوالة.")
	amount = record.received_amount if incoming else record.sent_amount
	currency = record.received_currency if incoming else record.sent_currency
	account_currency = payment.paid_to_account_currency if incoming else payment.paid_from_account_currency
	paid = payment.received_amount if incoming else payment.paid_amount
	if currency != account_currency or Decimal(str(paid or 0)) != Decimal(str(amount or 0)):
		return _("لا يتطابق مبلغ السند أو عملته مع الحوالة.")


def _fee_matches(record, voucher_type, lines, accounts):
	if not record.fee or len(lines) != 2 or voucher_type != JOURNAL:
		return False
	rows = sorted(lines, key=lambda row: row.debit_in_account_currency or 0, reverse=True)
	for row, side in zip(rows, ["debit", "credit"], strict=True):
		account = accounts.get(row.account)
		if (
			not account
			or account.account_currency != record.fee_currency
			or Decimal(str(row.get(side + "_in_account_currency") or 0)) != Decimal(str(record.fee))
			or (side == "debit" and account.root_type != "Expense")
			or (side == "credit" and account.account_type not in ("Bank", "Cash"))
		):
			return False
	return True


@frappe.whitelist(methods=["POST"])
def create_draft(name: str, modified: str, account: str, kind: str, expense: str = ""):
	"""Serialize repeated taps, saving only a draft and its link in this request."""
	doc = frappe.get_doc(RECORD, name, for_update=True)
	doc.check_permission("read")
	doc.check_permission("write")
	if kind not in ("fee", "payment"):
		frappe.throw(_("اختر سند الحوالة أو قيد العمولة."))
	fee = kind == "fee"
	doctype = JOURNAL if fee else PAYMENT
	field = "fee_entry" if fee else "payment_entry"
	if doc.get(field):
		voucher = _read(doctype, doc.get(field))
		doc.match(doctype, voucher)
		return voucher.name
	if get_datetime(doc.modified) != get_datetime(modified) or doc.status in CLOSED:
		frappe.throw(_("حدّث الحوالة وراجع حالتها أولًا."))
	frappe.has_permission(doctype, "create", throw=True)
	incoming = doc.direction == "واردة"
	currency = doc.fee_currency if fee else doc.received_currency if incoming else doc.sent_currency
	amount = doc.fee if fee else doc.received_amount if incoming else doc.sent_amount
	company = _read("Company", doc.company)
	if not amount or company.default_currency != currency:
		frappe.throw(
			_("تحتاج المسودة إلى مبلغ بعملة الشركة. للعملات الأخرى أنشئ المستند في النظام واربطه هنا.")
		)
	if _account(doc.company, account, currency).account_type not in ("Cash", "Bank"):
		frappe.throw(_("اختر صندوقًا أو حسابًا بنكيًا."))
	date = doc.received_on if incoming and not fee and doc.received_on else doc.posting_date
	voucher = frappe.new_doc(doctype)
	voucher.company = doc.company
	voucher.posting_date = date
	if fee:
		if not expense or _account(doc.company, expense, currency).root_type != "Expense":
			frappe.throw(_("اختر حساب مصروف العمولة."))
		_read("Cost Center", company.cost_center)
		voucher.voucher_type = JOURNAL
		voucher.user_remark = _("عمولة حوالة") + " " + doc.name
		voucher.cheque_no = doc.reference_no
		voucher.cheque_date = date
		voucher.append(
			"accounts",
			{
				"account": expense,
				"debit_in_account_currency": amount,
				"cost_center": company.cost_center,
				"exchange_rate": 1,
			},
		)
		voucher.append(
			"accounts", {"account": account, "credit_in_account_currency": amount, "exchange_rate": 1}
		)
	else:
		party_type = "Customer" if incoming else "Supplier"
		party = doc.customer if incoming else doc.supplier
		if not party or (incoming and doc.status != "تم الاستلام"):
			frappe.throw(_("اختر الطرف وأكّد استلام الحوالة الواردة أولًا."))
		if _read(party_type, party).disabled:
			frappe.throw(_("الطرف معطّل."))
		control = get_party_account(party_type, party, doc.company)
		_account(doc.company, control, currency)
		voucher.update(
			{
				"payment_type": "Receive" if incoming else "Pay",
				"party_type": party_type,
				"party": party,
				"paid_from": control if incoming else account,
				"paid_to": account if incoming else control,
				"paid_amount": amount,
				"received_amount": amount,
				"reference_no": doc.reference_no,
				"reference_date": date,
				"source_exchange_rate": 1,
				"target_exchange_rate": 1,
			}
		)
	voucher.insert()
	voucher.check_permission("read")
	if voucher.docstatus != 0:
		frappe.throw(_("تعذّر إنشاء مسودة للمراجعة."))
	doc.set(field, voucher.name)
	doc.save()
	return voucher.name


def _submitted(company, rows, dt, link, fields):
	from erpnext.accounts.local_balances import _can_read

	names = [row[link] for row in rows if row[link]]
	if not names or not _can_read(dt, fields):
		return {}
	return {
		doc.name: doc
		for doc in frappe.get_list(
			dt, filters={"company": company, "name": ["in", names], "docstatus": 1}, fields=fields, limit=0
		)
	}


def _fee_details(company, journals):
	from erpnext.accounts.local_balances import _can_read

	lines = defaultdict(list)
	if not journals:
		return lines, {}
	meta = frappe.get_meta(JOURNAL)
	fields = ["parent", "account", "debit_in_account_currency", "credit_in_account_currency"]
	account_fields = ["name", "account_currency", "account_type", "root_type"]
	if (
		meta.get_field("accounts").permlevel not in meta.get_permlevel_access("read")
		or not _can_read("Account", account_fields)
		or not set(fields).issubset(
			get_permitted_fields("Journal Entry Account", parenttype=JOURNAL, permission_type="read")
		)
	):
		return lines, {}
	# Restrict child rows to the posted journals the caller can actually read.
	accounts = set()
	for line in frappe.get_all(
		"Journal Entry Account",
		fields=fields,
		filters={"parenttype": JOURNAL, "parentfield": "accounts", "parent": ["in", list(journals)]},
	):
		lines[line.parent].append(line)
		accounts.add(line.account)
	if not accounts:
		return lines, {}
	return lines, {
		account.name: account
		for account in frappe.get_list(
			"Account",
			fields=account_fields,
			filters={"company": company, "name": ["in", list(accounts)]},
			limit=0,
		)
	}


@frappe.whitelist()
def reconcile_network(
	company: str,
	network: str,
	from_date: str,
	to_date: str,
	statement: str = "",
	balances: str = "",
	workbook: str = "",
	columns: str = "",
	incoming: str = "واردة",
	outgoing: str = "صادرة",
	use_feed: int = 0,
):
	"""Compare network activity with readable, submitted payment and expense vouchers."""
	from erpnext.accounts.local_balances import _can_read

	_read("Company", company)
	fields = [
		"name",
		"network",
		"direction",
		"reference_no",
		"status",
		"sent_currency",
		"sent_amount",
		"received_currency",
		"received_amount",
		"payment_entry",
		"customer",
		"supplier",
		"fee_currency",
		"fee",
		"fee_entry",
	]
	if not _can_read(RECORD, fields):
		raise frappe.PermissionError
	if (
		not network.strip()
		or not from_date
		or not to_date
		or not 0 <= (getdate(to_date) - getdate(from_date)).days <= 365
	):
		frappe.throw(_("اختر شبكة وفترة لا تتجاوز سنة."))
	from erpnext.accounts.remittance_statements import fetch_statement, mapped_statement

	if use_feed:
		if statement or workbook:
			frappe.throw(_("اختر مصدرًا واحدًا للكشف."))
		statement = fetch_statement(company, network.strip(), from_date, to_date)
	elif workbook or (statement and (columns or incoming != "واردة" or outgoing != "صادرة")):
		statement = mapped_statement(statement, workbook, columns, incoming, outgoing)
	rows = frappe.get_list(
		RECORD,
		filters={"company": company, "posting_date": ["between", [from_date, to_date]]},
		fields=fields,
		limit=0,
		order_by="posting_date,name",
	)
	rows = [row for row in rows if _normalized(row.network) == _normalized(network)]

	# A linked draft can be edited before submission. Recheck its final contents.
	payments = _submitted(
		company,
		rows,
		PAYMENT,
		"payment_entry",
		[
			"name",
			"payment_type",
			"party",
			"party_type",
			"paid_amount",
			"received_amount",
			"paid_to_account_currency",
			"paid_from_account_currency",
		],
	)
	fees = _submitted(company, rows, JOURNAL, "fee_entry", ["name", "voucher_type"])
	lines, accounts = _fee_details(company, fees)
	totals = defaultdict(lambda: defaultdict(Decimal))
	issues = []
	for row in rows:

		def review(reason, record=row):
			issues.append({"name": record.name, "reference": record.reference_no, "reason": reason})

		if row.status in CLOSED:
			if row.payment_entry in payments or row.fee_entry in fees:
				review(_("حوالة مغلقة مرتبطة بمستند معتمد"))
			continue
		if row.direction == "واردة" and row.status != "تم الاستلام":
			review(_("بانتظار الاستلام"))
		else:
			incoming = row.direction == "واردة"
			code = row.received_currency if incoming else row.sent_currency
			amount = Decimal(str(row.received_amount if incoming else row.sent_amount))
			key = "received" if incoming else "sent"
			totals[code][key] += amount
			if row.payment_entry not in payments:
				review(_("لا يظهر سند معتمد"))
			elif reason := _payment_issue(row, payments[row.payment_entry]):
				review(reason)
			else:
				totals[code][key + "_posted"] += amount
		if row.fee:
			totals[row.fee_currency]["fees"] += Decimal(str(row.fee))
			if row.fee_entry not in fees:
				review(_("لا يظهر قيد عمولة معتمد"))
			elif not _fee_matches(row, fees[row.fee_entry].voucher_type, lines[row.fee_entry], accounts):
				review(_("راجع تطابق قيد العمولة وصلاحية الاطلاع على حساباته."))
			else:
				totals[row.fee_currency]["fees_posted"] += Decimal(str(row.fee))
	from erpnext.accounts.pilot_review import compare_statement

	if balances and not statement:
		frappe.throw(_("أرفق كشف الشبكة لمطابقة الأرصدة."))

	return {
		"comparison": compare_statement(rows, statement, balances or "") if statement else None,
		"rows": [
			{
				"currency": code,
				**{
					key: format(values[key], "f")
					for key in ("received", "sent", "fees", "received_posted", "sent_posted", "fees_posted")
				},
			}
			for code, values in sorted(totals.items())
		],
		"issues": issues,
	}
