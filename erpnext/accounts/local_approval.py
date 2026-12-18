# License: GNU General Public License v3. See license.txt
"""Cache permitted workflow actions and replay the user's decision against the exact reviewed draft."""

import hashlib
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.document import get_docs
from frappe.model.workflow import (
	get_transitions,
	get_workflow,
	get_workflow_names,
	has_approval_access,
	run_workflow_transition,
)
from frappe.utils import getdate

from erpnext.selling import local_sales

TYPES = {
	"Sales Invoice": "sale",
	"Purchase Invoice": "purchase",
	"Journal Entry": "journal",
	"Payment Entry": "payment",
	"Stock Entry": "inventory",
	"Stock Reconciliation": "count",
}


def policy(doctype):
	names = get_workflow_names(doctype)
	if not names:
		return None
	versions = [(w.name, str(w.modified)) for w in (frappe.get_cached_doc("Workflow", n) for n in names)]
	return hashlib.sha256(frappe.as_json(versions).encode()).hexdigest()


def hold(doc, key, operation, company, action="post"):
	if doc.docstatus != 0 or doc.company != company or not get_workflow(doc.doctype, doc):
		frappe.throw(_("راجع حالة المستند قبل إرساله للموافقة."))
	doc.check_permission("read")
	ack = local_sales.finish_posting(key, doc.doctype, doc.name, operation, company, action=action)
	ack["waiting"] = True
	return ack


def _workflow_label(value):
	# Custom workflow names are user data. Translate only known states and actions.
	if frappe.local.lang == "ar":
		return {
			"Approved": "معتمد",
			"Rejected": "مرفوض",
			"Pending": "قيد المراجعة",
			"Submitted": "معتمد",
			"Approve": "موافقة",
			"Reject": "رفض",
			"Review": "مراجعة",
			"Submit": "اعتماد",
		}.get(value, _(value))
	return _(value)


def _actions(doc, workflow):
	return [
		dict(
			action=t.action,
			label=_workflow_label(t.action),
			target=t.next_state,
			target_label=_workflow_label(t.next_state),
		)
		for t in get_transitions(doc, workflow)
		if has_approval_access(frappe.session.user, doc, t)
	]


def _amount(value):
	return format(Decimal(str(value or 0)), "f")


def _summary(doc, workflow, actions):
	# Include line-level context for the approver. Only copy readable fields. No condition
	# expressions, hidden account details, scripts or entire business documents on the device.
	visible = doc.copy_with_fieldlevel_read_permissions()
	if visible.doctype == "Journal Entry":
		lines = [
			[
				r.account,
				r.party,
				_("Debit") if r.debit_in_account_currency else _("Credit"),
				_amount(r.debit_in_account_currency or r.credit_in_account_currency),
				r.account_currency,
			]
			for r in visible.accounts
		]
		value = visible.total_debit
	elif visible.doctype == "Payment Entry":
		lines = [
			[
				visible.paid_from,
				_amount(visible.paid_amount),
				visible.paid_from_account_currency,
				visible.paid_to,
				_amount(visible.received_amount),
				visible.paid_to_account_currency,
			]
		]
		lines.extend([[r.reference_name, _amount(r.allocated_amount)] for r in visible.references])
		value = visible.paid_amount
	else:
		lines = [
			[
				r.item_name or r.item_code,
				_amount(r.qty),
				_(r.get("uom")) if r.get("uom") else None,
				_amount(r.get("amount") or r.get("valuation_rate")),
				r.get("warehouse") or r.get("s_warehouse"),
				r.get("t_warehouse"),
			]
			for r in visible.items
		]
		value = (
			visible.get("grand_total")
			or visible.get("total_incoming_value")
			or visible.get("difference_amount")
		)
	return dict(
		doctype=doc.doctype,
		name=doc.name,
		modified=str(doc.modified),
		state=doc.get(workflow.workflow_state_field),
		title=_(doc.doctype),
		date=str(visible.posting_date),
		party=visible.get("customer")
		or visible.get("supplier")
		or visible.get("party")
		or visible.get("user_remark"),
		amount=_amount(value),
		currency=visible.get("currency")
		or visible.get("paid_from_account_currency")
		or visible.get("company_currency"),
		lines=lines,
		actions=actions,
	)


def snapshot(company, pending):
	# Only receipt IDs from this user can identify workflow requests from this profile.
	if not all(isinstance(op, str) for op in pending):
		frappe.throw(_("Invalid request ID"))
	keys = {local_sales._operation_key(frappe.session.user, op): op for op in pending if isinstance(op, str)}
	receipts = (
		frappe.get_all(
			local_sales.RECEIPT,
			filters={"name": ["in", list(keys)], "company": company, "action": ["in", ["post", "reverse"]]},
			fields=["name", "voucher_type", "invoice_id"],
		)
		if keys
		else []
	)
	items, rules, statuses = [], {}, {}
	for dt, kind in TYPES.items():
		stamp = policy(dt)
		if stamp:
			rules[kind] = stamp
		if not frappe.has_permission(dt, "read"):
			continue
		linked = {r.invoice_id: keys[r.name] for r in receipts if r.voucher_type == dt}
		if linked:
			for r in frappe.get_list(
				dt,
				filters={"company": company, "name": ["in", list(linked)]},
				fields=["name", "docstatus"],
				limit=0,
			):
				statuses[linked[r.name]] = r.docstatus
		if not stamp:
			continue
		names = frappe.get_list(
			dt,
			filters={"company": company, "docstatus": 0},
			pluck="name",
			order_by="modified desc, name",
			limit=100,
		)
		# Always return the terminal outcome of a request from this device, even
		# when its draft has fallen outside the window of recent approval actions.
		requested = [name for name, op in linked.items() if statuses.get(op) == 0]
		candidates = list(dict.fromkeys([*names, *requested]))
		if not candidates:
			continue
		for doc in get_docs(dt, filters={"name": ["in", candidates]}, order_by="modified desc, name"):
			workflow = get_workflow(dt, doc)
			if not workflow or not doc.get(workflow.workflow_state_field) or not doc.has_permission("read"):
				continue
			if doc.name in linked and not any(
				t.state == doc.get(workflow.workflow_state_field) for t in workflow.transitions
			):
				statuses[linked[doc.name]] = "closed"
			if doc.name not in names:
				continue
			actions = _actions(doc, workflow)
			if actions:
				items.append(_summary(doc, workflow, actions))
	return {"rules": rules, "items": items, "statuses": statuses}


@frappe.whitelist(methods=["POST"])
def decide(payload: dict):
	"""Recheck ownership, workflow version, current role, state and condition under the voucher lock."""
	d = frappe._dict(payload)
	fields = {
		"actor",
		"company",
		"operation",
		"task",
		"date",
		"currency",
		"doctype",
		"name",
		"action",
		"state",
		"target",
		"modified",
		"policy",
	}
	if (
		set(d) != fields
		or not all(isinstance(v, str) and v and len(v) <= 255 for v in d.values())
		or d.doctype not in TYPES
		or d.task != "approval"
	):
		frappe.throw(_("راجع طلب الموافقة."))
	if d.actor != frappe.session.user or d.actor == "Guest":
		raise frappe.PermissionError
	company = local_sales._company(d.company)
	if company.default_currency != d.currency or getdate(d.date) > getdate():
		frappe.throw(_("راجع تاريخ القرار وعملة الشركة."))
	key, digest, previous = local_sales._check_receipt(d.actor, d.operation, d.doctype, payload)
	if previous:
		return previous
	doc = frappe.get_doc(d.doctype, d.name, for_update=True)
	doc.check_permission("read")
	workflow = get_workflow(d.doctype, doc)
	if (
		not workflow
		or doc.company != company.name
		or doc.docstatus != 0
		or str(doc.modified) != d.modified
		or policy(d.doctype) != d.policy
		or doc.get(workflow.workflow_state_field) != d.state
		or not any(a["action"] == d.action and a["target"] == d.target for a in _actions(doc, workflow))
	):
		frappe.throw(_("تغيّر المستند أو مسار الموافقة أو صلاحياتك. حدّث البيانات وراجع القرار."))
	local_sales._reserve(key, digest)
	run_workflow_transition({"doctype": d.doctype, "name": d.name}, d.action)
	doc.reload()
	if doc.get(workflow.workflow_state_field) != d.target:
		frappe.throw(_("لم يكتمل انتقال المستند إلى الحالة المطلوبة."))
	return local_sales.finish_posting(
		key, doc.doctype, doc.name, d.operation, company.name, action="decision"
	)
