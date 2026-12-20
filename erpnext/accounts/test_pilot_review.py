# License: GNU General Public License v3. See license.txt

from decimal import Decimal

import frappe

from erpnext.accounts.pilot_review import compare_statement, quote_for
from erpnext.tests.utils import ERPNextTestSuite, change_settings

HEADER = "رقم الحوالة,النوع,العملة,المبلغ,عملة العمولة,العمولة"


class TestPilotReview(ERPNextTestSuite):
	def test_malformed_network_csv(self):
		self.assertRaises(frappe.ValidationError, compare_statement, [], HEADER + '\n"X,صادرة,YER,1,,0')

	def test_unreceived_principal_does_not_hide_separate_fee(self):
		row = frappe._dict(
			status="جاهزة للاستلام",
			reference_no="ABC",
			direction="واردة",
			fee=5,
			fee_currency="YRN",
			sent_currency="YER",
			sent_amount=100,
		)
		result = compare_statement([row], HEADER, "YRN,100,95")
		self.assertEqual(result["closing"], [["YRN", "100", "95", "95", "0"]])
		self.assertEqual(result["totals"], [["YRN", "0", "0", "5", "0", "5"]])
		self.assertEqual(result["issues"][0][0], "ABC")

	def test_branch_cutoff_and_latest_quote_in_either_direction(self):
		direct = frappe._dict(
			cost_center="A",
			date="2026-06-01",
			from_currency="USD",
			to_currency="YRN",
			buying_rate=100,
			selling_rate=110,
		)
		reverse = frappe._dict(
			cost_center="A",
			date="2026-06-02",
			from_currency="YRN",
			to_currency="USD",
			buying_rate=0.005,
			selling_rate=0.008,
		)

		def quote(day, buy=True):
			return quote_for([direct, reverse], "A", "USD", "YRN", day, buy)

		with change_settings("Accounts Settings", allow_stale=0, stale_days=2):
			self.assertEqual(quote("2026-06-01"), Decimal("100"))
			self.assertEqual(quote("2026-06-01", False), Decimal("110"))
			self.assertEqual(quote("2026-06-03"), Decimal("125"))
			self.assertEqual(quote("2026-06-03", False), Decimal("200"))
			self.assertIsNone(quote("2026-06-04"))
