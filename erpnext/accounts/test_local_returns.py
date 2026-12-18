# License: GNU General Public License v3. See license.txt

from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts import local_payment, local_trade
from erpnext.accounts.local_returns import record
from erpnext.accounts.party import get_party_account
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalReturns(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")

	def _invoice(self, kind):
		sale = kind == "sale"
		party = "_Test Customer" if sale else "_Test Supplier"
		args = {
			"actor": frappe.session.user,
			"company": "_Test Company",
			"currency": "INR",
			"date": today(),
			"party": party,
			"control": get_party_account("Customer" if sale else "Supplier", party, "_Test Company"),
			"total": "200",
			"lines": [
				{
					"code": "_Test Item",
					"qty": "2",
					"rate": "100",
					"unit": frappe.db.get_value("Item", "_Test Item", "stock_uom"),
					"account": "Sales - _TC" if sale else "Cost of Goods Sold - _TC",
				}
			],
		}
		source = str(uuid4())
		name = local_trade.post(**args, operation=source, kind=kind)["name"]
		return name, dict(args, task="return", trade=kind, operation=str(uuid4()), source=source)

	def _check_return(self, kind):
		name, args = self._invoice(kind)
		result = record(args)
		self.assertEqual(result, record(args))
		self.assertRaises(frappe.ValidationError, record, args | {"operation": str(uuid4())})
		self.assertRaises(frappe.ValidationError, record, args | {"total": "1"})
		doctype = local_trade.INVOICES[kind]
		doc = frappe.get_doc(doctype, name)
		note = frappe.get_doc(doctype, result["name"])
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual(note.docstatus, 1)
		self.assertTrue(note.is_return)
		self.assertEqual(note.return_against, name)
		self.assertEqual(note.items[0].qty, -2)
		self.assertEqual(note.grand_total, -200)
		self.assertEqual(doc.outstanding_amount, 0)
		self.assertEqual(note.outstanding_amount, 0)
		voucher = {"voucher_type": doctype, "voucher_no": note.name}
		self.assertFalse(frappe.db.exists("Stock Ledger Entry", voucher))
		rows = frappe.get_all("GL Entry", filters=voucher, fields=["account", "debit", "credit"])
		sign = -1 if kind == "sale" else 1
		self.assertEqual(
			{r.account: r.debit - r.credit for r in rows},
			{
				args["control"]: sign * 200,
				args["lines"][0]["account"]: -sign * 200,
			},
		)

	def test_sales_credit_note(self):
		self._check_return("sale")

	def test_purchase_debit_note(self):
		self._check_return("purchase")

	def test_reject_wrong_or_cancelled_source(self):
		name, args = self._invoice("sale")
		self.assertRaises(frappe.PermissionError, record, args | {"actor": "Guest"})
		for change in (
			{"date": add_days(today(), -1)},
			{"date": add_days(today(), 1)},
			{"trade": "purchase"},
			{"currency": "YRN"},
			{"company": "_Test Company with perpetual inventory"},
			{"total": "100"},
			{"control": "Cash - _TC"},
			{"source": str(uuid4())},
			{"lines": [args["lines"][0] | {"qty": "1", "rate": "200"}]},
		):
			self.assertRaises(frappe.ValidationError, record, args | change)
		frappe.get_doc("Sales Invoice", name).cancel()
		self.assertRaises(frappe.ValidationError, record, args)

	def test_reject_partial_payment(self):
		name, args = self._invoice("purchase")
		local_payment.post(
			actor=args["actor"],
			company=args["company"],
			date=args["date"],
			currency=args["currency"],
			operation=str(uuid4()),
			supplier=args["party"],
			against=name,
			source="",
			account="Cash - _TC",
			control=args["control"],
			amount="25",
			outstanding="200",
		)
		self.assertRaises(frappe.ValidationError, record, args)
		self.assertEqual(frappe.db.get_value("Purchase Invoice", name, "outstanding_amount"), 175)

	def test_reject_partial_return(self):
		name, args = self._invoice("sale")
		note = make_return_doc("Sales Invoice", name)
		note.items[0].qty = -1
		note.update_outstanding_for_self = 1
		note.insert()
		note.submit()
		self.assertRaises(frappe.ValidationError, record, args)
