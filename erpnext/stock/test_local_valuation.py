# License: GNU General Public License v3. See license.txt
from unittest.mock import patch

import frappe

from erpnext.stock import local_valuation
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalValuation(ERPNextTestSuite):
	def test_only_complete_positive_layers_are_cached(self):
		layers = local_valuation._layers
		self.assertEqual(layers("[[1,5.5],[2,7]]", "3"), [["1", "5.5"], ["2", "7"]])
		for raw in ("not a queue", "[[1,5]]", "[[-1,2],[4,5]]", "[[3,1.0000001]]", "[[3,null]]"):
			self.assertIsNone(layers(raw, "3"))

	def test_respects_permissions_and_bin_freshness(self):
		inventory = {
			"items": [frappe._dict(name="item", valuation_method="FIFO")],
			"warehouses": ["store"],
			"balances": [{"item": "item", "warehouse": "store", "qty": "2"}],
		}
		books = {"perpetual": False}
		with patch.object(local_valuation, "_can_read", return_value=False), patch.object(
			frappe, "get_list"
		) as fetch:
			local_valuation.add_valuation("Company", inventory, books, [])
			fetch.assert_not_called()
		bin_row = frappe._dict(item_code="item", warehouse="store", stock_value=50, actual_qty=2)
		sle = frappe._dict(
			item_code="item",
			warehouse="store",
			stock_value=49,
			qty_after_transaction=2,
			stock_queue="[[2,24.5]]",
		)
		with patch.object(local_valuation, "_can_read", return_value=True), patch.object(
			frappe, "get_list", side_effect=[[bin_row], [sle]]
		):
			local_valuation.add_valuation("Company", inventory, books, [])
		self.assertEqual(inventory["balances"][0]["value"], "50.000000")
		self.assertNotIn("layers", inventory["balances"][0])
