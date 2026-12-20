# License: GNU General Public License v3. See license.txt
"""Bounded, read-only activity for an encrypted work profile."""

import json
from decimal import Decimal

import frappe
from frappe.model import get_permitted_fields

# Amount and its currency are an inseparable pair. None means company currency.
VOUCHERS = {
	"Sales Invoice": ("grand_total", "currency"),
	"Purchase Invoice": ("grand_total", "currency"),
	"Payment Entry": ("paid_amount", "paid_from_account_currency"),
	"Journal Entry": ("total_debit", None),
	"Quotation": ("grand_total", "currency"),
	"Sales Order": ("grand_total", "currency"),
	"Purchase Order": ("grand_total", "currency"),
	"Delivery Note": ("grand_total", "currency"),
	"Purchase Receipt": ("grand_total", "currency"),
	"Stock Entry": ("total_incoming_value", None),
	"Stock Reconciliation": ("difference_amount", None),
	"Remittance Record": ("sent_amount", "sent_currency"),
	"Cashbox Close": ("counted_amount", "currency"),
}
LINKS = {"payment_entry": "Payment Entry", "fee_entry": "Journal Entry", "purchase_order": "Purchase Order"}
REFERENCES = {
	"Payment Entry": ("references", "Payment Entry Reference", "reference_doctype"),
	"Journal Entry": ("accounts", "Journal Entry Account", "reference_type"),
}
TRACKED = {
	"docstatus",
	"workflow_state",
	"status",
	"posting_date",
	"due_date",
	"transaction_date",
	"received_on",
	"follow_up_date",
	"base_grand_total",
	"base_paid_amount",
	"total_debit",
	"total_incoming_value",
	"difference_amount",
}


def _visible(doctype, parent=None):
	fields = set(
		get_permitted_fields(doctype, parenttype=parent, permission_type="read", ignore_virtual=True)
	)
	return fields.difference(df.fieldname for df in frappe.get_meta(doctype).get_masked_fields(parent))


def _link(rows, source, target):
	# Never reveal identifiers from a linked document outside the permitted window.
	if source not in rows or target not in rows or source == target:
		return
	for key, peer in ((source, target), (target, source)):
		links = rows[key]["links"]
		if peer not in links and len(links) < 10:
			links.append(peer)


def _references(rows):
	for dt, (table, child, field) in REFERENCES.items():
		names = [name for kind, name in rows if kind == dt]
		if not names:
			continue
		# Table controls are excluded from get_permitted_fields. Check the table's
		# own read level as well as both child columns and parent document access.
		meta = frappe.get_meta(dt)
		control = meta.get_field(table)
		if (
			not control
			or control.options != child
			or control.permlevel not in meta.get_permlevel_access("read")
		):
			continue
		if not {field, "reference_name"}.issubset(_visible(child, dt)):
			continue
		for link in frappe.get_list(
			child,
			parent_doctype=dt,
			filters={"parenttype": dt, "parentfield": table, "parent": ["in", names]},
			fields=["parent", field, "reference_name"],
			order_by="parent, idx",
			limit=300,
		):
			_link(rows, (dt, link.parent), (link.get(field), link.reference_name))


def _changes(raw, fields):
	try:
		diff = json.loads(raw)
	except (ValueError, TypeError):
		return []
	changed = diff.get("changed") if isinstance(diff, dict) else None
	if not isinstance(changed, list):
		return []
	result = []
	for item in changed:
		if not isinstance(item, list) or len(item) < 3 or not isinstance(item[0], str):
			continue
		field, old, new = item[:3]
		if field == "company":
			return []
		if field not in fields or field not in TRACKED:
			continue
		if all(v is None or (isinstance(v, str | int | float) and len(str(v)) <= 80) for v in (old, new)):
			result.append([field, old, new])
	return result[:6]


def _versions(rows, visible, actor):
	if not rows or not frappe.has_permission("Version", "read"):
		return
	if not {"ref_doctype", "docname", "data"}.issubset(_visible("Version")):
		return
	for version in frappe.get_list(
		"Version",
		filters={
			"owner": actor,
			"ref_doctype": ["in", sorted({dt for dt, name in rows})],
			"docname": ["in", sorted({name for dt, name in rows})],
		},
		fields=["ref_doctype", "docname", "creation", "data"],
		order_by="creation desc, name",
		limit=120,
	):
		key = version.ref_doctype, version.docname
		if key not in rows or len(rows[key]["changes"]) >= 4:
			continue
		if changes := _changes(version.data, visible[key[0]]):
			rows[key]["changes"].append({"at": str(version.creation), "fields": changes})


def snapshot(company, currency):
	"""Called only after the company's ledger access check in local_sales.snapshot."""
	actor = frappe.session.user
	rows, visible, links = {}, {}, []
	for dt, (amount, code) in VOUCHERS.items():
		if not frappe.has_permission(dt, "read"):
			continue
		fields = visible[dt] = _visible(dt)
		if "company" not in fields:
			continue
		wanted = {"customer", "supplier", "party", "return_against", "workflow_state", *LINKS}
		if dt == "Remittance Record":
			wanted.add("status")
		if amount in fields and (not code or code in fields):
			wanted.add(amount)
			if code:
				wanted.add(code)
		for doc in frappe.get_list(
			dt,
			filters={"company": company, "owner": actor},
			fields=["name", "modified", "docstatus", *sorted(fields & wanted)],
			order_by="modified desc, name",
			limit=15,
		):
			key = dt, doc.name
			row = rows[key] = {
				"doctype": dt,
				"name": doc.name,
				"at": str(doc.modified),
				"status": doc.get("workflow_state") or doc.get("status") or doc.docstatus,
				"party": doc.get("party") or doc.get("customer") or doc.get("supplier"),
				"links": [],
				"changes": [],
			}
			unit = doc.get(code) if code else currency
			if unit and doc.get(amount) is not None:
				row.update(currency=unit, amount=format(Decimal(str(doc.get(amount))), "f"))
			for field, target in {**LINKS, "return_against": dt}.items():
				if doc.get(field):
					links.append((key, (target, doc.get(field))))
	for source, target in links:
		_link(rows, source, target)
	_references(rows)
	_versions(rows, visible, actor)
	return sorted(rows.values(), key=lambda r: r["at"], reverse=True)
