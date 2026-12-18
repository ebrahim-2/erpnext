# License: GNU General Public License v3. See license.txt

from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts.local_trade import INVOICES, _verify_ledger, post, reverse
from erpnext.accounts.party import get_party_account
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalTrade(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")

	def _args(self, kind):
		sale = kind == "sale"
		party = "_Test Customer" if sale else "_Test Supplier"
		company = "_Test Company"
		return {
			"actor": frappe.session.user,
			"operation": str(uuid4()),
			"company": company,
			"date": today(),
			"currency": "INR",
			"kind": kind,
			"party": party,
			"lines": [
				{
					"code": "_Test Item",
					"unit": frappe.db.get_value("Item", "_Test Item", "stock_uom"),
					"qty": "2",
					"rate": "100",
					"account": "Sales - _TC" if sale else "Cost of Goods Sold - _TC",
				},
			],
			"control": get_party_account("Customer" if sale else "Supplier", party, company),
			"total": "200",
		}

	def _round_trip(self, kind):
		args = self._args(kind)
		result = post(**args)
		self.assertEqual(result, post(**args))
		self.assertRaises(frappe.ValidationError, post, **(args | {"total": "99"}))
		doc = frappe.get_doc(INVOICES[kind], result["name"])
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual(doc.outstanding_amount, 200)
		voucher = {"voucher_type": doc.doctype, "voucher_no": doc.name}
		rows = frappe.get_all("GL Entry", filters=voucher, fields=["account", "debit", "credit"])
		sign = 1 if kind == "sale" else -1
		self.assertEqual(
			{row.account: row.debit - row.credit for row in rows},
			{args["control"]: sign * 200, args["lines"][0]["account"]: -sign * 200},
		)
		self.assertFalse(frappe.db.exists("Stock Ledger Entry", voucher))
		self.assertTrue(frappe.db.exists("Payment Ledger Entry", voucher))
		undo = {key: args[key] for key in ("company", "date", "actor", "kind")}
		undo.update(operation=str(uuid4()), original=args["operation"])
		self.assertRaises(frappe.ValidationError, reverse, **(undo | {"original": str(uuid4())}))
		self.assertRaises(frappe.PermissionError, reverse, **(undo | {"actor": "Guest"}))
		other_kind = "sale" if kind == "purchase" else "purchase"
		self.assertRaises(frappe.ValidationError, reverse, **(undo | {"kind": other_kind}))
		cancelled = reverse(**undo)
		self.assertEqual(cancelled, reverse(**undo))
		self.assertEqual(cancelled["name"], doc.name)
		doc.reload()
		self.assertEqual(doc.docstatus, 2)
		self.assertRaises(frappe.ValidationError, reverse, **(undo | {"operation": str(uuid4())}))
		rows = frappe.get_all("GL Entry", filters=voucher, fields=["account", "debit", "credit"])
		for account in (args["control"], args["lines"][0]["account"]):
			self.assertEqual(sum(row.debit - row.credit for row in rows if row.account == account), 0)

	def test_sale(self):
		self._round_trip("sale")

	def test_purchase(self):
		self._round_trip("purchase")

	def test_reject_changed_invoice(self):
		args = self._args("sale")
		self.assertRaises(frappe.PermissionError, post, **(args | {"actor": "Guest"}))
		for change in (
			{"currency": "YRN"},
			{"date": add_days(today(), 1)},
			{"total": "110"},
			{"control": "Cash - _TC"},
		):
			self.assertRaises(frappe.ValidationError, post, **(args | change))
		for change in ({"unit": "invalid"}, {"rate": "1e3"}, {"qty": "-2"}, {"account": "Cash - _TC"}):
			self.assertRaises(frappe.ValidationError, post, **(args | {"lines": [args["lines"][0] | change]}))

	def test_detect_changed_ledger_account(self):
		args = self._args("sale")
		doc = frappe.get_doc("Sales Invoice", post(**args)["name"])
		wrong = [args["lines"][0] | {"account": "Cash - _TC"}]
		self.assertRaises(
			frappe.ValidationError, _verify_ledger, doc, True, args["control"], args["party"], wrong, 200
		)
