# License: GNU General Public License v3. See license.txt
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import today

from erpnext.accounts import local_approval, local_journal
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalApproval(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Journal Entry")
		self.doc = frappe._dict(
			doctype="Journal Entry",
			name="test",
			docstatus=0,
			company="_Test Company",
			modified="2026-01-01",
			status="Pending",
		)
		self.payload = dict(
			doctype="Journal Entry",
			name="test",
			task="approval",
			actor=frappe.session.user,
			company="_Test Company",
			currency="INR",
			date=today(),
			operation=str(uuid4()),
			action="Approve",
			target="Approved",
			state="Pending",
			modified="2026-01-01",
			policy="test",
		)

	def test_reject_wrong_actor_and_unsupported_documents(self):
		self.assertRaises(frappe.PermissionError, local_approval.decide, self.payload | {"actor": "other"})
		self.assertRaises(frappe.ValidationError, local_approval.decide, self.payload | {"doctype": "User"})

	def test_workflow_draft_never_posts_on_creation(self):
		args = dict(
			actor=frappe.session.user,
			operation=str(uuid4()),
			company="_Test Company",
			currency="INR",
			date=today(),
			remark="مراجعة",
			lines=[
				dict(account="_Test Bank - _TC", debit="10", credit="0", party="", party_type=""),
				dict(account="_Test Cash - _TC", debit="0", credit="10", party="", party_type=""),
			],
		)
		with patch.object(local_journal, "get_workflow_name", return_value="Review"), patch.object(
			local_approval, "get_workflow", return_value=True
		):
			ack = local_journal.post(**args)
			self.assertTrue(ack["waiting"])
			self.assertEqual(local_journal.post(**args), ack)
		self.assertEqual(frappe.db.get_value("Journal Entry", ack["name"], "docstatus"), 0)
		self.assertFalse(
			frappe.db.exists("GL Entry", dict(voucher_no=ack["name"], voucher_type="Journal Entry"))
		)
		self.assertEqual(
			local_approval.snapshot(args["company"], [args["operation"]])["statuses"][args["operation"]], 0
		)

	def test_stale_or_unavailable_action_cannot_submit(self):
		doc = self.doc
		doc.check_permission = lambda *args: None
		with patch.object(
			local_approval, "get_workflow", return_value=frappe._dict(workflow_state_field="status")
		), patch.object(local_approval, "policy", return_value="test"), patch.object(
			local_approval, "_actions", return_value=[]
		), patch.object(local_approval, "run_workflow_transition") as transition, patch.object(
			local_approval.local_sales,
			"_company",
			return_value=frappe._dict(name=doc.company, default_currency="INR"),
		), patch.object(frappe, "get_doc", return_value=doc):
			for changed in (
				{"modified": "old"},
				{"state": "gone"},
				{"target": "wrong"},
				{"policy": "gone"},
				{},
			):
				self.assertRaises(frappe.ValidationError, local_approval.decide, self.payload | changed)
			transition.assert_not_called()
