# License: GNU General Public License v3. See license.txt
"""Validate offline picks, then let native stock controllers create all serial and batch bundles."""

from collections import defaultdict
from decimal import Decimal

import frappe
from frappe import _
from frappe.model import get_permitted_fields
from frappe.query_builder.functions import Lower
from frappe.utils import flt, getdate

from erpnext.controllers.sales_and_purchase_return import get_return_against_item_fields
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos as split_serials
from erpnext.stock.serial_batch_bundle import get_serial_nos
from erpnext.stock.serial_batch_bundle.availability.batches import get_auto_batch_nos

SERIAL = "Serial No"
BATCH = "Batch"
SERIAL_FIELDS = ["item_code", "serial_no", "warehouse", "status", "batch_no", "company"]
BATCH_FIELDS = ["item", "batch_id", "expiry_date", "disabled"]


def _readable(doctype, fields):
	return frappe.has_permission(doctype) and set(fields).issubset(
		get_permitted_fields(doctype, permission_type="read")
	)


def _balances(company, batches, warehouses):
	if not batches or not warehouses:
		return []
	# Use the native batch report calculation, including any pre-bundle ledger entries.
	# All three lists have been restricted by document permissions. Display physical
	# stock, including expired lots that can still be written off by a material issue.
	return get_auto_batch_nos(
		frappe._dict(
			company=company,
			batch_no=list(batches),
			warehouse=list(warehouses),
			for_stock_levels=True,
			ignore_reserved_stock=True,
		)
	)


def catalog(items, company, warehouses, precision, allow_create=False):
	tracked = {i.name: i for i in items if i.has_serial_no or i.has_batch_no}
	if not tracked:
		return items, False
	can_serial = _readable(SERIAL, SERIAL_FIELDS)
	can_batch = _readable(BATCH, BATCH_FIELDS)
	for i in tracked.values():
		i.batches = []
		i.serials = []
	batch_items = [i.name for i in tracked.values() if i.has_batch_no]
	serial_items = [i.name for i in tracked.values() if i.has_serial_no]
	limited = False
	batches = {}
	if can_batch and batch_items:
		rows = frappe.get_list(
			BATCH,
			filters={"item": ["in", batch_items], "disabled": 0},
			fields=["name", *BATCH_FIELDS],
			order_by="modified desc, name",
			limit=5001,
		)
		limited = len(rows) > 5000
		batches = {b.name: b for b in rows[:5000]}
		balances = defaultdict(list)
		for row in _balances(company, batches, warehouses):
			balances[row.batch_no].append((row.warehouse, row.qty))
		for b in batches.values():
			for wh, qty in sorted(balances[b.name] or [("", 0)]):
				tracked[b.item].batches.append(
					{
						"batch": b.name,
						"label": b.batch_id,
						"warehouse": wh,
						"qty": format(Decimal(str(flt(qty, precision))), "f"),
						"expiry": str(b.expiry_date) if b.expiry_date else None,
					}
				)
	if can_serial and serial_items and warehouses:
		rows = frappe.get_list(
			SERIAL,
			filters={
				"item_code": ["in", serial_items],
				"company": company,
				"warehouse": ["in", warehouses],
				"status": "Active",
			},
			fields=SERIAL_FIELDS,
			order_by="modified desc, name",
			limit=20001,
		)
		limited = limited or len(rows) > 20000
		for r in rows[:20000]:
			if not r.batch_no or r.batch_no in batches:
				tracked[r.item_code].serials.append(
					{"serial": r.serial_no, "warehouse": r.warehouse, "batch": r.batch_no or ""}
				)
	return [
		i
		for i in items
		if (not i.has_serial_no or can_serial)
		and (not i.has_batch_no or i.batches or (can_batch and allow_create))
	], limited


def apply(doc, tracking):
	"""Use the controller's supported physical-number fields, never write ledger rows."""
	if tracking and doc.get("is_return"):
		_check_return(doc, tracking)
	for row in doc.items:
		if details := tracking.get(row.item_code):
			if doc.get("is_return"):
				row.serial_and_batch_bundle = None
			row.use_serial_batch_fields = 1
			row.batch_no = details["batch"] or None
			row.serial_no = "\n".join(details["serials"]) or None


def _valid_serial(value):
	return (
		isinstance(value, str)
		and 0 < len(value) <= 140
		and value == value.strip()
		and not any(ch in ",،<>" or ord(ch) < 32 or ord(ch) == 127 for ch in value)
	)


def validate(items, tracking, warehouse, quantities, company, *, inward, issue=False, returning=False):
	"""Only explicitly selected identities may be posted, including after an offline retry."""
	tracked = {i.name: i for i in items if i.has_serial_no or i.has_batch_no}
	if not isinstance(tracking, dict) or set(tracking) != set(tracked):
		frappe.throw(_("راجع أرقام الدفعات والأرقام التسلسلية للأصناف المتتبعة."))
	if not tracked:
		return

	batches, serials = {}, {}
	for code, item in tracked.items():
		row = tracking[code]
		if (
			not isinstance(row, dict)
			or set(row) != {"batch", "serials"}
			or not isinstance(row["batch"], str)
			or len(row["batch"]) > 140
			or bool(item.has_batch_no) != bool(row["batch"])
			or not isinstance(row["serials"], list)
			or bool(item.has_serial_no) != bool(row["serials"])
		):
			frappe.throw(_("راجع بيانات تتبّع الصنف."))
		if item.has_batch_no:
			batches[row["batch"]] = code
		if item.has_serial_no:
			if len(row["serials"]) != abs(quantities[code]):
				frappe.throw(_("أدخل رقمًا تسلسليًا لكل وحدة."))
			for number in row["serials"]:
				if not _valid_serial(number) or (code, number.lower()) in serials:
					frappe.throw(_("تحقّق من الأرقام التسلسلية واحذف الأرقام المكررة."))
				serials[code, number.lower()] = row["batch"]
	if len(serials) > 500:
		frappe.throw(_("لا يمكن إرسال أكثر من ٥٠٠ رقم تسلسلي في الحركة الواحدة."))
	if batches:
		if len(batches) != sum(bool(i.has_batch_no) for i in tracked.values()):
			frappe.throw(_("اختر دفعة تخص الصنف المطلوب."))
		_check_batches(batches, warehouse, company, quantities, inward, issue)
	if serials:
		_check_serials(serials, warehouse, company, inward, returning)


def _check_batches(batches, warehouse, company, quantities, inward, issue):
	if not _readable(BATCH, BATCH_FIELDS):
		raise frappe.PermissionError
	visible = frappe.get_list(BATCH, filters={"name": ["in", list(batches)]}, pluck="name", limit=0)
	if set(visible) != set(batches):
		frappe.throw(_("اختر دفعة متاحة لهذا الصنف."))
	locked = frappe.db.get_values(
		BATCH,
		{"name": ["in", visible]},
		["name", *BATCH_FIELDS],
		for_update=True,
		order_by="name",
		as_dict=True,
	)
	if len(locked) != len(batches):
		frappe.throw(_("تغيّرت بيانات الدفعة. حدّث البيانات وراجع الحركة."))
	for b in locked:
		if b.disabled or b.item != batches[b.name]:
			frappe.throw(_("راجع حالة الدفعة والصنف المرتبط بها."))
		if not issue and b.expiry_date and getdate(b.expiry_date) < getdate():
			frappe.throw(_("انتهت صلاحية الدفعة. سجّل صرف التالف من المخزون."))
	if not inward:
		available = {r.batch_no: Decimal(str(r.qty)) for r in _balances(company, batches, [warehouse])}
		if any(available.get(name, 0) < abs(quantities[code]) for name, code in batches.items()):
			frappe.throw(_("رصيد الدفعة غير كافٍ في المستودع. حدّث البيانات وراجع الكمية."))


def _check_serials(serials, warehouse, company, inward, returning):
	if not _readable(SERIAL, SERIAL_FIELDS):
		raise frappe.PermissionError
	new = inward and not returning
	if new:
		frappe.has_permission(SERIAL, "create", throw=True)
	# Lock physical identities in a fixed order, including rows no longer visible to
	# the operator. Hidden identities can reject a duplicate but are never disclosed.
	table = frappe.qb.DocType(SERIAL)
	records = (
		frappe.qb.from_(table)
		.select(
			table.name,
			table.item_code,
			table.serial_no,
			table.batch_no,
			table.warehouse,
			table.company,
			table.status,
		)
		.where(table.item_code.isin(list({code for code, _ in serials})))
		.where(Lower(table.serial_no).isin(list({number for _, number in serials})))
		.orderby(table.name)
		.for_update()
	).run(as_dict=True)
	found = {
		(r.item_code, r.serial_no.lower()): r
		for r in records
		if (r.item_code, r.serial_no.lower()) in serials
	}
	if new:
		if found:
			frappe.throw(_("رقم تسلسلي مستخدم من قبل. راجع أرقام الوحدات الواردة."))
		return
	if set(found) != set(serials):
		frappe.throw(_("راجع الأرقام التسلسلية المختارة."))
	names = [r.name for r in found.values()]
	visible = frappe.get_list(SERIAL, filters={"name": ["in", names]}, pluck="name", limit=0)
	if set(visible) != set(names):
		raise frappe.PermissionError
	for key, r in found.items():
		if (
			r.company != company
			or (r.batch_no or "") != serials[key]
			or (inward and (r.status != "Delivered" or r.warehouse))
			or (not inward and (r.status != "Active" or r.warehouse != warehouse))
		):
			frappe.throw(_("تغيّر موقع إحدى الوحدات أو حالتها. راجع أرقامها التسلسلية."))


def _bundle_entries(bundles):
	# Only read native children of the authorized voucher's own stock ledger entries.
	grouped = defaultdict(list)
	entries = frappe.get_all(
		"Serial and Batch Entry",
		filters={"parent": ["in", list(bundles)], "parenttype": "Serial and Batch Bundle"},
		fields=["parent", "serial_no", "batch_no", "qty", "warehouse"],
	)
	serial_ids = {r.serial_no for r in entries if r.serial_no}
	numbers = (
		dict(
			frappe.get_all(
				SERIAL, filters={"name": ["in", list(serial_ids)]}, fields=["name", "serial_no"], as_list=True
			)
		)
		if serial_ids
		else {}
	)
	for entry in entries:
		if entry.serial_no:
			entry.number = numbers[entry.serial_no].lower()
		grouped[entry.parent].append(entry)
	return grouped


def _ledger_rows(doctype, name, tracking):
	rows = frappe.get_all(
		"Stock Ledger Entry",
		filters={
			"voucher_type": doctype,
			"voucher_no": name,
			"is_cancelled": 0,
			"item_code": ["in", list(tracking)],
		},
		fields=["warehouse", "item_code", "serial_and_batch_bundle", "actual_qty", "voucher_detail_no"],
	)
	if {r.item_code for r in rows} != set(tracking) or not all(r.serial_and_batch_bundle for r in rows):
		frappe.throw(_("لم يكتمل تسجيل تتبّع المخزون."))
	return rows, _bundle_entries({r.serial_and_batch_bundle for r in rows})


def _credited_serials(doc, rows):
	"""Fetch prior credits for all original lines together, including pre-bundle notes."""
	parent = frappe.qb.DocType(doc.doctype)
	item = frappe.qb.DocType(doc.doctype + " Item")
	reference = get_return_against_item_fields(doc.doctype)
	# As in native return validation, include submitted notes by other users.
	# Only consider original lines on the authorized invoice and never expose the notes.
	previous = (
		frappe.qb.from_(parent)
		.inner_join(item)
		.on(item.parent == parent.name)
		.select(item.item_code, item.serial_and_batch_bundle, item.serial_no)
		.where(parent.return_against == doc.return_against)
		.where(parent.is_return == 1)
		.where(parent.docstatus == 1)
		.where(item[reference].isin([r.voucher_detail_no for r in rows]))
		.run(as_dict=True)
	)
	bundles = [r.serial_and_batch_bundle for r in previous if r.serial_and_batch_bundle]
	legacy = {
		(r.item_code, number.lower())
		for r in previous
		if not r.serial_and_batch_bundle
		for number in split_serials(r.serial_no)
	}
	return set(get_serial_nos(bundles)), legacy


def _check_return(doc, tracking):
	"""Partial returns can select only identities present on the original invoice."""
	if not doc.return_against:
		frappe.throw(_("حدّد الفاتورة الأصلية للمرتجع."))
	frappe.has_permission(doc.doctype, doc=doc.return_against, throw=True)
	rows, entries = _ledger_rows(doc.doctype, doc.return_against, tracking)
	credited, legacy = (
		_credited_serials(doc, rows) if any(p["serials"] for p in tracking.values()) else (set(), set())
	)
	for row in rows:
		pick = tracking[row.item_code]
		original = entries[row.serial_and_batch_bundle]
		requested = {s.lower() for s in pick["serials"]}
		if (
			not original
			or any((r.batch_no or "") != pick["batch"] for r in original)
			or not requested.issubset({r.number for r in original if r.serial_no})
		):
			frappe.throw(_("أعد فقط الأرقام التسلسلية والدفعات الواردة في الفاتورة الأصلية."))
		if requested:
			# A returned unit may have been sold again. Its current Delivered status
			# alone cannot tell us whether this original invoice has already credited it.
			if any(
				r.number in requested and (r.serial_no in credited or (row.item_code, r.number) in legacy)
				for r in original
			):
				frappe.throw(_("سبق إرجاع هذا الرقم التسلسلي على الفاتورة الأصلية."))


def verify(doc, tracking):
	if not tracking:
		return
	rows, entries = _ledger_rows(doc.doctype, doc.name, tracking)
	for row in rows:
		pick = tracking[row.item_code]
		selected = entries[row.serial_and_batch_bundle]
		if (
			not selected
			or any((r.batch_no or "") != pick["batch"] or r.warehouse != row.warehouse for r in selected)
			or sorted(r.number for r in selected if r.serial_no) != sorted(n.lower() for n in pick["serials"])
			or sum(Decimal(str(r.qty)) for r in selected) != Decimal(str(row.actual_qty))
		):
			frappe.throw(_("حركة المخزون لا تطابق الأرقام التسلسلية أو الدفعة المختارة."))
