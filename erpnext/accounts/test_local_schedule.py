# License: GNU General Public License v3. See license.txt
from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts import local_balances, local_schedule
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalSchedule(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")

	def test_follow_up_is_idempotent_and_does_not_collect_cash(self):
		doc = create_sales_invoice(qty=2, rate=50)
		data = dict(
			task="schedule",
			company=doc.company,
			actor=frappe.session.user,
			operation=str(uuid4()),
			date=today(),
			currency="INR",
			source="",
			against=doc.name,
			code="INR",
			rows=[dict(amount="60", date=today()), dict(amount="40", date=add_days(today(), 1))],
		)
		self.assertRaises(frappe.PermissionError, local_schedule.record, data | {"actor": "Guest"})
		self.assertRaises(frappe.ValidationError, local_schedule.record, data | {"rows": data["rows"][:1]})
		ack = local_schedule.record(data)
		self.assertEqual(local_schedule.record(data), ack)
		self.assertRaises(frappe.ValidationError, local_schedule.record, data | {"operation": str(uuid4())})
		plans = local_schedule.snapshot(doc.company)
		self.assertEqual(len([r for r in plans["items"] if r["invoice"] == doc.name]), 2)
		doc.reload()
		self.assertEqual(doc.outstanding_amount, 100)
		books = local_balances.get_books(doc.company)
		self.assertIsNotNone(books["profit"])
		self.assertTrue(any(r.party == doc.customer for r in books["party_balances"]))

	def test_invalid_installments(self):
		for value in ("0", "1.005", "-3", "1e3"):
			self.assertRaises(
				frappe.ValidationError,
				local_schedule._validate_plan,
				[{"amount": value, "date": today()}],
				frappe.utils.getdate(),
				2,
			)
