# License: GNU General Public License v3. See license.txt
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts import local_cash_count as counts
from erpnext.accounts.doctype.account.test_account import create_account
from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.local_journal import post
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalCashCount(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Journal Entry")
		self.company = "_Test Company"
		self.account = "_Test Cash - _TC"
		self.args = {
			"task": "cash_count",
			"company": self.company,
			"actor": frappe.session.user,
			"operation": str(uuid4()),
			"account": self.account,
			"currency": "INR",
			"date": today(),
			"shift": "وردية " + frappe.generate_hash(length=8),
			"expected": self.balance(),
			"counted": "123.50",
			"notes": "مراجعة نهاية الوردية",
			"depends": [],
		}

	def balance(self):
		return next(a.balance for a in counts.snapshot(self.company)["accounts"] if a.name == self.account)

	def test_draft_only_with_exact_replay(self):
		result = counts.record(self.args)
		self.assertEqual(counts.record(self.args), result)
		doc = frappe.get_doc(counts.CLOSE, result["name"])
		self.assertEqual(doc.docstatus, 0)
		self.assertEqual(doc.count_input, self.args["counted"])
		self.assertEqual(doc.counted_amount, 123.5)
		self.assertEqual(Decimal(str(doc.difference)), Decimal("123.50") - Decimal(self.args["expected"]))
		self.assertEqual(self.balance(), self.args["expected"])
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": doc.name}))
		self.assertRaises(frappe.ValidationError, counts.record, self.args | {"counted": "0"})
		self.assertRaises(frappe.ValidationError, counts.record, self.args | {"operation": str(uuid4())})
		self.assertIn(doc.name, [s.name for s in counts.snapshot(self.company)["shifts"]])

	def test_reject_changed_balance(self):
		make_journal_entry(self.account, "_Test Bank - _TC", 10, submit=True)
		self.assertRaises(frappe.ValidationError, counts.record, self.args)
		self.assertFalse(
			frappe.db.exists(counts.CLOSE, {"account": self.account, "shift_name": self.args["shift"]})
		)

	def test_wait_for_pending_journal(self):
		operation = str(uuid4())
		self.args["depends"] = [operation]
		self.assertRaises(frappe.ValidationError, counts.record, self.args)
		post(
			actor=frappe.session.user,
			company=self.company,
			operation=operation,
			currency="INR",
			date=today(),
			remark="قبض من البنك",
			lines=[
				{"account": self.account, "debit": "8", "credit": "0", "party": "", "party_type": ""},
				{"account": "_Test Bank - _TC", "debit": "0", "credit": "8", "party": "", "party_type": ""},
			],
		)
		self.args["expected"] = str(Decimal(self.args["expected"]) + 8)
		doc = frappe.get_doc(counts.CLOSE, counts.record(self.args)["name"])
		self.assertEqual(Decimal(str(doc.expected_amount)), Decimal(self.args["expected"]))

	def test_foreign_cash_keeps_its_currency(self):
		account = create_account(
			account_name="Cash USD " + frappe.generate_hash(length=6),
			company=self.company,
			account_type="Cash",
			parent_account=frappe.db.get_value("Account", self.account, "parent_account"),
			account_currency="USD",
		)
		args = self.args | {"account": account, "counted": "0", "expected": "0", "notes": ""}
		self.assertRaises(frappe.ValidationError, counts.record, args)
		result = counts.record(args | {"currency": "USD"})
		self.assertEqual(frappe.db.get_value(counts.CLOSE, result["name"], "currency"), "USD")

	def test_invalid_counts_and_revoked_access(self):
		for change in (
			{"counted": "-1"},
			{"counted": "NaN"},
			{"counted": "1.0000001"},
			{"counted": "1", "expected": "2", "notes": ""},
			{"date": add_days(today(), 1)},
			{"account": "_Test Bank - _TC"},
			{"docstatus": 1},
			{"shift": " "},
		):
			self.assertRaises(frappe.ValidationError, counts.record, self.args | change)
		self.assertRaises(frappe.PermissionError, counts.record, self.args | {"actor": "Guest"})
		with patch.object(counts, "_readable", return_value=False):
			self.assertIsNone(counts.snapshot(self.company))
			self.assertRaises(frappe.PermissionError, counts.record, self.args)
