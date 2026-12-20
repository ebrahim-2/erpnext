# License: GNU General Public License v3. See license.txt
"""Explicit, all-or-nothing opening imports using the native document controllers."""

import json
from collections import defaultdict
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import getdate, nowtime

from erpnext.accounts.page.adviser_review.opening_review import _batch, _digest, _file_identity
from erpnext.accounts.pilot_review import manager

CATALOG = {"الأسعار", "الباركود"}
CASH = {"النقد": "Cash", "البنوك": "Bank"}
PARTIES = {"ديون العملاء": "بيع", "مستحقات الموردين": "شراء"}
STOCK = "المخزون الافتتاحي"
TRIAL = "ميزان الافتتاح"
BILLS = "الفواتير المفتوحة"
BATCH = "Opening Master Batch"


def _require(condition, message):
	if not condition:
		frappe.throw(_(message))


def _visible(dt, names, fields, filters=None):
	if not names:
		return {}
	rows = frappe.get_list(
		dt, filters={"name": ["in", sorted(names)], **(filters or {})}, fields=["name", *fields], limit=0
	)
	values = {r.name: r for r in rows}
	_require(set(values) == names, "راجع الرموز والصلاحيات والشركة والسجلات المعطّلة.")
	return values


def _allow(dt, submit=False, edit=False):
	for mode in ["read", "write" if edit else "create"] + (["submit"] if submit else []):
		frappe.has_permission(dt, mode, throw=True)
	_require(
		not get_workflow_name(dt), "يوجد مسار اعتماد. استخدم الاستيراد الأصلي واعتمد المستندات من النظام."
	)


def _plan(company, sheets, posting_date, *, lock=False):
	org = manager(company)
	_require(posting_date and getdate(posting_date) <= getdate(), "اختر تاريخ الافتتاح حتى اليوم.")
	rows, issues, totals = _batch(company, sheets)
	_require(not issues, "صحح الأخطاء في المطابقة أولًا.")
	count = sum(map(len, rows.values()))
	_require(
		count <= 50,
		"الحد ٥٠ سطرًا. اجمع فواتير كل طرف في دفعة واحدة، وافصل الموازين إلى دفعات متوازنة بحسابات مختلفة. إذا تعذّر ذلك استخدم الاستيراد الأصلي.",
	)
	labels = set(rows)
	leaf = dict(company=company, disabled=0, is_group=0)
	day = str(getdate(posting_date))
	temp = None
	if labels <= CATALOG:
		mode = "catalog"
	elif labels == {TRIAL} or labels <= set(CASH):
		mode = "ledger"
	elif labels == {STOCK}:
		mode = "stock"
	elif labels <= set(PARTIES) | {BILLS}:
		mode = "invoice"
	else:
		frappe.throw(
			_(
				"استورد كل مجموعة على حدة: الأسعار والباركود، النقد والبنوك، الذمم والفواتير، المخزون، أو الميزان وحده."
			)
		)
	if mode != "catalog":
		for label, data in rows.items():
			for row in data:
				code = row[-1] if label == STOCK else row[3] if label == BILLS else row[1]
				_require(
					code.upper() == org.default_currency,
					"لعملات غير عملة الشركة استخدم الاستيراد الأصلي مع سعر صرف معتمد.",
				)
		if TRIAL not in rows and (mode != "stock" or org.enable_perpetual_inventory):
			accounts = frappe.get_list(
				"Account",
				filters={**leaf, "account_type": "Temporary", "account_currency": org.default_currency},
				pluck="name",
				limit=2,
			)
			_require(len(accounts) == 1, "حدّد حساب افتتاح مؤقتًا واحدًا بعملة الشركة قبل الاستيراد.")
			temp = accounts[0]

	if mode in ("catalog", "stock"):
		codes = {r[int(label == "الباركود")] for label, data in rows.items() for r in data}
		items = _visible(
			"Item",
			codes,
			["stock_uom", "is_stock_item", "has_serial_no", "has_batch_no", "valuation_method"],
			{"disabled": 0, "has_variants": 0},
		)
		warehouses = {r[1] for r in rows.get(STOCK, [])}
		_visible("Warehouse", warehouses, [], leaf)
		for label, data in rows.items():
			for r in data:
				item = items[r[int(label == "الباركود")]]
				_require(
					item.stock_uom == r[1 if label == "الأسعار" else 2],
					"يلزم استخدام وحدة المخزون نفسها. استورد وحدات التعبئة الأخرى من النظام.",
				)
				if label == STOCK:
					_require(
						item.is_stock_item
						and not item.has_serial_no
						and not item.has_batch_no
						and (item.valuation_method or org.valuation_method) != "Standard Cost"
						and Decimal(r[3]) > 0
						and Decimal(r[4]) > 0,
						"استخدم أصناف مخزون بكميات وتكاليف موجبة دون دفعات أو أرقام تسلسلية أو تكلفة معيارية.",
					)
		if warehouses:
			_allow("Stock Reconciliation", submit=True)
			# Existence only, even if some prior entries are hidden by warehouse permissions.
			occupied = frappe.db.get_values(
				"Stock Ledger Entry",
				filters={
					"company": company,
					"item_code": ["in", list(codes)],
					"warehouse": ["in", list(warehouses)],
					"is_cancelled": 0,
				},
				fieldname=["item_code", "warehouse"],
				as_dict=True,
				for_update=lock,
				order_by=None,
			)
			pairs = {(r[0], r[1]) for r in rows[STOCK]}
			_require(
				not any((r.item_code, r.warehouse) in pairs for r in occupied),
				"توجد حركة سابقة للصنف في المستودع. راجع الرصيد قبل أي تسوية.",
			)
		if "الباركود" in rows:
			_allow("Item", edit=True)
		if prices := rows.get("الأسعار"):
			_allow("Item Price")
			lists = _visible("Price List", {r[2] for r in prices}, ["currency"], {"enabled": 1})
			for _code, _unit, price_list, currency, price in prices:
				_require(
					lists[price_list].currency == currency.upper() and Decimal(price) > 0,
					"راجع العملة والسعر الموجب في قائمة الأسعار.",
				)
			existing = frappe.db.get_values(
				"Item Price",
				filters={"item_code": ["in", list(codes)], "price_list": ["in", list(lists)]},
				fieldname=["item_code", "price_list", "uom"],
				as_dict=True,
				for_update=lock,
				order_by=None,
			)
			keys = {(r[0], r[2], r[1]) for r in prices}
			_require(
				not any(
					(r.item_code, r.price_list, r.uom or items[r.item_code].stock_uom) in keys
					for r in existing
				),
				"يوجد سعر سابق. عدّله يدويًا بعد المراجعة.",
			)
	elif mode == "ledger":
		_allow("Journal Entry", submit=True)
		names = {r[0] for data in rows.values() for r in data}
		accounts = _visible(
			"Account",
			names,
			["account_type", "report_type"],
			{**leaf, "account_currency": org.default_currency},
		)
		for label, data in rows.items():
			for r in data:
				account = accounts[r[0]]
				if label == TRIAL:
					_require(
						account.report_type == "Balance Sheet"
						and account.account_type in (None, "", "Cash", "Bank", "Equity"),
						"لا تستورد الذمم أو المخزون أو الأصول أو حسابات الأرباح والخسائر ضمن الميزان العام. استخدم الأدوات الأصلية.",
					)
				else:
					_require(
						account.account_type == CASH[label] and Decimal(r[2]) > 0,
						"راجع نوع حساب النقد أو البنك والرصيد الموجب.",
					)
		_require(
			not frappe.db.get_value(
				"GL Entry",
				{"company": company, "account": ["in", list(names)], "is_cancelled": 0},
				for_update=lock,
				order_by=None,
			),
			"يوجد حساب له حركات سابقة. راجع الفروق قبل أي قيد إضافي.",
		)
	else:
		for side, dt, field in (
			("بيع", "Sales Invoice", "customer"),
			("شراء", "Purchase Invoice", "supplier"),
		):
			bills = _bills(rows, side)
			if not bills:
				continue
			_allow(dt, submit=True)
			parties = {r[0] for r in bills}
			_visible(field.title(), parties, [], {"disabled": 0})
			_require(all(Decimal(r[2]) > 0 for r in bills), "يجب أن يكون رصيد الفاتورة أو الدين موجبًا.")
			_require(
				not frappe.db.get_value(
					"GL Entry",
					{
						"company": company,
						"party_type": field.title(),
						"party": ["in", list(parties)],
						"is_cancelled": 0,
					},
					for_update=lock,
					order_by=None,
				),
				"توجد حركات سابقة للطرف. راجع الذمم قبل إضافة أرصدة افتتاحية.",
			)
	review = dict(
		mode=mode, day=day, count=count, temporary=temp, currency=org.default_currency, totals=totals
	)
	# Equivalent CSV orderings are the same operation. Keep the acting user and posting context bound.
	review["confirmation"] = _digest(
		[
			frappe.session.user,
			company,
			_file_identity(sheets),
			mode,
			day,
			temp,
			org.default_currency,
			org.cost_center,
		]
	)
	return org, rows, review


def _bills(rows, side):
	bills = [(r[1], r[2], r[4]) for r in rows.get(BILLS, []) if r[0] == side]
	for label, kind in PARTIES.items():
		if kind == side:
			bills.extend((r[0], "", r[2]) for r in rows.get(label, []))
	return bills


def _catalog(rows, day):
	result = []
	codes = defaultdict(list)
	for barcode, code, unit in rows.get("الباركود", []):
		codes[code].append(dict(barcode=barcode, uom=unit))
	for code in sorted(codes):
		item = frappe.get_doc("Item", code, for_update=True)
		item.check_permission("write")
		item.extend("barcodes", codes[code])
		item.save()
		result.append(["باركود", code, item.name])
	for code, unit, price_list, currency, amount in rows.get("الأسعار", []):
		price = frappe.get_doc(
			dict(
				doctype="Item Price",
				item_code=code,
				uom=unit,
				price_list=price_list,
				price_list_rate=amount,
				valid_from=day,
			)
		).insert()
		_require(
			price.currency == currency.upper() and Decimal(str(price.price_list_rate)) == Decimal(amount),
			"اختلفت عملة السعر أو دقته. راجع القائمة.",
		)
		result.append(["سعر", code, price.name])
	return result


def _submit(doc):
	doc.insert()
	doc.check_permission("read")
	doc.check_permission("submit")
	doc.submit()
	doc.reload()
	_require(doc.docstatus == 1, "تعذّر اعتماد المستند. لم تُحفظ الدفعة.")


def _ledger(org, rows, review):
	doc = frappe.new_doc("Journal Entry")
	doc.update(
		dict(
			voucher_type="Opening Entry",
			is_opening="Yes",
			company=org.name,
			posting_date=review["day"],
			user_remark="استيراد أرصدة افتتاحية",
		)
	)
	lines = []
	for label, data in rows.items():
		for row in data:
			lines.append((row[0], Decimal(row[2]), Decimal(row[3]) if label == TRIAL else Decimal(0)))
	if review["temporary"]:
		lines.append((review["temporary"], Decimal(0), sum(r[1] for r in lines)))
	expected = {a: d - c for a, d, c in lines}
	for account, debit, credit in lines:
		doc.append(
			"accounts",
			dict(
				account=account,
				debit_in_account_currency=float(debit),
				credit_in_account_currency=float(credit),
				exchange_rate=1,
			),
		)
	_submit(doc)
	actual = defaultdict(Decimal)
	for row in frappe.get_all(
		"GL Entry",
		filters={
			"voucher_type": doc.doctype,
			"voucher_no": doc.name,
			"is_cancelled": 0,
			"company": org.name,
			"posting_date": review["day"],
			"is_opening": "Yes",
		},
		fields=["account", "debit", "credit"],
	):
		actual[row.account] += Decimal(str(row.debit)) - Decimal(str(row.credit))
	_require(actual == expected, "لم تتطابق القيود مع الملف. راجع دقة المبالغ.")
	return [["قيد افتتاح", "", doc.name]]


def _stock(org, rows, review):
	doc = frappe.new_doc("Stock Reconciliation")
	doc.update(
		dict(
			purpose="Opening Stock",
			company=org.name,
			posting_date=review["day"],
			posting_time=nowtime(),
			set_posting_time=1,
			expense_account=review["temporary"],
			cost_center=org.cost_center,
		)
	)
	expected = {}
	for code, warehouse, _unit, qty, rate, _currency in rows[STOCK]:
		doc.append(
			"items", dict(item_code=code, warehouse=warehouse, qty=float(qty), valuation_rate=float(rate))
		)
		expected[code, warehouse] = (Decimal(qty), Decimal(qty) * Decimal(rate))
	_submit(doc)
	# A reconciliation resets the balance. Its movement quantity can be zero.
	actual = {
		(r.item_code, r.warehouse): (Decimal(str(r.qty_after_transaction)), Decimal(str(r.stock_value)))
		for r in frappe.get_all(
			"Stock Ledger Entry",
			filters={
				"voucher_type": doc.doctype,
				"voucher_no": doc.name,
				"company": org.name,
				"is_cancelled": 0,
				"posting_date": review["day"],
			},
			fields=["item_code", "warehouse", "qty_after_transaction", "stock_value"],
		)
	}
	_require(actual == expected, "لم تتطابق كميات المخزون أو قيمته مع الملف.")
	ledger = frappe.get_all(
		"GL Entry",
		filters={"company": org.name, "voucher_type": doc.doctype, "voucher_no": doc.name, "is_cancelled": 0},
		fields=["account", "debit", "credit"],
	)
	if not review["temporary"]:
		_require(not ledger, "ظهر قيد غير متوقع لمخزون الجرد الدوري. راجع إعدادات الشركة.")
	else:
		value = sum(v for qty, v in expected.values())
		debits = sum(Decimal(str(line.debit)) for line in ledger)
		credits = sum(Decimal(str(line.credit)) for line in ledger)
		offset = sum(
			Decimal(str(line.credit)) - Decimal(str(line.debit))
			for line in ledger
			if line.account == review["temporary"]
		)
		_require(value == debits == credits == offset, "لم تتطابق قيمة المخزون مع قيد الافتتاح المؤقت.")
	return [[STOCK, "", doc.name]]


def _invoices(org, rows, review):
	result = []
	for side, kind in (("بيع", "Sales"), ("شراء", "Purchase")):
		bills = _bills(rows, side)
		if not bills:
			continue
		tool = frappe.new_doc("Opening Invoice Creation Tool")
		tool.update(
			dict(
				company=org.name,
				invoice_type=kind,
				cost_center=org.cost_center,
				create_missing_party=0,
				invoices=[],
			)
		)
		for party, _reference, amount in bills:
			tool.append(
				"invoices",
				dict(
					party=party,
					posting_date=review["day"],
					due_date=review["day"],
					outstanding_amount=float(amount),
					temporary_opening_account=review["temporary"],
					currency=org.default_currency,
					item_name="رصيد افتتاحي",
				),
			)
		# Reuse the native builder. Its background importer commits per invoice, unsuitable for a batch.
		for data, (party, reference, amount) in zip(tool.get_invoices(), bills, strict=True):
			doc = frappe.get_doc(data)
			doc.flags.dont_auto_add_taxes = True
			doc.remarks = "رصيد افتتاحي " + reference
			if kind == "Purchase" and reference:
				doc.bill_no = reference
				doc.bill_date = review["day"]
			_submit(doc)
			_require(
				doc.is_opening == "Yes"
				and not doc.update_stock
				and not doc.taxes
				and doc.currency == org.default_currency
				and doc.party_account_currency == org.default_currency
				and Decimal(str(doc.grand_total)) == Decimal(amount) == Decimal(str(doc.outstanding_amount)),
				"اختلفت الفاتورة عن الرصيد الافتتاحي. راجع العملة والضرائب والدقة.",
			)
			result.append([side, reference or party, doc.name])
	return result


@frappe.whitelist(methods=["POST"])
def preview(company: str, sheets: dict, posting_date: str):
	frappe.only_for("System Manager")
	_org, rows, review = _plan(company, sheets, posting_date)
	return {**review, "details": [[label, *row] for label, data in rows.items() for row in data]}


@frappe.whitelist(methods=["POST"])
def apply(company: str, sheets: dict, posting_date: str, confirmation: str):
	frappe.only_for("System Manager")
	org = frappe.get_doc("Company", company, for_update=True)
	org.check_permission("read")
	key = "opening-" + _digest([company, _file_identity(sheets), posting_date])
	if frappe.db.get_value(BATCH, key, "name", for_update=True):
		log = frappe.get_doc(BATCH, key, for_update=True)
		log.check_permission("read")
		_require(log.owner == frappe.session.user and log.company == company, "راجع مسؤول الدفعة.")
		record = json.loads(log.records)
		_require(record["review"]["confirmation"] == confirmation, "راجع تأكيد الدفعة السابقة.")
		return {"batch": key, "mapping": record["mapping"]}
	org, rows, review = _plan(company, sheets, posting_date, lock=True)
	_require(confirmation and confirmation == review["confirmation"], "تغيّرت الدفعة. أعد المعاينة والموافقة.")
	match review["mode"]:
		case "catalog":
			mapping = _catalog(rows, review["day"])
		case "ledger":
			mapping = _ledger(org, rows, review)
		case "stock":
			mapping = _stock(org, rows, review)
		case "invoice":
			mapping = _invoices(org, rows, review)
	records = json.dumps(dict(review=review, mapping=mapping), ensure_ascii=False)
	frappe.get_doc(dict(doctype=BATCH, company=company, records=records)).insert(
		ignore_permissions=True, set_name=key
	)
	return {"batch": key, "mapping": mapping}
