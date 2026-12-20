# License: GNU General Public License v3. See license.txt
"""Consent-bound utility notifications. Only the scheduled job can contact Meta."""
import hashlib
import json
import os
import re
from decimal import Decimal

import frappe
from frappe.utils import getdate, today
from frappe.utils.safe_exec import get_safe_request_session
from requests.adapters import Retry

CONSENT = "Customer WhatsApp Consent"
DISPATCH = "WhatsApp Dispatch"
QUEUED = "بانتظار الإرسال"
SENDING = "جارٍ الإرسال"
ACCEPTED = "قبلتها واتساب"
REVIEW = "تحتاج مراجعة"
SKIPPED = "لم تُرسل"
EVENTS = {"invoice": "فاتورة بيع", "receipt": "سند قبض", "due": "تذكير بالاستحقاق"}
CURRENCIES = {"YER": "ريال يمني قديم", "YRN": "ريال يمني جديد", "SAR": "ريال سعودي", "USD": "دولار أمريكي"}


def phone_number(phone):
	number = re.sub(r"[ ()-]", "", phone or "")
	return number[1:] if re.fullmatch(r"\+[1-9][0-9]{7,14}", number) else None


def settings(key):
	config = frappe.conf.get(key)
	if isinstance(config, dict) and config.get("enabled") is True and config.get("site") == frappe.local.site:
		companies = config.get("companies")
		if isinstance(companies, dict):
			return companies
	return {}


def _profile(company):
	cfg = settings("yemen_whatsapp").get(company)
	if not isinstance(cfg, dict) or cfg.get("enabled") is not True:
		return None
	for key, pattern in (
		("version", r"v[0-9]{1,3}\.0"),
		("phone_id", r"[0-9]{5,30}"),
		("token_env", r"ERPNEXT_WA_[A-Z0-9_]+"),
	):
		if not isinstance(cfg.get(key), str) or not re.fullmatch(pattern, cfg[key]):
			return None
	if not isinstance(cfg.get("templates"), dict):
		return None
	return cfg


def _customer(doc):
	if doc.docstatus != 1:
		return None
	if doc.doctype == "Sales Invoice" and not doc.is_return and doc.is_opening != "Yes":
		return doc.customer
	if doc.doctype == "Payment Entry" and doc.party_type == "Customer" and doc.payment_type == "Receive":
		return doc.party
	return None


def _consent(company, customer):
	return frappe.db.get_value(
		CONSENT,
		{"company": company, "customer": customer, "enabled": 1},
		["name", "modified", "phone", "invoice", "receipt", "due", "evidence"],
		as_dict=True,
	)


def _revision(consent):
	return f"{consent.name}/{consent.modified}"


def _template(cfg, event):
	name = cfg["templates"].get(event)
	return name if isinstance(name, str) and re.fullmatch("[a-z0-9_]{1,128}", name) else None


def queue_notice(doc, method=None):
	"""Write only an outbox row in the voucher transaction. No HTTP or background queue dependency."""
	if frappe.flags.in_import or frappe.flags.in_migrate or frappe.are_emails_muted():
		return
	cfg = _profile(doc.company)
	if not cfg or not (customer := _customer(doc)) or not doc.has_permission("email"):
		return
	consent = _consent(doc.company, customer)
	if not consent or not consent.evidence:
		return
	for event in ("invoice", "due") if doc.doctype == "Sales Invoice" else ("receipt",):
		if not consent.get(event) or not _template(cfg, event):
			continue
		if event == "due" and (not doc.due_date or getdate(doc.due_date) <= getdate()):
			continue
		key = hashlib.sha256(f"{doc.doctype}/{doc.name}/{event}".encode()).hexdigest()
		# Permissions are checked on the source voucher. Operators have no direct
		# permission to write, change or delete dispatch records.
		frappe.get_doc(
			dict(
				doctype=DISPATCH,
				name=key,
				company=doc.company,
				customer=customer,
				voucher_type=doc.doctype,
				voucher=doc.name,
				event=event,
				scheduled_date=doc.due_date if event == "due" else today(),
				status=QUEUED,
				consent_revision=_revision(consent),
				requested_by=frappe.session.user,
			)
		).db_insert(ignore_if_duplicate=True)


def _payload(row, cfg):
	event = row.event
	receipt = event == "receipt"
	template = _template(cfg, event)
	if (
		not template
		or event not in EVENTS
		or row.voucher_type != ("Payment Entry" if receipt else "Sales Invoice")
	):
		return
	consent = _consent(row.company, row.customer)
	if (
		not consent
		or _revision(consent) != row.consent_revision
		or not consent.get(event)
		or not consent.evidence
	):
		return
	number = phone_number(consent.phone)
	if not number or not frappe.db.get_value("User", row.requested_by, "enabled"):
		return
	doc = frappe.get_doc(row.voucher_type, row.voucher)
	customer = frappe.get_doc("Customer", row.customer)
	if (
		doc.company != row.company
		or _customer(doc) != row.customer
		or not doc.has_permission("read", user=row.requested_by)
		or not doc.has_permission("email", user=row.requested_by)
		or not customer.has_permission("read", user=row.requested_by)
		or customer.disabled
		or phone_number(customer.mobile_no) != number
	):
		return
	if event == "due" and (not doc.due_date or getdate(doc.due_date) != getdate()):
		return
	if receipt:
		amount, currency = doc.paid_amount, doc.paid_from_account_currency
	elif event == "due":
		amount, currency = doc.outstanding_amount, doc.party_account_currency
	else:
		amount, currency = doc.rounded_total or doc.grand_total, doc.currency
	if not amount or amount <= 0 or not currency:
		return
	brand = cfg.get("brand") or row.company
	values = (brand, doc.name, format(Decimal(str(amount)), "f"), CURRENCIES.get(currency, currency))
	if not all(isinstance(v, str) and 0 < len(v) <= 140 and v.isprintable() for v in values):
		return
	return {
		"messaging_product": "whatsapp",
		"to": number,
		"type": "template",
		"template": {
			"name": template,
			"language": {"code": "ar"},
			"components": [{"type": "body", "parameters": [{"type": "text", "text": v} for v in values]}],
		},
	}


def _send(cfg, payload):
	# No HTTP retries. An interrupted response might already have been accepted.
	if frappe.in_test or not payload:
		return
	token = os.environ.get(cfg["token_env"])
	if not token:
		return
	url = f"https://graph.facebook.com/{cfg['version']}/{cfg['phone_id']}/messages"
	with get_safe_request_session() as session:
		session.get_adapter(url).max_retries = Retry(total=0)
		with session.post(
			url,
			headers={"Authorization": f"Bearer {token}"},
			json=payload,
			timeout=(5, 15),
			allow_redirects=False,
			stream=True,
		) as result:
			if result.status_code != 200:
				return
			body = bytearray()
			for chunk in result.iter_content(16384):
				if len(body) + len(chunk) > 65536:
					return
				body.extend(chunk)
			identifier = json.loads(body)["messages"][0]["id"]
			if isinstance(identifier, str) and 0 < len(identifier) <= 140 and identifier.isprintable():
				return identifier


def flush():
	if frappe.in_test or frappe.are_emails_muted() or not settings("yemen_whatsapp"):
		return
	for name in frappe.get_all(
		DISPATCH,
		filters={"status": QUEUED, "scheduled_date": ["<=", today()]},
		order_by="scheduled_date,creation",
		pluck="name",
		limit=100,
	):
		frappe.enqueue(dispatch, name=name, job_id="wa-" + name, deduplicate=True)


def dispatch(name):
	"""Dedicated background job. Commit the claim before making a single irreversible request."""
	row = frappe.db.get_value(DISPATCH, name, "*", as_dict=True, for_update=True)
	if not row or row.status != QUEUED or getdate(row.scheduled_date) > getdate():
		return
	cfg = _profile(row.company)
	if not cfg or getdate(row.scheduled_date) != getdate() or frappe.are_emails_muted():
		frappe.db.set_value(DISPATCH, name, "status", SKIPPED)
		return
	frappe.db.set_value(DISPATCH, name, "status", SENDING)
	frappe.db.commit()
	try:
		payload = _payload(row, cfg)
		identifier = _send(cfg, payload) if payload else None
	except Exception:
		# Never log tokens, payloads or provider bodies. Ambiguous outcomes require review.
		frappe.db.set_value(DISPATCH, name, "status", REVIEW)
		return
	status = ACCEPTED if identifier else REVIEW if payload else SKIPPED
	frappe.db.set_value(DISPATCH, name, {"status": status, "provider_id": identifier})
