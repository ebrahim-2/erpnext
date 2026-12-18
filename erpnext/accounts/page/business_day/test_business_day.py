# License: GNU General Public License v3. See license.txt

from datetime import date
from inspect import unwrap
from unittest import TestCase
from unittest.mock import patch

from erpnext.accounts.page.business_day import business_day


class TestBusinessDay(TestCase):
	def setUp(self):
		self.api = self.enterContext(patch.object(business_day, "frappe"))
		self.api.throw.side_effect = ValueError
		self.overview = unwrap(business_day.get_overview)
		self.api.get_list.return_value = []

	def test_invoice_totals_preserve_negative_returns_and_original_currencies(self):
		rows = [
			{"currency": "YER", "amount": -1250, "net": -1250, "count": 1},
			{"currency": "YRN", "amount": 4000, "net": 3950, "count": 3},
		]
		self.api.get_list.return_value = rows
		result = self.overview("Shop", "2026-12-17")
		for key, call in zip(("sales", "purchases"), self.api.get_list.call_args_list[:2], strict=True):
			self.assertEqual(result[key]["rows"], rows)
			self.assertEqual(call.kwargs["group_by"], "currency")
			self.assertIn({"SUM": "grand_total", "as": "amount"}, call.kwargs["fields"])
			self.assertIn({"SUM": "net_total", "as": "net"}, call.kwargs["fields"])
			self.assertEqual(
				call.kwargs["filters"],
				{"company": "Shop", "docstatus": 1, "posting_date": date(2026, 12, 17)},
			)
			self.assertEqual(result[key]["filters"], call.kwargs["filters"])

	def test_payments_group_by_cash_side_and_exclude_transfers(self):
		self.api.has_permission.side_effect = lambda doctype, perm: doctype == "Payment Entry"
		result = self.overview("Shop", "2026-12-17")
		self.assertEqual(set(result), {"receipts", "payments"})
		cases = [
			("receipts", "Receive", "paid_to_account_currency", "received_amount"),
			("payments", "Pay", "paid_from_account_currency", "paid_amount"),
		]
		for (key, kind, currency, amount), call in zip(cases, self.api.get_list.call_args_list, strict=True):
			self.assertEqual(call.args, ("Payment Entry",))
			self.assertEqual(call.kwargs["group_by"], currency)
			self.assertIn({"SUM": amount, "as": "amount"}, call.kwargs["fields"])
			self.assertEqual(call.kwargs["filters"]["payment_type"], kind)
			self.assertEqual(result[key]["filters"], call.kwargs["filters"])
			self.assertEqual(result[key]["currency_field"], currency)

	def test_no_read_access_never_queries_totals(self):
		self.api.has_permission.return_value = False
		self.assertEqual(self.overview("Shop", "2026-12-17"), {})
		self.api.get_list.assert_not_called()

	def test_denied_company(self):
		self.api.get_doc.return_value.check_permission.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.overview("Restricted", "2026-12-17")
		self.api.get_list.assert_not_called()

	def test_date_required(self):
		with self.assertRaises(ValueError):
			self.overview("Shop", "")
		self.api.get_list.assert_not_called()
