# License: GNU General Public License v3. See license.txt

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext

import frappe
from frappe import _
from frappe.utils import add_days, getdate

from erpnext.accounts.utils import get_currency_precision

CURRENCIES = {"YER", "YRN", "SAR", "USD"}
OPPOSITE = {"for_buying": "for_selling", "for_selling": "for_buying"}


def _positive(value):
	value = value.strip().replace("٫", ".")
	if not re.fullmatch(r"\d{1,15}(?:\.\d{1,9})?", value) or Decimal(value) <= 0:
		frappe.throw(_("أدخل رقمًا أكبر من الصفر دون فواصل الآلاف، وبحد أقصى تسع منازل عشرية."))
	return Decimal(value)


def _stored(source, target, side, as_of, scope=None):
	if scope:
		field = "buying_rate" if side == "for_buying" else "selling_rate"
		quotes = frappe.get_list(
			"Branch Exchange Rate",
			fields=["name", "date", field],
			filters={
				**scope,
				"docstatus": 1,
				"from_currency": source,
				"to_currency": target,
				"date": ["<=", as_of],
			},
			order_by="date desc",
			limit=1,
		)
		if quotes:
			return frappe._dict(name=quotes[0].name, date=quotes[0].date, exchange_rate=quotes[0][field])
		return None
	# Match Currency Exchange's precedence for same-day quotes. The standard
	# lookup bypasses row permissions and can fetch rates from the network.
	records = frappe.get_list(
		"Currency Exchange",
		fields=["name", "date", "exchange_rate"],
		filters={"from_currency": source, "to_currency": target, side: 1, "date": ["<=", as_of]},
		order_by=f"date desc, {OPPOSITE[side]} asc, name desc",
		limit=1,
	)
	return records[0] if records else None


@frappe.whitelist()
def calculate(
	from_currency: str,
	to_currency: str,
	amount: str,
	side: str,
	as_of: str,
	manual_rate: str = "",
	company: str = "",
	cost_center: str = "",
):
	"""Preview a conversion. Never create vouchers, save overrides or download rates."""
	scope = None
	if cost_center:
		from erpnext.accounts.doctype.branch_exchange_rate.branch_exchange_rate import check_branch

		check_branch(company, cost_center)
		scope = dict(company=company, cost_center=cost_center)
	frappe.has_permission("Branch Exchange Rate" if scope else "Currency Exchange", "read", throw=True)
	if from_currency not in CURRENCIES or to_currency not in CURRENCIES or from_currency == to_currency:
		frappe.throw(_("اختر عملتين مختلفتين من القائمة."))
	if side not in OPPOSITE:
		frappe.throw(_("اختر سعر الشراء أو البيع."))
	try:
		day = date.fromisoformat(as_of)
	except ValueError:
		frappe.throw(_("اختر تاريخًا صحيحًا."))
	value = _positive(amount)
	record = None
	inverse = False
	if manual_rate.strip():
		rate = _positive(manual_rate)
	else:
		settings = frappe.get_cached_doc("Accounts Settings")
		cutoff = None if settings.allow_stale else add_days(day, -settings.stale_days)
		record = _stored(from_currency, to_currency, side, day, scope)
		if scope or not record or (cutoff and getdate(record.date) <= cutoff):
			reverse = _stored(to_currency, from_currency, OPPOSITE[side], day, scope)
			if reverse and (not record or getdate(reverse.date) > getdate(record.date)):
				record, inverse = reverse, True
		if not record:
			return {"source": "missing"}
		rate = Decimal(str(record.exchange_rate))
		if not rate.is_finite() or rate <= 0:
			frappe.throw(_("سعر الصرف المسجّل غير صالح. أدخل سعرًا يدويًا."))

	with localcontext() as context:
		context.prec = 64
		# Divide by the original quote to avoid rounding the reciprocal before conversion.
		converted = value / rate if inverse else value * rate
		precision = get_currency_precision()
		result = {
			"amount": format(value, ",f"),
			"converted": format(
				converted.quantize(Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP), ",f"
			),
			"source": "stored" if record else "manual",
			"inverse": inverse,
			"rate": format(rate.normalize(), "f"),
		}
	if record:
		stale = cutoff is not None and getdate(record.date) <= cutoff
		result.update(
			doctype="Branch Exchange Rate" if scope else "Currency Exchange",
			record=record.name,
			date=record.date,
			stale=stale,
		)
		if stale:
			result.pop("converted")
	return result
