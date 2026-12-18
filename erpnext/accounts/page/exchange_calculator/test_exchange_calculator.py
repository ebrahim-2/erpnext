# License: GNU General Public License v3. See license.txt

from datetime import date
from inspect import unwrap
from unittest import TestCase
from unittest.mock import patch

from frappe import _dict

from erpnext.accounts.page.exchange_calculator import exchange_calculator as calculator


class TestExchangeCalculator(TestCase):
	def setUp(self):
		self.api = self.enterContext(patch.object(calculator, "frappe"))
		self.api.throw.side_effect = ValueError
		self.api.get_cached_doc.return_value = _dict(allow_stale=0, stale_days=1)
		self.enterContext(patch.object(calculator, "_", side_effect=lambda text: text))
		self.enterContext(patch.object(calculator, "get_currency_precision", return_value=2))
		self.args = dict(
			from_currency="YER", to_currency="YRN", side="for_buying", amount="6", as_of="2026-12-17"
		)
		self.quote = _dict(name="sample", date=date(2026, 12, 17), exchange_rate=3)

	def convert(self, **kwargs):
		return unwrap(calculator.calculate)(**{**self.args, **kwargs})

	def test_permission_before_read_or_calculation(self):
		self.api.has_permission.side_effect = PermissionError
		for rate in ("", "3"):
			self.assertRaises(PermissionError, self.convert, manual_rate=rate)
		self.api.get_list.assert_not_called()

	def test_manual_rate_arabic_digits_and_decimal_rounding(self):
		result = self.convert(amount="١٫٥", manual_rate="٢٫٦٧")
		self.assertEqual(result["source"], "manual")
		self.assertEqual(result["converted"], "4.01")
		self.api.get_list.assert_not_called()
		self.api.get_cached_doc.assert_not_called()

	def test_direct_rate_and_priority(self):
		self.api.get_list.return_value = [self.quote]
		result = self.convert()
		self.assertEqual(result["converted"], "18.00")
		self.assertEqual(result["record"], "sample")
		self.assertEqual(result["date"], self.quote.date)
		self.assertFalse(result["inverse"])
		query = self.api.get_list.call_args.kwargs
		self.assertEqual(query["filters"]["date"], ["<=", self.quote.date])
		self.assertEqual(query["filters"]["for_buying"], 1)
		self.assertEqual(query["order_by"], "date desc, for_selling asc, name desc")

	def test_reverse_uses_opposite_side_and_divides_by_original_rate(self):
		self.api.get_list.side_effect = [[], [self.quote]]
		result = self.convert(amount="300000000")
		self.assertEqual(result["converted"], "100,000,000.00")
		self.assertTrue(result["inverse"])
		filters = self.api.get_list.call_args.kwargs["filters"]
		self.assertEqual(filters["for_selling"], 1)
		self.assertEqual(filters["from_currency"], "YRN")
		self.assertEqual(filters["to_currency"], "YER")

	def test_fresh_reverse_takes_priority_over_stale_direct(self):
		stale = _dict(self.quote)
		stale.date = date(2026, 12, 16)
		self.api.get_list.side_effect = [[stale], [self.quote]]
		result = self.convert()
		self.assertEqual(result["converted"], "2.00")
		self.assertTrue(result["inverse"])

	def test_missing_and_stale_quotes_do_not_convert(self):
		self.api.get_list.return_value = []
		self.assertEqual(self.convert(), {"source": "missing"})
		self.api.get_list.return_value = [self.quote]
		result = self.convert(as_of="2026-12-18")
		self.assertTrue(result["stale"])
		self.assertNotIn("converted", result)

	def test_reject_invalid_inputs_before_lookup(self):
		for invalid in (
			{"amount": "NaN"},
			{"amount": "1e9999"},
			{"amount": "٠"},
			{"manual_rate": "-1"},
			{"manual_rate": "1,200"},
			{"side": "invalid"},
			{"as_of": "2026-02-30"},
			{"from_currency": "YRN"},
			{"from_currency": "XYZ"},
		):
			with self.subTest(invalid=invalid):
				self.assertRaises(ValueError, self.convert, **invalid)
		self.api.get_list.assert_not_called()
