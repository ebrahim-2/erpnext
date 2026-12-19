# License: GNU General Public License v3. See license.txt

from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts.doctype.accounting_period.accounting_period import ClosedAccountingPeriod
from erpnext.accounts.local_journal import post, reverse
from erpnext.tests.utils import ERPNextTestSuite


def _line(account, debit="0", credit="0", party_type="", party=""):
	return {"account": account, "debit": debit, "credit": credit, "party_type": party_type, "party": party}


class TestLocalJournal(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Journal Entry")
		self.args = {
			"actor": frappe.session.user,
			"operation": str(uuid4()),
			"company": "_Test Company",
			"currency": "INR",
			"date": today(),
			"remark": "تحويل إلى البنك",
			"lines": [_line("_Test Bank - _TC", debit="120.25"), _line("_Test Cash - _TC", credit="120.25")],
		}
		self.undo = {k: self.args[k] for k in ("company", "date", "actor")}
		self.undo.update(operation=str(uuid4()), original=self.args["operation"])

	def test_post_and_cancel_have_distinct_idempotent_receipts(self):
		result = post(**self.args)
		self.assertEqual(post(**self.args), result)
		name = result["name"]
		self.assertEqual(frappe.db.get_value("Journal Entry", name, "docstatus"), 1)
		self.assertRaises(frappe.ValidationError, post, **(self.args | {"remark": "changed"}))
		rows = frappe.get_all(
			"GL Entry",
			filters={"voucher_type": "Journal Entry", "voucher_no": name, "is_cancelled": 0},
			fields=["account", "debit", "credit"],
		)
		self.assertEqual(
			{r.account: r.debit - r.credit for r in rows},
			{"_Test Bank - _TC": 120.25, "_Test Cash - _TC": -120.25},
		)
		self.assertRaises(frappe.ValidationError, reverse, **(self.undo | {"original": str(uuid4())}))
		self.assertRaises(frappe.PermissionError, reverse, **(self.undo | {"actor": "Guest"}))
		undone = reverse(**self.undo)
		self.assertEqual(undone["name"], name)
		self.assertEqual(reverse(**self.undo), undone)
		self.assertEqual(post(**self.args), result)
		self.assertEqual(frappe.db.get_value("Journal Entry", name, "docstatus"), 2)
		self.assertRaises(frappe.ValidationError, reverse, **(self.undo | {"operation": str(uuid4())}))

	def test_expense_cost_center(self):
		self.args["lines"][0] = _line("_Test Write Off - _TC", debit="120.25")
		doc = frappe.get_doc("Journal Entry", post(**self.args)["name"])
		self.assertEqual(
			doc.accounts[0].cost_center, frappe.db.get_value("Company", doc.company, "cost_center")
		)

	def test_customer_receipt_and_supplier_payment(self):
		for party_type, party, ledger in [
			("Customer", "_Test Customer", "Debtors - _TC"),
			("Supplier", "_Test Supplier", "_Test Payable - _TC"),
		]:
			lines = [
				_line("_Test Cash - _TC", debit="75"),
				_line(ledger, credit="75", party_type=party_type, party=party),
			]
			if party_type == "Supplier":
				for line in lines:
					line["credit"], line["debit"] = line["debit"], line["credit"]
			result = post(**(self.args | {"operation": str(uuid4()), "lines": lines}))
			self.assertTrue(
				frappe.db.exists(
					"Payment Ledger Entry",
					{
						"voucher_type": "Journal Entry",
						"voucher_no": result["name"],
						"party": party,
						"account": ledger,
					},
				)
			)

	def test_reject_invalid_lines_and_wrong_scope(self):
		self.assertRaises(frappe.PermissionError, post, **(self.args | {"actor": "Guest"}))
		self.assertRaises(frappe.ValidationError, post, **(self.args | {"date": add_days(today(), 1)}))
		self.assertRaises(frappe.ValidationError, post, **(self.args | {"currency": "YRN"}))
		for invalid in (
			_line("_Test Bank - _TC", debit="120"),
			_line("_Test Bank - _TC", debit="NaN"),
			_line("_Test Bank - _TC", debit="120.25", credit="120.25"),
			_line("_Test Bank USD - _TC", debit="120.25"),
			_line("_Test Cash - _TC", debit="120.25"),
			_line("_Test Account Stock Adjustment - _TC", debit="120.25"),
			_line("Debtors - _TC", debit="120.25"),
			_line("_Test Payable - _TC", debit="120.25", party_type="Customer", party="_Test Customer"),
			_line("_Test Bank - _TC", debit="120.25") | {"reference_name": "unexpected"},
		):
			with self.subTest(line=invalid):
				self.args["lines"][0] = invalid
				self.assertRaises(frappe.ValidationError, post, **self.args)

	def test_closed_accounting_period(self):
		period = frappe.new_doc("Accounting Period")
		period.update(
			{
				"period_name": "Closed for offline posting",
				"company": self.args["company"],
				"start_date": today(),
				"end_date": today(),
			}
		)
		period.append("closed_documents", {"document_type": "Journal Entry", "closed": 1})
		period.insert()
		self.assertRaises(ClosedAccountingPeriod, post, **self.args)

	def test_customer_supplier_opening(self):
		args = self.args | {"opening": True}
		self.assertRaises(frappe.ValidationError, post, **args)
		args["lines"] = [
			_line("Debtors - _TC", debit="75", party_type="Customer", party="_Test Customer"),
			_line("_Test Payable - _TC", credit="75", party_type="Supplier", party="_Test Supplier"),
		]
		result = post(**args)
		self.assertEqual(post(**args), result)
		self.assertRaises(frappe.ValidationError, post, **(args | {"opening": False}))
		doc = frappe.get_doc("Journal Entry", result["name"])
		self.assertEqual(doc.voucher_type, "Opening Entry")
		self.assertEqual(doc.is_opening, "Yes")
