# License: GNU General Public License v3. See license.txt
"""Read-only daily control totals and network reconciliation."""
import csv
import io
import re
from collections import defaultdict
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import add_days, getdate

from erpnext.accounts.doctype.remittance_record.remittance_record import CLOSED, _normalized
from erpnext.accounts.local_balances import _can_read


def manager(company):
	frappe.only_for(("Accounts Manager", "System Manager"))
	doc = frappe.get_doc("Company", company)
	doc.check_permission("read")
	return doc


def compare_statement(rows, text, balances=""):
	"""The network file lists incoming receipts and outgoing principal, fees separately."""
	if len(text.encode()) > 2000000 or len(balances.encode()) > 16000:
		frappe.throw(_("راجع حجم الكشف وقائمة الأرصدة."))
	try:
		return _compare_statement(rows, text, balances)
	except csv.Error:
		frappe.throw(_("تعذّرت قراءة الكشف. راجع الفواصل وعلامات الاقتباس في ملف CSV."))


def _compare_statement(rows, text, balances):
	expected = {}
	totals = defaultdict(lambda: defaultdict(Decimal))
	issues = []
	for row in rows:
		if row.status in CLOSED:
			continue
		if row.direction == "واردة" and row.status != "تم الاستلام":
			# The company can incur a separate fee before receiving any principal.
			if row.fee:
				totals[row.fee_currency]["internal_fees"] += Decimal(str(row.fee))
				issues.append([row.reference_no, "راجع عمولة الحوالة الواردة بانتظار الاستلام"])
			continue
		incoming = row.direction == "واردة"
		expected[_normalized(row.reference_no)] = (
			row.direction,
			row.received_currency if incoming else row.sent_currency,
			Decimal(str(row.received_amount if incoming else row.sent_amount)),
			row.fee_currency if row.fee else "",
			Decimal(str(row.fee or 0)),
		)
	reader = csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True)
	header = "رقم الحوالة,النوع,العملة,المبلغ,عملة العمولة,العمولة".split(",")
	if next(reader, None) != header:
		frappe.throw(_("استخدم نموذج كشف الشبكة."))
	seen = set()

	def add(source, record):
		side, code, value, fee_code, fee = record
		totals[code][source] += value if side == "واردة" else -value
		if fee:
			totals[fee_code][source + "_fees"] += fee

	for record in expected.values():
		add("internal", record)
	for n, line in enumerate(reader, 2):
		if not line:
			continue
		if len(line) != 6 or n > 10001:
			frappe.throw(_("راجع عدد الحقول والسجلات في الكشف."))
		ref, side, code, amount, fc, fee = (s.strip() for s in line)
		key = _normalized(ref)
		fee = fee or "0"
		if (
			not key
			or side not in ("واردة", "صادرة")
			or not re.fullmatch("[A-Z]{3}", code)
			or not all(re.fullmatch(r"\d{1,15}(?:\.\d{1,6})?", s.replace("٫", ".")) for s in (amount, fee))
		):
			frappe.throw(_("راجع بيانات السطر {0}").format(n))
		fee = Decimal(fee.replace("٫", "."))
		value = Decimal(amount.replace("٫", "."))
		if value <= 0 or (fee and not re.fullmatch("[A-Z]{3}", fc)):
			frappe.throw(_("راجع مبلغ السطر {0} وعملة العمولة").format(n))
		record = (side, code, value, fc if fee else "", fee)
		add("external", record)
		if key in seen:
			issues.append([ref, "مكرر في الكشف"])
		elif key not in expected:
			issues.append([ref, "لا توجد حركة نشطة مطابقة في النظام"])
		elif record != expected[key]:
			issues.append([ref, "اختلاف النوع أو العملة أو المبلغ أو العمولة"])
		seen.add(key)
	issues.extend([ref, "غير موجود في الكشف"] for ref in sorted(expected.keys() - seen))
	closing = []
	codes = set()
	for line in balances.splitlines():
		if not line.strip():
			continue
		parts = [field.strip().replace("٫", ".") for field in line.split(",")]
		if (
			len(parts) != 3
			or not re.fullmatch("[A-Z]{3}", parts[0])
			or parts[0] in codes
			or not all(re.fullmatch(r"-?\d{1,15}(?:\.\d{1,6})?", v) for v in parts[1:])
		):
			frappe.throw(_("أدخل لكل عملة رمزها ورصيد البداية ورصيد النهاية مرة واحدة."))
		code = parts[0]
		codes.add(code)
		start, end = map(Decimal, parts[1:])
		calculated = start + totals[code]["internal"] - totals[code]["internal_fees"]
		closing.append([code, *[format(value, "f") for value in (start, calculated, end, end - calculated)]])
		if end != calculated:
			issues.append([code, "رصيد نهاية الكشف يختلف عن الرصيد المحسوب"])
	return {
		"closing": closing,
		"issues": issues,
		"totals": [
			[
				code,
				*[format(values[k], "f") for k in ("internal", "external", "internal_fees", "external_fees")],
				format(
					values["external"]
					- values["internal"]
					- values["external_fees"]
					+ values["internal_fees"],
					"f",
				),
			]
			for code, values in sorted(totals.items())
		],
	}


def _latest_rates(rates, day):
	"""Use the same inclusive stale cutoff as the branch calculator and the offline snapshot."""
	settings = frappe.get_cached_doc("Accounts Settings")
	day = getdate(day)
	cutoff = None if settings.allow_stale else add_days(day, -settings.stale_days)
	latest = {}
	for row in rates:
		date = getdate(row.date)
		if date > day or (cutoff and date <= cutoff):
			continue
		key = (row.cost_center, *sorted((row.from_currency, row.to_currency)))
		if key not in latest or date > getdate(latest[key].date):
			latest[key] = row
	return latest


def _quote(latest, center, source, target, buy):
	rate = latest.get((center, *sorted((source, target))))
	if not rate:
		return None
	inverse = rate.from_currency != source
	# Reversing the pair also exchanges the buying and selling sides.
	use_buying_rate = not buy if inverse else buy
	value = Decimal(str((rate.buying_rate if use_buying_rate else rate.selling_rate) or 0))
	if not value.is_finite() or value <= 0:
		return None
	return 1 / value if inverse else value


def quote_for(rates, center, source, target, day, buy):
	return _quote(_latest_rates(rates, day), center, source, target, buy)


@frappe.whitelist()
def daily(company: str, posting_date: str):
	doc = manager(company)
	day = getdate(posting_date)
	issues = []

	def rows(dt, fields, filters):
		if not _can_read(dt, fields):
			issues.append([dt, "بيانات غير متاحة حسب الصلاحيات"])
			return []
		return frappe.get_list(
			dt, filters={"company": company, **filters}, fields=fields, limit=0, order_by="name"
		)

	rates = rows(
		"Branch Exchange Rate",
		["date", "cost_center", "from_currency", "to_currency", "buying_rate", "selling_rate"],
		{"date": ["<=", day], "docstatus": 1},
	)
	latest = _latest_rates(rates, day)
	filters = {"posting_date": day, "docstatus": 1}
	ledger = defaultdict(Decimal)
	fx = defaultdict(Decimal)
	accounts = {doc.exchange_gain_account, doc.exchange_loss_account, doc.exchange_gain_loss_account} - {
		None,
		"",
	}
	for line in rows(
		"GL Entry",
		["voucher_type", "voucher_no", "debit", "credit", "account"],
		{"posting_date": day, "is_cancelled": 0},
	):
		diff = Decimal(str(line.debit)) - Decimal(str(line.credit))
		ledger[line.voucher_type, line.voucher_no] += diff
		if line.account in accounts:
			fx[line.account] -= diff
	for (_doctype, name), diff in ledger.items():
		if diff:
			issues.append([name, _("فرق في القيود المتاحة") + " " + str(diff)])
	for dt in ("Sales Invoice", "Purchase Invoice"):
		for inv in rows(
			dt,
			[
				"name",
				"currency",
				"conversion_rate",
				"cost_center",
				"grand_total",
				"outstanding_amount",
				"is_return",
			],
			filters,
		):
			if inv.grand_total and (dt, inv.name) not in ledger:
				issues.append([inv.name, "لا يظهر قيد دفتر الأستاذ"])
			if inv.currency != doc.default_currency and not inv.is_return:
				rate = _quote(
					latest,
					inv.cost_center or doc.cost_center,
					inv.currency,
					doc.default_currency,
					dt == "Sales Invoice",
				)
				if rate is None:
					issues.append([inv.name, "لا يوجد سعر فرع صالح ومتاح في تاريخ الفاتورة"])
				elif abs(rate - Decimal(str(inv.conversion_rate))) > Decimal("0.000000001"):
					issues.append([inv.name, f"سعر الفاتورة {inv.conversion_rate} · سعر الفرع {rate:.9f}"])
	for closing in rows("Cashbox Close", ["name", "difference", "currency"], filters):
		if closing.difference:
			issues.append([closing.name, f"فرق جرد {closing.difference} {closing.currency}"])
	for entry in rows(
		"Stock Entry",
		[
			"name",
			"purpose",
			"total_incoming_value",
			"total_outgoing_value",
			"add_to_transit",
			"per_transferred",
		],
		filters,
	):
		if entry.add_to_transit and (entry.per_transferred or 0) < 100:
			issues.append([entry.name, f"تحويل قيد الاستلام · المستلم {entry.per_transferred or 0}%"])
		if entry.purpose == "Material Transfer" and entry.total_incoming_value != entry.total_outgoing_value:
			issues.append([entry.name, "تختلف قيمة الاستلام والصرف. راجع تكاليف التحويل."])
	devices = []
	activity = []
	if "System Manager" in frappe.get_roles():
		devices = [
			[d.user, str(d.last_seen), d.pending, d.review]
			for d in frappe.get_list(
				"Local Work Device",
				filters={"company": company, "revoked": 0},
				fields=["user", "last_seen", "pending", "review"],
				limit=0,
			)
		]
		# Receipts are internal records. Limit this audit to managers of the selected company.
		for r in frappe.get_all(
			"Offline Sales Receipt",
			filters={
				"company": company,
				"creation": ["between", [str(day) + " 00:00:00", str(day) + " 23:59:59.999999"]],
			},
			fields=["owner", "action", "voucher_type", "invoice_id"],
			order_by="creation desc",
			limit=100,
		):
			activity.append(
				[
					r.owner,
					{
						"schedule": "تذكير سداد",
						"post": "ترحيل",
						"cash": "نقدي",
						"cancel": "إلغاء",
						"return": "مرتجع",
					}.get(r.action, _(r.action or "")),
					_(r.voucher_type or ""),
					r.invoice_id,
				]
			)
	return {
		"backup": (frappe.db.get_default("local_last_export") or "لم تُسجّل نسخة")
		if "System Manager" in frappe.get_roles() and frappe.conf.get("local_backup_mount")
		else None,
		"devices": devices,
		"activity": activity,
		"currency": doc.default_currency,
		"exchange": [[account, format(value, "f")] for account, value in fx.items()],
		"issues": issues,
		"vouchers": len(ledger),
	}
