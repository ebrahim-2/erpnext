# License: GNU General Public License v3. See license.txt
"""Replay a balanced offline journal through ERPNext's normal voucher lifecycle."""

import re
from collections import defaultdict
from datetime import date as Date
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import getdate

from erpnext.accounts.services.gl_validator import validate_accounting_period
from erpnext.accounts.utils import is_immutable_ledger_enabled
from erpnext.selling import local_sales

JOURNAL = "Journal Entry"
ALLOWED_ACCOUNT_TYPES = frozenset(
	{
		"",
		"Bank",
		"Cash",
		"Receivable",
		"Payable",
		"Current Asset",
		"Current Liability",
		"Direct Expense",
		"Direct Income",
		"Equity",
		"Expense Account",
		"Income Account",
		"Indirect Expense",
		"Indirect Income",
		"Liability",
		"Cost of Goods Sold",
	}
)
PARTIES = {"Receivable": "Customer", "Payable": "Supplier"}
FIELDS = {"account", "debit", "credit", "party", "party_type"}


def _authorize(actor, company, *actions):
	if actor != frappe.session.user or actor == "Guest":
		raise frappe.PermissionError
	for action in ("read", *actions):
		frappe.has_permission(JOURNAL, action, throw=True)
	return local_sales._company(company)


def _date(value):
	try:
		day = Date.fromisoformat(value)
	except ValueError:
		frappe.throw(_("تحقّق من تاريخ القيد."))
	if day.isoformat() != value or day > getdate():
		frappe.throw(_("تحقّق من تاريخ القيد."))
	return day


def _amount(value, precision):
	if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", value):
		frappe.throw(_("Invalid amount"))
	amount = Decimal(value)
	if amount != round(amount, precision) or Decimal(str(float(amount))) != amount:
		frappe.throw(_("تحقّق من عدد المنازل العشرية للمبلغ."))
	return amount


def _validate_lines(lines, currency):
	if not isinstance(lines, list) or not 2 <= len(lines) <= 100:
		frappe.throw(_("أدخل من سطرين إلى ١٠٠ سطر للقيد."))
	precision = frappe.get_precision("Journal Entry Account", "debit_in_account_currency", currency)
	expected = {}
	for line in lines:
		if (
			not isinstance(line, dict)
			or line.keys() != FIELDS
			or not all(isinstance(v, str) for v in line.values())
		):
			frappe.throw(_("تحقّق من حقول القيد."))
		key = (line["account"], line["party_type"], line["party"])
		if not line["account"] or key in expected:
			frappe.throw(_("اختر حسابًا لكل سطر واجمع مبالغ الحساب والطرف نفسيهما في سطر واحد."))
		debit = _amount(line["debit"], precision)
		credit = _amount(line["credit"], precision)
		if bool(debit) == bool(credit):
			frappe.throw(_("اجعل كل سطر مدينًا أو دائنًا بمبلغ أكبر من صفر."))
		expected[key] = debit - credit
	if sum(expected.values()) != 0:
		frappe.throw(_("يجب أن يتساوى إجمالي المدين وإجمالي الدائن."))
	return expected


def _accounts(company, expected):
	"""Fetch only accounts and parties visible to the current user, in batches."""
	names = {key[0] for key in expected}
	accounts = frappe.get_list(
		"Account",
		filters={"name": ["in", list(names)], "company": company.name, "is_group": 0, "disabled": 0},
		fields=["name", "account_currency", "account_type", "freeze_account", "report_type"],
		limit_page_length=len(names),
	)
	by_name = {row.name: row for row in accounts}
	if set(by_name) != names:
		raise frappe.PermissionError
	parties = defaultdict(set)
	for account, party_type, party in expected:
		row = by_name[account]
		if (
			(row.account_type or "") not in ALLOWED_ACCOUNT_TYPES
			or row.freeze_account == "Yes"
			or row.account_currency != company.default_currency
		):
			frappe.throw(_("تحقّق من نوع الحساب وعملته وحالة التجميد."))
		if party_type != PARTIES.get(row.account_type, "") or bool(party_type) != bool(party):
			frappe.throw(_("اختر العميل لحساب المدينين والمورّد لحساب الدائنين فقط."))
		if party_type:
			parties[party_type].add(party)

	for doctype, names in parties.items():
		rows = frappe.get_list(
			doctype,
			filters={"name": ["in", list(names)], "disabled": 0},
			fields=["name", "default_currency"],
			limit_page_length=len(names),
		)
		if {r.name for r in rows} != names:
			raise frappe.PermissionError
		if any(r.default_currency and r.default_currency != company.default_currency for r in rows):
			frappe.throw(_("يجب أن تطابق عملة الطرف عملة الشركة."))
	return by_name


def _check_ledger(doc, expected):
	"""Compare only this authorized voucher's effects, including any rows added by hooks.

	Cost center splits may change the number of rows but not the account and party totals.
	For immutable ledgers the original and reversing entries remain active and net to zero.
	"""
	gl = frappe.qb.DocType("GL Entry")
	rows = (
		frappe.qb.from_(gl)
		.select(gl.account, gl.party_type, gl.party, gl.debit, gl.credit)
		.where(
			(gl.company == doc.company)
			& (gl.voucher_type == JOURNAL)
			& (gl.voucher_no == doc.name)
			& (gl.is_cancelled == 0)
		)
	).run(as_dict=True)
	actual = defaultdict(Decimal)
	for row in rows:
		actual[(row.account, row.party_type or "", row.party or "")] += Decimal(str(row.debit)) - Decimal(
			str(row.credit)
		)
	if {key: value for key, value in actual.items() if value} != expected:
		frappe.throw(_("لم تتطابق حركة دفتر الأستاذ مع القيد. راجع الحسابات قبل إعادة المحاولة."))


@frappe.whitelist(methods=["POST"])
def post(
	actor: str,
	operation: str,
	company: str,
	date: str,
	currency: str,
	lines: list,
	remark: str,
	opening: bool = False,
):
	"""Validate and submit exactly once, or roll back the receipt with the voucher."""
	org = _authorize(actor, company, "create")
	payload = [JOURNAL, "opening" if opening else "post", company, date, currency, lines, remark]
	key, digest, previous = local_sales._check_receipt(actor, operation, JOURNAL, payload, company=company)
	if previous:
		return previous
	day = _date(date)
	if org.is_group or org.default_currency != currency:
		frappe.throw(_("تحقّق من الشركة وعملتها الأساسية."))
	if not remark.strip() or len(remark) > 500 or "<" in remark or ">" in remark:
		frappe.throw(_("أدخل بيانًا نصيًا للقيد لا يتجاوز ٥٠٠ حرف."))
	expected = _validate_lines(lines, currency)
	accounts = _accounts(org, expected)
	if opening and (
		not any(party for _, _, party in expected)
		or any(a.report_type != "Balance Sheet" for a in accounts.values())
	):
		frappe.throw(_("اختر طرفًا وحسابات الميزانية فقط للأرصدة الافتتاحية."))
	if any(a.report_type == "Profit and Loss" for a in accounts.values()):
		if not org.cost_center or not frappe.get_list(
			"Cost Center", filters={"name": org.cost_center, "company": company, "disabled": 0, "is_group": 0}
		):
			frappe.throw(_("راجع مركز التكلفة الافتراضي للشركة وصلاحية الوصول إليه."))

	doc = frappe.new_doc(JOURNAL)
	doc.update(
		{
			"company": company,
			"posting_date": day,
			"voucher_type": "Opening Entry" if opening else JOURNAL,
			"user_remark": remark,
			"multi_currency": 0,
			"is_opening": "Yes" if opening else "No",
			"accounts": [],
		}
	)
	for (account, party_type, party), value in expected.items():
		doc.append(
			"accounts",
			{
				"account": account,
				"party_type": party_type or None,
				"party": party or None,
				"cost_center": org.cost_center
				if accounts[account].report_type == "Profit and Loss"
				else None,
				"debit_in_account_currency": float(max(value, 0)),
				"credit_in_account_currency": float(max(-value, 0)),
				"account_currency": currency,
				"exchange_rate": 1,
				"is_advance": "Yes"
				if (party_type == "Customer" and value < 0) or (party_type == "Supplier" and value > 0)
				else "No",
			},
		)

	local_sales._reserve(key, digest)
	doc.insert()
	doc.check_permission("read")
	if get_workflow_name(JOURNAL, doc):
		from erpnext.accounts.local_approval import hold

		return hold(doc, key, operation, company)
	doc.check_permission("submit")
	doc.submit()
	if doc.docstatus != 1 or doc.company != company or getdate(doc.posting_date) != day:
		frappe.throw(_("لم يُعتمد القيد بالتاريخ والشركة المحدّدين."))
	_check_ledger(doc, expected)
	return local_sales.finish_posting(key, JOURNAL, doc.name, operation, company)


@frappe.whitelist(methods=["POST"])
def reverse(actor: str, operation: str, company: str, date: str, original: str):
	"""Cancel this actor's original posted journal. ERPNext sets the ledger reversal date."""
	org = _authorize(actor, company, "cancel")
	payload = [JOURNAL, "reverse", company, date, original]
	key, digest, previous = local_sales._check_receipt(actor, operation, JOURNAL, payload, company=company)
	if previous:
		return previous
	day = _date(date)
	name = local_sales.original_posting(actor, original, JOURNAL, company)
	doc = frappe.get_doc(JOURNAL, name, for_update=True)
	doc.check_permission("read")
	doc.check_permission("cancel")
	if doc.company != company or doc.owner != actor:
		raise frappe.PermissionError
	if (
		doc.docstatus != 1
		or day < getdate(doc.posting_date)
		or doc.voucher_type != JOURNAL
		or get_workflow_name(JOURNAL, doc)
		or len(doc.accounts) > 100
		or any(r.reference_name or r.advance_voucher_no for r in doc.accounts)
	):
		frappe.throw(_("راجع حالة القيد والمستندات المرتبطة به قبل الإلغاء."))
	_accounts(org, [(r.account, r.party_type or "", r.party or "") for r in doc.accounts])
	if is_immutable_ledger_enabled():
		validate_accounting_period(
			[frappe._dict(company=company, voucher_type=JOURNAL, posting_date=getdate())]
		)
	local_sales._reserve(key, digest)
	doc.cancel()
	if doc.docstatus != 2:
		frappe.throw(_("لم يكتمل إلغاء القيد."))
	_check_ledger(doc, {})
	return local_sales.finish_posting(key, JOURNAL, doc.name, operation, company, action="reverse")
