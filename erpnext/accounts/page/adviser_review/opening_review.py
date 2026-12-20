# License: GNU General Public License v3. See license.txt
"""Validate opening files and manage reversible imports of master records."""

import csv
import hashlib
import io
import json
import re
from collections import defaultdict
from decimal import Decimal
from unicodedata import normalize

import frappe
from frappe import _

# Each sheet has an explicit natural key, numeric columns and optional currency.
SHEETS = {
	"العملاء": ("رمز العميل,اسم العميل,الهاتف", 1, []),
	"الموردون": ("رمز المورد,اسم المورد,الهاتف", 1, []),
	"الأصناف": ("رمز الصنف,اسم الصنف,وحدة المخزون", 1, []),
	"الباركود": ("الباركود,رمز الصنف,الوحدة", 1, []),
	"الأسعار": ("رمز الصنف,الوحدة,قائمة الأسعار,العملة,السعر", 4, ["السعر"]),
	"المخزون الافتتاحي": (
		"رمز الصنف,المستودع,وحدة المخزون,الكمية,تكلفة الوحدة,العملة",
		2,
		["الكمية", "تكلفة الوحدة"],
	),
	"ديون العملاء": ("رمز العميل,العملة,المبلغ", 2, ["المبلغ"]),
	"مستحقات الموردين": ("رمز المورد,العملة,المبلغ", 2, ["المبلغ"]),
	"النقد": ("الحساب,العملة,المبلغ", 1, ["المبلغ"]),
	"البنوك": ("الحساب,العملة,المبلغ", 1, ["المبلغ"]),
	"الفواتير المفتوحة": ("نوع الفاتورة,رمز الطرف,رقم الفاتورة,العملة,المبلغ", 3, ["المبلغ"]),
	"ميزان الافتتاح": ("الحساب,العملة,مدين,دائن", 1, ["مدين", "دائن"]),
}
DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫", "01234567890123456789.")


def _clean(value):
	return normalize("NFKC", value).translate(DIGITS).strip()


def _key(value):
	return " ".join(_clean(value).casefold().split())


def _parse(sheet, text, currencies, base, *, parsed=None):
	header, key_size, numbers = SHEETS[sheet]
	fields = header.split(",")
	reader = csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True)
	if next(reader, None) != fields:
		frappe.throw(_("استخدم عناوين النموذج بالترتيب نفسه."))
	seen = {}
	totals = defaultdict(lambda: defaultdict(Decimal))
	issues = []
	count = 0
	for line, values in enumerate(reader, 2):
		if not any(v.strip() for v in values):
			continue
		count += 1
		if count > 10000:
			frappe.throw(_("قسّم الملف إلى ملفات لا تتجاوز ١٠٠٠٠ سجل."))
		cleaned = [_clean(v) for v in values]
		if parsed is not None:
			parsed.append((line, cleaned))
		if len(values) != len(fields):
			issues.append([line, "عدد الحقول غير صحيح"])
			continue
		row = dict(zip(fields, cleaned, strict=True))
		if any((not v and k != "الهاتف") or v.startswith(("=", "@")) for k, v in row.items()):
			issues.append([line, "بيانات ناقصة أو صيغة غير مقبولة"])
			continue
		key = tuple(_key(row[k]) for k in fields[:key_size])
		if key in seen:
			issues.append([line, f"مكرر مع السطر {seen[key]}"])
			continue
		seen[key] = line
		code = row.get("العملة", "").upper()
		if "العملة" in row and (
			code not in currencies or (sheet in ("ميزان الافتتاح", "المخزون الافتتاحي") and code != base)
		):
			issues.append([line, "تحقّق من رمز العملة المفعّلة. استخدم عملة الشركة للميزان وتكلفة المخزون."])
			continue
		if "نوع الفاتورة" in row and row["نوع الفاتورة"] not in ("بيع", "شراء"):
			issues.append([line, "نوع الفاتورة بيع أو شراء"])
			continue
		if any(not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", row[k]) for k in numbers):
			issues.append([line, "راجع المبلغ أو الكمية واكتب الأرقام دون فواصل الآلاف"])
			continue
		amounts = {k: Decimal(row[k]) for k in numbers}
		if "مدين" in row and bool(amounts["مدين"]) == bool(amounts["دائن"]):
			issues.append([line, "ضع مبلغًا في جانب واحد فقط وصفرًا في الآخر"])
			continue
		if "الكمية" in row:
			totals[code]["قيمة المخزون"] += amounts["الكمية"] * amounts["تكلفة الوحدة"]
		elif "المبلغ" in row:
			totals[code][row.get("نوع الفاتورة", "المبلغ")] += amounts["المبلغ"]
		elif "مدين" in row:
			for side, value in amounts.items():
				totals[code][side] += value
	if not count:
		frappe.throw(_("الملف فارغ."))
	if sheet == "ميزان الافتتاح" and totals[base]["مدين"] != totals[base]["دائن"]:
		issues.append([0, "ميزان الافتتاح غير متوازن"])
	return {
		"count": count,
		"errors": len(issues),
		"issues": issues if parsed is not None else issues[:100],
		"totals": [
			[code, label, format(n, "f")] for code, values in totals.items() for label, n in values.items()
		],
	}


@frappe.whitelist()
def templates():
	frappe.only_for(("Accounts Manager", "System Manager"))
	return {label: spec[0] for label, spec in SHEETS.items()}


@frappe.whitelist(methods=["POST"])
def preview(company: str, sheet: str, text: str):
	frappe.only_for(("Accounts Manager", "System Manager"))
	doc = frappe.get_doc("Company", company)
	doc.check_permission("read")
	if doc.is_group or sheet not in SHEETS or len(text.encode()) > 2000000:
		frappe.throw(_("اختر شركة ونموذجًا وملفًا لا يتجاوز مليوني بايت."))
	currencies = frappe.get_list("Currency", filters={"enabled": 1}, pluck="name", limit=0)
	try:
		return _parse(sheet, text, currencies, doc.default_currency)
	except csv.Error:
		frappe.throw(_("تعذّرت قراءة الملف. احفظه بصيغة CSV بترميز UTF-8."))


MASTERS = {
	"العملاء": ("Customer", "customer_name"),
	"الموردون": ("Supplier", "supplier_name"),
	"الأصناف": ("Item", "item_name"),
}


def _size_check(sheets):
	if (
		not sheets
		or not set(sheets) <= set(SHEETS)
		or any(not isinstance(t, str) or len(t.encode()) > 2000000 for t in sheets.values())
		or sum(len(t.encode()) for t in sheets.values()) > 8000000
	):
		frappe.throw(
			_("اختر شركة وملفات بأسماء النماذج الأصلية. الحد مليونا بايت للملف وثمانية ملايين للمجموعة.")
		)


def _digest(value):
	return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _file_identity(sheets):
	"""Row order and line endings do not make a new import. Preserve the header and duplicate rows."""
	_size_check(sheets)
	data = {}
	try:
		for label, text in sheets.items():
			reader = csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True)
			header = next(reader, None)
			lines = []
			for row in reader:
				if not any(v.strip() for v in row):
					continue
				if len(lines) >= 200 or len(row) != len(SHEETS[label][0].split(",")):
					frappe.throw(_("راجع عدد السجلات والأعمدة قبل الاستيراد."))
				lines.append([_clean(v) for v in row])
			data[label] = (header, sorted(lines))
	except csv.Error:
		frappe.throw(_("تعذّرت قراءة ملف الافتتاح. راجع الفواصل والاقتباسات."))
	return _digest(data)


def _batch(company, sheets):
	from erpnext.accounts.pilot_review import manager

	doc = manager(company)
	if doc.is_group:
		frappe.throw(_("اختر شركة وليست مجموعة."))
	_size_check(sheets)
	currencies = frappe.get_list("Currency", filters={"enabled": 1}, pluck="name", limit=0)
	rows = {}
	line_numbers = {}
	issues = []
	totals = []
	for label, text in sheets.items():
		parsed = []
		try:
			result = _parse(label, text, currencies, doc.default_currency, parsed=parsed)
		except csv.Error:
			frappe.throw(_("تعذّرت قراءة الملف. احفظه بصيغة CSV بترميز UTF-8."))
		issues.extend([label, n, msg] for n, msg in result["issues"])
		totals.extend([label, *t] for t in result["totals"])
		rows[label] = [row for _, row in parsed]
		line_numbers[label] = [number for number, _ in parsed]
	if issues:
		return rows, issues, totals

	def numbered(label):
		return zip(line_numbers.get(label, []), rows.get(label, []), strict=True)

	ids = {k: {r[0] for r in rows.get(k, [])} for k in MASTERS}
	refs = {
		"العملاء": ["ديون العملاء"],
		"الموردون": ["مستحقات الموردين"],
		"الأصناف": ["الأسعار", "المخزون الافتتاحي", "الباركود"],
	}
	for label, (dt, field) in MASTERS.items():
		requested = set(ids[label])
		for other in refs[label]:
			requested.update(row[int(other == "الباركود")] for row in rows.get(other, []))
		requested.update(
			row[1]
			for row in rows.get("الفواتير المفتوحة", [])
			if label == ("العملاء" if row[0] == "بيع" else "الموردون")
		)
		if not requested:
			continue
		names = [r[1] for r in rows.get(label, [])]
		existing = frappe.get_list(
			dt,
			or_filters=[["name", "in", list(requested)], [field, "in", names or [""]]],
			fields=["name", field],
			limit=0,
		)
		live = {_key(r.name) for r in existing}
		known = {_key(r[field] or "") for r in existing}
		for i, row in numbered(label):
			if _key(row[0]) in live or (dt != "Item" and _key(row[1]) in known):
				issues.append([label, i, "الرمز أو الاسم موجود مسبقًا"])
			known.add(_key(row[1]))
		available = live | {_key(code) for code in ids[label]}
		for missing in sorted(code for code in requested if _key(code) not in available):
			issues.append([label, 0, "رمز غير موجود أو غير متاح · " + missing])
	if rows.get("الباركود"):
		frappe.has_permission("Item", "read", throw=True)
		# Flag collisions without disclosing the linked item.
		existing = set(
			frappe.get_all(
				"Item Barcode", filters={"barcode": ["in", [r[0] for r in rows["الباركود"]]]}, pluck="barcode"
			)
		)
		for i, r in numbered("الباركود"):
			if r[0] in existing:
				issues.append(["الباركود", i, "باركود مستخدم"])
	for side, label in (("بيع", "ديون العملاء"), ("شراء", "مستحقات الموردين")):
		debts = {(_key(r[0]), r[1].upper()) for r in rows.get(label, [])}
		for i, (kind, party, _number, code, _amount) in numbered("الفواتير المفتوحة"):
			if side == kind and (_key(party), code.upper()) in debts:
				issues.append(["الفواتير المفتوحة", i, "راجع تكرار الدين مع " + label])
	cash = {_key(r[0]) for r in rows.get("النقد", [])}
	for i, row in numbered("البنوك"):
		if _key(row[0]) in cash:
			issues.append(["البنوك", i, "الحساب مكرر في النقد"])
	if rows.get("ميزان الافتتاح"):
		ledger = defaultdict(Decimal)
		for r in frappe.get_list(
			"GL Entry",
			filters={"company": company, "is_cancelled": 0, "is_opening": "Yes"},
			fields=["account", "debit", "credit"],
			limit=0,
		):
			ledger[r.account] += Decimal(str(r.debit)) - Decimal(str(r.credit))
		for account, debit_currency, debit, credit in rows["ميزان الافتتاح"]:
			diff = Decimal(debit) - Decimal(credit) - ledger.pop(account, Decimal(0))
			if diff:
				totals.append(["فرق الافتتاح عن الدفتر المتاح", debit_currency, account, str(diff)])
		for account, value in ledger.items():
			if value:
				totals.append(["حساب إضافي في دفتر الافتتاح", doc.default_currency, account, str(value)])
	return rows, issues, totals


@frappe.whitelist(methods=["POST"])
def review_batch(company: str, sheets: dict):
	rows, issues, totals = _batch(company, sheets)
	return dict(count=sum(map(len, rows.values())), errors=len(issues), issues=issues[:100], totals=totals)


@frappe.whitelist(methods=["POST"])
def import_masters(company: str, sheets: dict, groups: dict):
	frappe.only_for("System Manager")
	frappe.get_doc("Company", company, for_update=True).check_permission("read")
	for label in sorted(sheets):
		if label in MASTERS:
			dt = MASTERS[label][0]
			frappe.has_permission(dt, "create", throw=True)
			frappe.has_permission(dt, "read", throw=True)
			frappe.db.get_value("DocType", dt, "name", for_update=True)
	prefix = "masters-" + _digest([company, frappe.session.user, _file_identity(sheets), groups])
	previous = frappe.get_query(
		"Opening Master Batch",
		fields=["name", "records", "reverted"],
		filters={"name": ["like", prefix + "-%"], "company": company, "owner": frappe.session.user},
		ignore_permissions=False,
		for_update=True,
		order_by="creation desc",
		limit=1,
	).run(as_dict=True)
	if previous and not previous[0].reverted:
		return {"batch": previous[0].name, "mapping": [r[:3] for r in json.loads(previous[0].records)]}
	# A deliberate undo permits a new import. Retries of the current generation share the key.
	key = prefix + "-" + (_digest(previous[0].name)[:16] if previous else "initial")
	rows, issues, _totals = _batch(company, sheets)
	if issues or not set(rows) <= set(MASTERS) or sum(map(len, rows.values())) > 200:
		frappe.throw(_("راجع الأخطاء واختر حتى ٢٠٠ سجل من العملاء والموردين والأصناف فقط."))
	records = []
	for label, data in rows.items():
		dt, field = MASTERS[label]
		for code, name, value in data:
			doc = frappe.new_doc(dt)
			doc.set(field, name)
			if dt == "Item":
				doc.update(dict(item_code=code, stock_uom=value, item_group=groups.get("item_group")))
			elif dt == "Customer":
				doc.update(
					dict(
						customer_group=groups.get("customer_group"),
						territory=groups.get("territory"),
						mobile_no=value,
						customer_type="Company",
					)
				)
			else:
				doc.update(
					dict(
						supplier_group=groups.get("supplier_group"), mobile_no=value, supplier_type="Company"
					)
				)
			doc.insert()
			records.append([dt, code, doc.name, str(doc.modified)])
	batch = frappe.get_doc(
		dict(doctype="Opening Master Batch", company=company, records=json.dumps(records, ensure_ascii=False))
	).insert(ignore_permissions=True, set_name=key)
	return {"batch": batch.name, "mapping": [r[:3] for r in records]}


@frappe.whitelist(methods=["POST"])
def undo_masters(company: str, batch: str):
	frappe.only_for("System Manager")
	frappe.get_doc("Company", company).check_permission("read")
	log = frappe.get_doc("Opening Master Batch", batch, for_update=True)
	log.check_permission("read")
	if log.company != company or log.reverted:
		frappe.throw(_("راجع الشركة والدفعة."))
	records = json.loads(log.records)
	if not isinstance(records, list):
		frappe.throw(
			_("هذه دفعة تشغيلية. راجع المستندات الأصلية مع المحاسب ولا تحذفها كتراجع عن سجلات أساسية.")
		)
	# Validate and lock the full batch before running any individual deletion hooks.
	grouped = defaultdict(dict)
	for dt, _code, name, modified in records:
		if dt not in {v[0] for v in MASTERS.values()}:
			frappe.throw(_("راجع الشركة والدفعة."))
		grouped[dt][name] = modified
	for dt, expected in sorted(grouped.items()):
		current = frappe.get_query(
			dt,
			fields=["name", "modified"],
			filters={"name": ["in", list(expected)]},
			ignore_permissions=False,
			for_update=True,
			order_by="name",
		).run(as_dict=True)
		if {row.name: str(row.modified) for row in current} != expected:
			frappe.throw(_("تغيّر سجل بعد الاستيراد. أوقف التراجع."))
	for dt, _code, name, _modified in reversed(records):
		frappe.delete_doc(dt, name, ignore_missing=False)
	log.db_set("reverted", 1)
	return batch
