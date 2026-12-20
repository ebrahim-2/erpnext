# License: GNU General Public License v3. See license.txt
import os
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts import yemen_messaging as wa
from erpnext.selling.doctype.customer.test_customer import make_customer
from erpnext.tests.utils import ERPNextTestSuite


class TestYemenMessaging(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.company = "_Test Company"
		self.customer = make_customer(f"_Test Consent {uuid4()}")
		self.phone = "+967700000001"
		self.profile = dict(
			enabled=True,
			version="v27.0",
			phone_id="123456",
			token_env="ERPNEXT_WA_TEST",
			brand="شركة تجريبية",
			templates={"invoice": "invoice_ar", "receipt": "receipt_ar", "due": "due_ar"},
		)
		cfg = {"enabled": True, "site": frappe.local.site, "companies": {self.company: self.profile}}
		self.enterContext(patch.dict(frappe.conf, {"yemen_whatsapp": cfg}))
		self.enterContext(patch("frappe.are_emails_muted", return_value=False))
		self.doc = frappe._dict(
			doctype="Sales Invoice",
			name=str(uuid4()),
			company=self.company,
			customer=self.customer,
			docstatus=1,
			due_date=add_days(today(), 1),
			grand_total=123,
			currency="YRN",
			has_permission=Mock(return_value=True),
		)

	def make_consent(self):
		frappe.db.set_value("Customer", self.customer, "mobile_no", self.phone)
		return frappe.get_doc(
			dict(
				doctype=wa.CONSENT,
				company=self.company,
				customer=self.customer,
				phone=self.phone,
				enabled=1,
				evidence="Signed consent 1",
				invoice=1,
				receipt=1,
				due=1,
			)
		).insert()

	def rows(self):
		return frappe.get_all(wa.DISPATCH, filters={"voucher": self.doc.name}, fields=["*"])

	def test_opt_in_replay_and_revocation(self):
		wa.queue_notice(self.doc)
		self.assertFalse(self.rows())
		consent = self.make_consent()
		self.profile["enabled"] = False
		wa.queue_notice(self.doc)
		self.assertFalse(self.rows())
		self.profile["enabled"] = True
		self.doc.has_permission.return_value = False
		wa.queue_notice(self.doc)
		self.assertFalse(self.rows())
		self.doc.has_permission.return_value = True
		wa.queue_notice(self.doc)
		wa.queue_notice(self.doc)
		rows = self.rows()
		self.assertEqual(len(rows), 2)
		row = next(r for r in rows if r.event == "invoice")
		get_doc = frappe.get_doc

		def read(dt, *args, **kwargs):
			return self.doc if dt == "Sales Invoice" else get_doc(dt, *args, **kwargs)

		with patch("frappe.get_doc", side_effect=read):
			payload = wa._payload(row, self.profile)
			self.assertEqual(payload["template"]["language"]["code"], "ar")
			self.assertEqual(
				[p["text"] for p in payload["template"]["components"][0]["parameters"]],
				["شركة تجريبية", self.doc.name, "123", "ريال يمني جديد"],
			)
			self.doc.docstatus = 2
			self.assertIsNone(wa._payload(row, self.profile))
		consent.enabled = 0
		consent.save()
		self.assertIsNone(wa._payload(row, self.profile))

	def test_submitted_invoice_queues_once_and_dispatches_outside_submission(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		self.make_consent()
		with patch.object(wa, "_send", return_value="wamid.test") as send:
			self.doc = create_sales_invoice(customer=self.customer, qty=2, rate=57)
			self.assertEqual(self.doc.docstatus, 1)
			rows = [row for row in self.rows() if row.event == "invoice"]
			self.assertEqual(len(rows), 1)
			send.assert_not_called()
			with patch.object(frappe.db, "commit"):
				wa.dispatch(rows[0].name)
				wa.dispatch(rows[0].name)
			send.assert_called_once()
			self.assertEqual(send.call_args.args[1]["to"], self.phone[1:])
			self.assertEqual(frappe.db.get_value(wa.DISPATCH, rows[0].name, "status"), wa.ACCEPTED)

	def test_ambiguous_send_is_never_retried(self):
		self.make_consent()
		wa.queue_notice(self.doc)
		row = next(r for r in self.rows() if r.event == "invoice")
		with patch.object(frappe.db, "commit") as commit, patch.object(
			wa, "_payload", return_value={"test": True}
		), patch.object(wa, "_send", side_effect=TimeoutError) as send:
			wa.dispatch(row.name)
			wa.dispatch(row.name)
			send.assert_called_once()
			commit.assert_called_once()
		self.assertEqual(frappe.db.get_value(wa.DISPATCH, row.name, "status"), wa.REVIEW)

	def test_receipts_only_for_incoming_customer_payments(self):
		self.make_consent()
		self.doc.update(
			doctype="Payment Entry", party_type="Customer", party=self.customer, payment_type="Pay"
		)
		wa.queue_notice(self.doc)
		self.assertFalse(self.rows())
		self.doc.payment_type = "Receive"
		wa.queue_notice(self.doc)
		self.assertEqual([r.event for r in self.rows()], ["receipt"])

	def test_settings_change_and_opt_out_before_dispatch(self):
		consent = self.make_consent()
		wa.queue_notice(self.doc)
		self.profile["brand"] = "اسم مختلف"
		self.profile["templates"]["invoice"] = "new_invoice_ar"
		self.profile["phone_id"] = "654321"
		wa.queue_notice(self.doc)
		self.assertEqual(len(self.rows()), 2)
		row = next(r for r in self.rows() if r.event == "invoice")
		consent.enabled = 0
		consent.save()
		with patch.object(frappe.db, "commit"), patch.object(wa, "_send") as send:
			wa.dispatch(row.name)
			send.assert_not_called()
		self.assertEqual(frappe.db.get_value(wa.DISPATCH, row.name, "status"), wa.SKIPPED)
		consent.enabled = 1
		consent.save()
		wa.queue_notice(self.doc)
		self.assertEqual(len(self.rows()), 2)
		self.assertEqual(frappe.db.get_value(wa.DISPATCH, row.name, "status"), wa.SKIPPED)

	def test_meta_request_has_no_redirects_retries_or_token_in_payload(self):
		with patch.object(wa, "get_safe_request_session") as http, patch.object(
			wa, "frappe", frappe._dict(in_test=False)
		), patch.dict(os.environ, {"ERPNEXT_WA_TEST": "sentinel-token"}):
			session = http.return_value.__enter__.return_value
			response = session.post.return_value.__enter__.return_value
			response.status_code = 200
			response.iter_content.return_value = [b'{"messages":', b'[{"id":"provider-test"}]}']
			self.assertEqual(wa._send(self.profile, {"test": "payload"}), "provider-test")
			session.post.assert_called_once()
			args, kwargs = session.post.call_args
			self.assertEqual(args, ("https://graph.facebook.com/v27.0/123456/messages",))
			self.assertEqual(kwargs["headers"]["Authorization"], "Bearer sentinel-token")
			self.assertEqual(kwargs["json"], {"test": "payload"})
			self.assertFalse(kwargs["allow_redirects"])
			self.assertEqual(session.get_adapter.return_value.max_retries.total, 0)
