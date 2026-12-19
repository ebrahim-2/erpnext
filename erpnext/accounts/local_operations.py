# License: GNU General Public License v3. See license.txt
"""Replay reviewed directory edits, remittances, exchange vouchers and private receipts."""
import base64
import binascii
import io
import re
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import getdate, today
from PIL import Image

from erpnext.accounts.local_balances import _can_read
from erpnext.accounts.page.exchange_calculator.exchange_calculator import calculate
from erpnext.accounts.utils import get_currency_precision
from erpnext.selling import local_sales

EDITS = {
	"customerEdit": ("Customer", "customer_name", "customers"),
	"supplierEdit": ("Supplier", "supplier_name", "suppliers"),
	"itemEdit": ("Item", "item_name", "items"),
	"priceEdit": ("Item Price", "price_list_rate", "prices"),
}
TYPES = {
	**{k: v[0] for k, v in EDITS.items()},
	"remit": "Remittance Record",
	"photo": "File",
	"exchange": "Journal Entry",
}
PROOF = {"Sales Invoice", "Purchase Invoice", "Payment Entry", "Journal Entry", "Remittance Record"}


def _require(ok):
	if not ok:
		frappe.throw(_("تغيّرت البيانات أو تعذّر التحقق منها. زامن الملف وراجع العملية."))


def _amount(value):
	_require(isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", value))
	n = Decimal(value)
	_require(n > 0 and round(n, get_currency_precision()) == n and Decimal(str(float(n))) == n)
	return n


def snapshot(data):
	result = {}
	for mode, (dt, field, section) in EDITS.items():
		if get_workflow_name(dt) or not frappe.has_permission(dt, "write") or not _can_read(dt, [field]):
			continue
		names = [r["name"] for r in (data["books"].get(section) or data.get(section) or [])]
		if mode == "priceEdit":
			price_list = frappe.db.get_single_value("Selling Settings", "selling_price_list")
			if not price_list:
				continue
			names = [r["name"] for r in data["items"]]
			filters = {
				"price_list": price_list,
				"currency": data["currency"],
				"selling": 1,
				"item_code": ["in", names],
				"customer": ["is", "not set"],
				"batch_no": ["is", "not set"],
				"packing_unit": 0,
				"valid_from": ["<=", today()],
			}
			fields = ["item_code", "uom", "valid_upto"]
		else:
			filters = {"name": ["in", names]}
			fields = []
		if names and _can_read(dt, [field, *fields]):
			rows = frappe.get_list(
				dt,
				filters=filters,
				fields=["name", "modified", field, *fields],
				order_by="modified desc, name",
				limit=20000,
			)
			result[mode] = [
				dict(
					name=r.name,
					modified=str(r.modified),
					title=str(r[field]),
					item=r.get("item_code"),
					unit=r.get("uom"),
				)
				for r in rows
				if not r.get("valid_upto") or getdate(r.valid_upto) >= getdate()
			]
	for mode in ("remit", "photo"):
		dt = TYPES[mode]
		result[mode] = bool(
			frappe.has_permission(dt, "create")
			and frappe.has_permission(dt, "read")
			and not get_workflow_name(dt)
		)
	return result


def _edit(d):
	dt, field, _section = EDITS[d.mode]
	doc = frappe.get_doc(dt, d.target, for_update=True)
	doc.check_permission("read")
	doc.check_permission("write")
	_require(not get_workflow_name(dt) and str(doc.modified) == d.modified and not doc.get("disabled"))
	_require(doc.meta.get_field(field).permlevel in doc.meta.get_permlevel_access("write"))
	if d.mode == "priceEdit":
		_require(
			(not doc.valid_upto or getdate(doc.valid_upto) >= getdate())
			and doc.valid_from
			and getdate(doc.valid_from) <= getdate()
			and doc.currency == d.currency
			and doc.selling
			and not doc.customer
			and not doc.batch_no
			and not doc.packing_unit
			and doc.price_list == frappe.db.get_single_value("Selling Settings", "selling_price_list")
		)
		value = float(_amount(d.value))
	else:
		_require(
			isinstance(d.value, str)
			and d.value.strip()
			and len(d.value) <= 140
			and not re.search("[<>]", d.value)
		)
		value = d.value.strip()
	doc.set(field, value)
	doc.save()
	doc.reload()
	_require(doc.get(field) == value)
	return doc


def _photo(d):
	_require(d.voucher in PROOF)
	name = local_sales.original_posting(d.actor, d.source, d.voucher, d.company)
	doc = frappe.get_doc(d.voucher, name)
	_require(not get_workflow_name("File") and frappe.has_permission("File", "create"))
	doc.check_permission("read")
	doc.check_permission("write")
	_require(doc.company == d.company and isinstance(d.image, str) and len(d.image) <= 2800000)
	try:
		content = base64.b64decode(d.image, validate=True)
		_require(len(content) <= 2000000)
		with Image.open(io.BytesIO(content)) as image:
			_require(image.format in ("JPEG", "PNG") and image.width * image.height <= 16000000)
			ext = image.format.lower()
			image.verify()
	except (ValueError, OSError, binascii.Error, Image.DecompressionBombError):
		frappe.throw(_("اختر صورة إيصال صالحة."))
	file = frappe.get_doc(
		dict(
			doctype="File",
			file_name=f"receipt-{d.operation}.{ext}",
			attached_to_doctype=d.voucher,
			attached_to_name=name,
			is_private=1,
			content=content,
		)
	).insert()
	_require(file.is_private and file.attached_to_name == name)
	return file


def _exchange(d):
	x = frappe._dict(d.exchange)
	_require(
		x.side in ("collection", "payment")
		and x.foreign != x.base
		and x.code != d.currency
		and d.kind == "journal"
	)
	q = calculate(
		x.code,
		d.currency,
		x.amount,
		"for_buying" if x.side == "collection" else "for_selling",
		d.date,
		company=d.company,
		cost_center=x.center,
	)
	_require(q.get("record") == x.quote and not q.get("stale") and q.get("source") == "stored")
	rate = Decimal(q["rate"])
	rate = round(1 / rate, 9) if q["inverse"] else rate
	total = _amount(d.total)
	_require(rate == Decimal(x.rate) and _amount(x.amount) * rate == total)
	doc = frappe.new_doc("Journal Entry")
	doc.update(
		dict(
			company=d.company,
			posting_date=d.date,
			multi_currency=1,
			voucher_type="Journal Entry",
			user_remark=_("Currency Exchange"),
		)
	)
	for foreign, account, code, amount in [
		(True, x.foreign, x.code, x.amount),
		(False, x.base, d.currency, d.total),
	]:
		a = frappe.get_doc("Account", account, for_update=True)
		a.check_permission("read")
		_require(
			not a.disabled
			and not a.is_group
			and a.account_type in ("Bank", "Cash")
			and a.company == d.company
			and a.account_currency == code
			and a.freeze_account != "Yes"
		)
		side = "debit" if foreign == (x.side == "collection") else "credit"
		doc.append(
			"accounts",
			dict(
				account=account,
				cost_center=x.center or None,
				account_currency=code,
				exchange_rate=float(rate) if foreign else 1,
				**{side + "_in_account_currency": float(amount)},
			),
		)
	doc.insert()
	_require(Decimal(str(doc.total_debit)) == total and Decimal(str(doc.total_credit)) == total)
	return doc


@frappe.whitelist(methods=["POST"])
def record(payload: dict):
	d = frappe._dict(payload)
	if d.actor != frappe.session.user or d.actor == "Guest":
		raise frappe.PermissionError
	company = local_sales._company(d.company)
	_require(d.mode in TYPES and d.currency == company.default_currency and getdate(d.date) <= getdate())
	dt = TYPES[d.mode]
	key, digest, previous = local_sales._check_receipt(d.actor, d.operation, dt, payload)
	if previous:
		return previous
	local_sales._reserve(key, digest)
	if d.mode in EDITS:
		doc = _edit(d)
	elif d.mode == "photo":
		doc = _photo(d)
	elif d.mode == "remit":
		_require(not get_workflow_name(dt) and d.direction in ("واردة", "صادرة"))
		_require(
			all(
				isinstance(v, str) and v.strip() and len(v) <= 140 and not re.search("[<>]", v)
				for v in (d.sender, d.receiver, d.network, d.reference)
			)
		)
		code = frappe.get_doc("Currency", d.code)
		code.check_permission("read")
		_require(code.enabled)
		doc = frappe.get_doc(
			dict(
				doctype=dt,
				company=d.company,
				posting_date=d.date,
				direction=d.direction,
				network=d.network,
				reference_no=d.reference,
				sender_name=d.sender,
				receiver_name=d.receiver,
				status="قيد المتابعة",
				sent_currency=d.code,
				sent_amount=float(_amount(d.amount)),
				fee=float(_amount(d.fee)) if d.fee else 0,
				fee_currency=d.code,
			)
		).insert()
	else:
		doc = _exchange(d)
		if get_workflow_name(dt, doc):
			from erpnext.accounts.local_approval import hold

			return hold(doc, key, d.operation, d.company)
		doc.check_permission("submit")
		doc.submit()
		actual = frappe.get_all(
			"GL Entry",
			filters={"voucher_type": dt, "voucher_no": doc.name, "is_cancelled": 0},
			fields=["account", "debit", "credit", "debit_in_account_currency", "credit_in_account_currency"],
		)
		_require(len(actual) == 2)
		for r in actual:
			x = d.exchange
			foreign = r.account == x["foreign"]
			side = 1 if foreign == (x["side"] == "collection") else -1
			_require(
				r.account in (x["foreign"], x["base"])
				and Decimal(str(r.debit - r.credit)) == side * Decimal(d.total)
				and Decimal(str(r.debit_in_account_currency - r.credit_in_account_currency))
				== side * Decimal(x["amount"] if foreign else d.total)
			)
	doc.check_permission("read")
	return local_sales.finish_posting(
		key,
		dt,
		doc.name,
		d.operation,
		d.company,
		action="post" if d.mode in ("exchange", "remit") else "master",
	)
