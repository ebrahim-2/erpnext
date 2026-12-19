# License: GNU General Public License v3. See license.txt

from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts import local_payment, local_trade
from erpnext.accounts.party import get_party_account
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalPayment(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Purchase Invoice")
		self.org = "_Test Company"
		self.supplier = "_Test Supplier"
		self.source = str(uuid4())
		self.common = {"actor": frappe.session.user, "company": self.org, "date": today()}
		self.control = get_party_account("Supplier", self.supplier, self.org)
		self.invoice = local_trade.post(
			**self.common,
			operation=self.source,
			currency="INR",
			kind="purchase",
			party=self.supplier,
			control=self.control,
			total="200",
			lines=[
				{
					"code": "_Test Item",
					"qty": "2",
					"rate": "100",
					"unit": frappe.db.get_value("Item", "_Test Item", "stock_uom"),
					"account": "Cost of Goods Sold - _TC",
				}
			],
		)["name"]
		self.args = dict(
			self.common,
			operation=str(uuid4()),
			currency="INR",
			supplier=self.supplier,
			against=self.invoice,
			source="",
			account="Cash - _TC",
			control=self.control,
			amount="25",
			outstanding="200",
		)

	def test_supplier_follow_up(self):
		from erpnext.accounts import local_schedule

		doc = frappe.get_doc("Purchase Invoice", self.invoice)
		payload = dict(
			self.common,
			task="schedule",
			payable=True,
			source=self.source,
			against="",
			code="INR",
			currency="INR",
			operation=str(uuid4()),
			rows=[{"amount": "200", "date": today()}],
		)
		ack = local_schedule.record(payload)
		self.assertEqual(ack, local_schedule.record(payload))
		self.assertTrue(
			any(
				r["payable"] and r["invoice"] == self.invoice
				for r in local_schedule.snapshot(self.org)["items"]
			)
		)
		self.assertEqual(doc.reload().outstanding_amount, 200)
		self.assertRaises(
			frappe.ValidationError, local_schedule.record, payload | {"operation": str(uuid4())}
		)

	def test_partial_and_reverse(self):
		self.assertIn(self.invoice, [r.name for r in local_payment.snapshot(self.org)])
		result = local_payment.post(**self.args)
		self.assertEqual(result, local_payment.post(**self.args))
		self.assertRaises(
			frappe.ValidationError, local_payment.post, **(self.args | {"operation": str(uuid4())})
		)
		self.assertRaises(frappe.ValidationError, local_payment.post, **(self.args | {"amount": "26"}))
		self.assertEqual(frappe.db.get_value("Purchase Invoice", self.invoice, "outstanding_amount"), 175)
		payment = frappe.get_doc("Payment Entry", result["name"])
		self.assertEqual(payment.docstatus, 1)
		self.assertEqual(payment.payment_type, "Pay")
		self.assertEqual(payment.paid_amount, 25)
		self.assertEqual(payment.paid_from, "Cash - _TC")
		self.assertEqual(payment.paid_to, self.control)
		undo = dict(self.common, operation=str(uuid4()), original=self.args["operation"])
		self.assertRaises(frappe.ValidationError, local_payment.reverse, **(undo | {"original": self.source}))
		self.assertEqual(local_payment.reverse(**undo), local_payment.reverse(**undo))
		self.assertEqual(frappe.db.get_value("Payment Entry", payment.name, "docstatus"), 2)
		self.assertEqual(frappe.db.get_value("Purchase Invoice", self.invoice, "outstanding_amount"), 200)

	def test_pay_local_purchase_by_operation(self):
		args = self.args | {"against": "", "source": self.source, "amount": "200"}
		result = local_payment.post(**args)
		self.assertEqual(result, local_payment.post(**args))
		self.assertEqual(frappe.db.get_value("Purchase Invoice", self.invoice, "outstanding_amount"), 0)
		self.assertNotIn(self.invoice, [r.name for r in local_payment.snapshot(self.org)])

	def test_reject_invalid(self):
		self.assertRaises(frappe.PermissionError, local_payment.post, **(self.args | {"actor": "Guest"}))
		for change in (
			{"source": self.source},
			{"against": ""},
			{"against": "", "source": str(uuid4())},
			{"control": "Cash - _TC"},
			{"account": self.control},
			{"currency": "YRN"},
			{"amount": "201"},
			{"date": add_days(today(), -1)},
			{"amount": "0"},
			{"amount": "1e2"},
		):
			self.assertRaises(frappe.ValidationError, local_payment.post, **(self.args | change))
