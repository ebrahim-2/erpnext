# License: GNU General Public License v3. See license.txt

import frappe
from frappe.utils import add_days, today

from erpnext.accounts.page.my_money.my_money import get_overview
from erpnext.tests.utils import ERPNextTestSuite


class TestCashboxClose(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Journal Entry")
		self.args = {
			"doctype": "Cashbox Close",
			"company": "_Test Company",
			"account": "_Test Cash - _TC",
			"posting_date": today(),
			"shift_name": "وردية الصباح",
			"count_input": "١٢٣٫٥٠",
			"notes": "تسجيل رصيد الجرد لاختبار المطابقة",
		}

	def account(self):
		return next(
			r for r in get_overview(self.args["company"])["accounts"] if r.name == self.args["account"]
		)

	def test_cash_handover(self):
		from erpnext.accounts.doctype.cashbox_close.cashbox_close import accept_handover

		user = frappe.get_doc(
			dict(
				doctype="User",
				email="shift-" + frappe.generate_hash(length=8) + "@example.com",
				first_name="Handover",
				send_welcome_email=0,
				roles=[{"role": "Accounts User"}],
			)
		).insert()
		doc = frappe.get_doc(self.args | {"handover_to": user.name}).insert()
		doc.submit()
		self.assertRaises(frappe.PermissionError, accept_handover, doc.name, "123.5")
		with self.set_user(user.name):
			self.assertRaises(frappe.ValidationError, accept_handover, doc.name, "٠")
			stamp = accept_handover(doc.name, "١٢٣٫٥")
			self.assertEqual(accept_handover(doc.name, str(doc.counted_amount)), stamp)
		self.assertRaises(frappe.ValidationError, doc.reload().cancel)

	def test_count_does_not_change_balance(self):
		before = self.account()
		doc = frappe.get_doc(
			self.args | {"expected_amount": 9876, "currency": "YRN", "difference": 0}
		).insert()
		doc.submit()
		doc.reload()
		self.assertEqual(doc.currency, before.account_currency)
		self.assertEqual(doc.expected_amount, before.balance)
		self.assertEqual(doc.counted_amount, 123.5)
		self.assertAlmostEqual(doc.difference, 123.5 - before.balance)
		self.assertEqual(doc.approved_by, frappe.session.user)
		self.assertEqual(doc.counted_by, frappe.session.user)
		after = self.account()
		self.assertEqual(after.balance, before.balance)
		self.assertIn(doc.name, [r.name for r in after.closures])
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": doc.name}))

	def test_duplicate_and_cancellation(self):
		doc = frappe.get_doc(self.args.copy()).insert()
		doc.submit()
		other = frappe.get_doc(self.args | {"shift_name": "  وردية  الصباح "}).insert()
		self.assertRaises(frappe.ValidationError, other.submit)
		doc.cancel()
		other.reload()
		other.submit()
		self.assertEqual(other.docstatus, 1)

	def test_stale_balance_is_blocked(self):
		from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry

		doc = frappe.get_doc(self.args.copy()).insert()
		make_journal_entry("_Test Cash - _TC", "_Test Bank - _TC", 45, submit=True)
		self.assertRaises(frappe.ValidationError, doc.submit)

	def test_explanation_required(self):
		doc = frappe.get_doc(
			self.args | {"count_input": str(abs(self.account().balance) + 10), "notes": ""}
		).insert()
		self.assertRaises(frappe.ValidationError, doc.submit)

	def test_wallet_uses_one_ledger_balance(self):
		before = self.account()
		mode = frappe.get_doc(
			{
				"doctype": "Mode of Payment",
				"type": "Phone",
				"enabled": 1,
				"mode_of_payment": "محفظة " + frappe.generate_hash(),
				"accounts": [{"company": self.args["company"], "default_account": self.args["account"]}],
			}
		).insert()
		after = self.account()
		self.assertIn(mode.name, after.wallets)
		self.assertEqual(before.balance, after.balance)

	def test_invalid_count(self):
		for changed in (
			{"count_input": "NaN"},
			{"count_input": "-5"},
			{"posting_date": add_days(today(), 1)},
			{"account": "Debtors - _TC"},
		):
			self.assertRaises(frappe.ValidationError, frappe.get_doc(self.args | changed).insert)
