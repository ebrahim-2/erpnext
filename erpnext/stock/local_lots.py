# License: GNU General Public License v3. See license.txt
"""Replay locally named batches and verify the physical scope of tracked stock counts."""

import re
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import getdate, today

from erpnext.selling.local_sales import _check_receipt, _company, _reserve, finish_posting
from erpnext.stock import local_tracking
from erpnext.stock.doctype.batch.batch import batch_id_exists
from erpnext.stock.local_tracking import BATCH, BATCH_FIELDS


def can_create():
	return (
		local_tracking._readable(BATCH, BATCH_FIELDS)
		and frappe.has_permission(BATCH, "create")
		and not get_workflow_name(BATCH)
	)


def _date(value):
	return re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) and str(getdate(value)) == value


@frappe.whitelist(methods=["POST"])
def create(payload: dict):
	"""Return the native batch identifier. Later vouchers use the identifier, never the label."""
	from erpnext.stock.local_inventory import ITEM_FILTERS, can_access

	data = frappe._dict(payload)
	if data.actor != frappe.session.user or not can_access() or not can_create():
		raise frappe.PermissionError
	if (
		set(data) != {"task", "actor", "company", "currency", "operation", "date", "item", "label", "expiry"}
		or data.task != "batch"
		or not all(isinstance(v, str) and (v or k == "expiry") for k, v in data.items())
		or data.label.strip() != data.label
		or len(data.label) > 140
		or re.search(r"[<>\x00-\x1f\x7f]", data.label)
	):
		frappe.throw(_("راجع بيانات الدفعة."))
	company = _company(data.company)
	key, digest, previous = _check_receipt(data.actor, data.operation, BATCH, payload)
	if previous:
		return previous
	item = frappe.get_doc("Item", data.item, for_update=True)
	item.check_permission("read")
	if (
		company.is_group
		or company.default_currency != data.currency
		or not item.has_batch_no
		or any(item.get(k) != v for k, v in ITEM_FILTERS.items())
	):
		frappe.throw(_("راجع الشركة والصنف المرتبط بالدفعة."))
	if (
		not _date(data.date)
		or data.date > today()
		or (item.has_expiry_date and not data.expiry)
		or (data.expiry and (not _date(data.expiry) or data.expiry < today()))
	):
		frappe.throw(_("راجع تاريخ الإنتاج وانتهاء الصلاحية."))
	if batch_id_exists(item.name, data.label):
		frappe.throw(_("رقم الدفعة مستخدم من قبل لهذا الصنف."))
	_reserve(key, digest)
	doc = frappe.new_doc(BATCH)
	doc.flags.company = company.name
	doc.update(
		{
			"item": item.name,
			"batch_id": data.label,
			"manufacturing_date": data.date,
			"expiry_date": data.expiry or None,
		}
	)
	doc.insert()
	doc.check_permission("read")
	if (
		doc.item != data.item
		or doc.batch_id != data.label
		or doc.disabled
		or str(doc.manufacturing_date) != data.date
		or str(doc.expiry_date or "") != data.expiry
	):
		frappe.throw(_("تغيّرت بيانات الدفعة. راجعها قبل متابعة العمل."))
	return finish_posting(key, BATCH, doc.name, data.operation, company.name)


def _serials(numbers, qty, item, batch):
	if (
		not isinstance(numbers, list)
		or len(numbers) > 500
		or len(numbers) != (qty if item.has_serial_no else 0)
		or not all(local_tracking._valid_serial(n) for n in numbers)
	):
		frappe.throw(_("أدخل رقمًا تسلسليًا لكل وحدة، حتى ٥٠٠ وحدة."))
	result = {(item.name, n.lower()): batch for n in numbers}
	if len(result) != len(numbers):
		frappe.throw(_("تحقّق من الأرقام التسلسلية واحذف الأرقام المكررة."))
	return result


def validate_count(data, item, qty):
	"""A single batch is counted in isolation while the offline Bin projection remains absolute."""
	from erpnext.stock.local_inventory import _number, _precise

	pick, prior = data.tracking, data.count_before
	if (
		not isinstance(prior, dict)
		or set(prior) != {"qty", "serials"}
		or not isinstance(pick, dict)
		or set(pick) != {"batch", "serials"}
		or not isinstance(pick["batch"], str)
		or len(pick["batch"]) > 140
		or bool(pick["batch"]) != bool(item.has_batch_no)
	):
		frappe.throw(_("راجع بيانات الجرد والدفعة."))
	batch = pick["batch"]
	before = _number(data.before, zero=True)
	old = _number(prior["qty"], zero=True)
	counted = qty - before + old
	if old > before or counted < 0 or (not batch and old != before):
		frappe.throw(_("راجع كمية الدفعة ورصيد المستودع."))
	old_serials = _serials(prior["serials"], old, item, batch)
	new_serials = _serials(pick["serials"], counted, item, batch)
	if old == counted and old_serials == new_serials:
		frappe.throw(_("الكمية الفعلية مطابقة للرصيد. لا حاجة للتسوية."))
	if batch:
		local_tracking._check_batches(
			{batch: item.name}, data.warehouse, data.company, {item.name: old}, inward=True, issue=False
		)
		rows = local_tracking._balances(data.company, [batch], [data.warehouse])
		actual = sum((Decimal(str(r.qty)) for r in rows if r.batch_no == batch), Decimal(0))
		if _precise(actual, frappe.get_precision("Bin", "actual_qty")) != old:
			frappe.throw(_("تغيّر رصيد الدفعة. حدّث البيانات وراجع الجرد."))
	if old_serials:
		local_tracking._check_serials(old_serials, data.warehouse, data.company, False, False)
	if added := {k: b for k, b in new_serials.items() if k not in old_serials}:
		local_tracking._check_serials(added, data.warehouse, data.company, True, False)
	return counted


def verify_count(doc, data, counted):
	"""Native reconciliation removes the old scope and receives the counted scope as separate bundles."""
	rows, entries = local_tracking._ledger_rows(doc.doctype, doc.name, {data.item})
	expected = {}
	old = Decimal(data.count_before["qty"])
	if old:
		expected[-old] = data.count_before["serials"]
	if counted:
		expected[counted] = data.tracking["serials"]
	for row in rows:
		qty = Decimal(str(row.actual_qty))
		numbers = expected.pop(qty, None)
		selected = entries[row.serial_and_batch_bundle]
		if (
			numbers is None
			or row.warehouse != data.warehouse
			or not selected
			or any(
				(r.batch_no or "") != data.tracking["batch"] or r.warehouse != row.warehouse for r in selected
			)
			or sorted(r.number for r in selected if r.serial_no) != sorted(n.lower() for n in numbers)
			or sum(Decimal(str(r.qty)) for r in selected) != qty
		):
			frappe.throw(_("حركة الجرد لا تطابق الأرقام التسلسلية أو الدفعة المختارة."))
	if expected:
		frappe.throw(_("لم يكتمل تسجيل جرد المخزون."))
