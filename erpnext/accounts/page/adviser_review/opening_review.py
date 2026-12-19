# License: GNU General Public License v3. See license.txt
"""Read-only checks on staging sheets before an adviser uses native imports."""

import csv
import io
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


def _parse(sheet, text, currencies, base):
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
		if len(values) != len(fields):
			issues.append([line, "عدد الحقول غير صحيح"])
			continue
		row = {k: _clean(v) for k, v in zip(fields, values, strict=True)}
		if any((not v and k != "الهاتف") or v.startswith(("=", "@")) for k, v in row.items()):
			issues.append([line, "بيانات ناقصة أو صيغة غير مقبولة"])
			continue
		key = tuple(" ".join(row[k].casefold().split()) for k in fields[:key_size])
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
		"issues": issues[:100],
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
