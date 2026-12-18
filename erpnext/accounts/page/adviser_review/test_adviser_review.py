# License: GNU General Public License v3. See license.txt

from inspect import unwrap
from unittest import TestCase
from unittest.mock import Mock, patch

from frappe import _dict

from erpnext.accounts.page.adviser_review import adviser_review


class TestAdviserReview(TestCase):
	def setUp(self):
		self.api = self.enterContext(patch.object(adviser_review, "frappe"))
		self.api.throw.side_effect = ValueError
		self.api.has_permission.return_value = True
		self.api.get_list.return_value = [{"name": "visible"}]
		self.doc = _dict(
			is_group=0,
			default_currency="YRN",
			cost_center="Main",
			default_warehouse="Depot",
			check_permission=Mock(),
		)
		for field in adviser_review.ACCOUNT_DEFAULTS:
			self.doc[field] = field
		self.api.get_doc.return_value = self.doc
		self.year = self.enterContext(patch.object(adviser_review, "get_fiscal_year", return_value=("2026",)))
		self.enterContext(patch.object(adviser_review, "today", return_value="2026-12-17"))
		self.review = unwrap(adviser_review.review)

	def test_role_and_company_checked_before_any_lookup(self):
		self.api.only_for.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.review("Shop")
		self.api.only_for.assert_called_once_with(("Accounts Manager", "System Manager"))
		self.api.get_doc.assert_not_called()
		self.api.only_for.side_effect = None
		self.doc.check_permission.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.review("Shop")
		self.doc.check_permission.assert_called_once_with("read")
		self.doc.check_permission.side_effect = None
		self.doc.is_group = 1
		with self.assertRaises(ValueError):
			self.review("Shop")
		self.year.assert_not_called()
		self.api.get_list.assert_not_called()

	def test_scopes_active_defaults_to_the_company_and_current_year(self):
		result = self.review("Shop")
		self.assertEqual(result["currency"], "YRN")
		self.assertEqual(list(result["checks"].values()), ["ready"] * 9)
		self.year.assert_called_once_with("2026-12-17", company="Shop", raise_on_missing=False)
		for call in self.api.get_list.call_args_list:
			filters = call.kwargs["filters"]
			if call.args[0] in ("Warehouse", "Account", "Cost Center"):
				self.assertEqual(
					(filters["company"], filters["is_group"], filters["disabled"]), ("Shop", 0, 0)
				)
			if filters["name"] == "default_cash_account":
				self.assertEqual(filters["account_type"], "Cash")

	def test_missing_restricted_and_unverified_settings_are_distinct(self):
		self.api.has_permission.side_effect = lambda doctype, mode: doctype != "Account"
		self.year.return_value = False
		self.doc.cost_center = None
		self.api.get_list.return_value = []
		checks = self.review("Shop")["checks"]
		self.assertEqual(checks["cost_center"], "missing")
		self.assertEqual(checks["fiscal_year"], "missing")
		self.assertEqual(checks["default_cash_account"], "restricted")
		self.assertEqual(checks["default_warehouse"], "review")
		self.assertEqual(
			[call.args[0] for call in self.api.get_list.call_args_list], ["Currency", "Warehouse"]
		)
