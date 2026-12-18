# License: GNU General Public License v3. See license.txt

from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from erpnext.accounts import local_balances
from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalBalances(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Journal Entry")
		self.company = "_Test Company"

	@ERPNextTestSuite.change_settings("Accounts Settings", {"enable_immutable_ledger": 0})
	def test_only_posted_uncancelled_gl_changes_balances(self):
		def balances(snapshot):
			return {row.name: Decimal(row.balance) for row in snapshot["accounts"]}

		before = local_balances.get_books(self.company)
		self.assertTrue(before["permissions"]["journal"])
		self.assertTrue(before["can_read_ledger"])
		cash, bank = "_Test Cash - _TC", "_Test Bank - _TC"
		journal = make_journal_entry(cash, bank, 12.25)
		self.assertEqual(balances(before), balances(local_balances.get_books(self.company)))
		journal.submit()
		posted = local_balances.get_books(self.company)
		self.assertEqual(balances(posted)[cash] - balances(before)[cash], Decimal("12.25"))
		self.assertEqual(balances(posted)[bank] - balances(before)[bank], Decimal("-12.25"))
		rows = [row for row in posted["recent"] if row.voucher_no == journal.name]
		self.assertEqual({r.account for r in rows}, {cash, bank})
		self.assertEqual(sum(Decimal(r.debit) - Decimal(r.credit) for r in rows), 0)
		journal.cancel()
		after = local_balances.get_books(self.company)
		self.assertEqual(balances(before), balances(after))
		self.assertNotIn(journal.name, [r.voucher_no for r in after["recent"]])

	def test_offline_rights_respect_document_workflows(self):
		with patch.object(local_balances, "get_workflow_name", return_value="Approval"):
			self.assertFalse(any(local_balances._rights(True).values()))

	def test_closed_intervals_are_voucher_specific(self):
		from erpnext.accounts.doctype.accounting_period.test_accounting_period import create_accounting_period

		create_accounting_period(period_name="Offline invoice freeze").insert()
		snapshot = local_balances.get_books(self.company)
		self.assertIn({"kind": "sale", "from_date": today(), "to_date": today()}, snapshot["closed"])
		self.assertFalse(any(row["kind"] == "journal" for row in snapshot["closed"]))

	def test_ledger_restriction_withholds_balances_and_posting_rights(self):
		with patch.object(local_balances, "_can_read", side_effect=lambda doctype, _: doctype != "GL Entry"):
			result = local_balances.get_books(self.company)
		self.assertFalse(result["can_read_ledger"])
		self.assertFalse(any(result["permissions"].values()))
		self.assertFalse(any(result["defaults"].values()))
		for field in ("accounts", "recent", "suppliers", "buy_items", "stock_account"):
			self.assertFalse(result[field])

	def test_frozen_company_is_read_only(self):
		company = frappe.get_doc("Company", self.company)
		company.accounts_frozen_till_date = today()
		start, end = local_balances._window(company, today())
		self.assertTrue(start is None or start >= add_days(today(), 1))
		self.assertTrue(end is None or end >= start)

	def test_restricted_default_not_returned(self):
		with (
			patch.object(local_balances, "_ledger", return_value=[]),
			patch("frappe.get_list", return_value=[frappe._dict(name="unrelated", account_currency="INR")]),
		):
			snapshot = local_balances.get_books(self.company)
		self.assertFalse(any(snapshot["defaults"].values()))
		self.assertFalse(snapshot["stock_account"])

	def test_unsupported_precision_never_truncates(self):
		with patch.object(local_balances, "get_currency_precision", return_value=9):
			result = local_balances.get_books(self.company)
		self.assertEqual(result["precision"], 9)
		self.assertTrue(result["unsupported_precision"])
		self.assertFalse(result["can_read_ledger"])
		self.assertFalse(result["accounts"])
		self.assertFalse(any(result["permissions"].values()))

	def test_large_balance_keeps_minor_units(self):
		self.assertEqual(local_balances._amount("9007199254740992.37", 2), "9007199254740992.37")

	def test_warehouse_asset_accounts_match_purchase_controller(self):
		from erpnext.stock import get_warehouse_account_map

		company = "_Test Company with perpetual inventory"
		books = local_balances.get_books(company)
		self.assertTrue(books["permissions"]["purchase"])
		self.assertTrue(books["perpetual"])
		mapping = books["warehouse_accounts"]
		warehouse = "Stores - TCP1"
		native = get_warehouse_account_map(company)
		self.assertEqual(mapping[warehouse], native[warehouse].account)
		assets = {
			row.name for row in books["accounts"] if row.account_type == "Stock" and row.root_type == "Asset"
		}
		self.assertTrue(set(mapping.values()).issubset(assets))
		for name, account in mapping.items():
			self.assertEqual(native[name].account, account)
			self.assertFalse(native[name].is_group)

	def test_warehouse_inheritance_respects_visibility_and_inventory_mode(self):
		company = frappe.get_doc("Company", "_Test Company with perpetual inventory")
		accounts = [frappe._dict(name="Permitted", account_type="Stock", root_type="Asset")]
		parent = frappe._dict(name="Parent", is_group=1, company=company.name, account="Permitted")
		child = frappe._dict(name="Child", is_group=0, company=company.name, parent_warehouse="Parent")
		hidden = frappe._dict(name="Restricted", is_group=0, company=company.name, account="Private")
		disabled = frappe._dict(
			name="Disabled", is_group=0, company=company.name, account="Permitted", disabled=1
		)
		with (
			patch("frappe.get_list", return_value=[parent, child, hidden, disabled]) as warehouses,
			patch.object(local_balances, "get_company_stock_accounts", return_value=["Permitted", "Private"]),
		):
			self.assertEqual(local_balances._warehouse_accounts(company, accounts), {"Child": "Permitted"})
			warehouses.assert_called_once()
		child.account = None
		with patch("frappe.get_list", return_value=[child]):
			self.assertEqual(local_balances._warehouse_accounts(company, accounts), {})
		with patch.object(local_balances, "_can_read", return_value=False):
			self.assertEqual(local_balances._warehouse_accounts(company, accounts), {})
		company.enable_item_wise_inventory_account = 1
		self.assertEqual(local_balances._warehouse_accounts(company, accounts), {})
		company.enable_item_wise_inventory_account = company.enable_perpetual_inventory = 0
		self.assertEqual(local_balances._warehouse_accounts(company, accounts), {})
