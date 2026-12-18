# License: GNU General Public License v3. See license.txt

from datetime import date
from inspect import unwrap
from unittest import TestCase
from unittest.mock import patch

from frappe import _dict

from erpnext.accounts.page.debt_book import debt_book


class TestDebtBook(TestCase):
	def setUp(self):
		self.api = self.enterContext(patch.object(debt_book, "frappe"))
		self.api.session.user = "collector@example.com"
		self.api.throw.side_effect = ValueError
		self.fields = self.enterContext(patch.object(debt_book, "get_permitted_fields", return_value=[]))
		self.enterContext(patch.object(debt_book, "today", return_value="2026-12-17"))

	def test_open_totals_and_credits_use_same_scope(self):
		rows = [
			_dict(name="A", due_date="2026-12-16", outstanding_amount=100),
			_dict(name="B", due_date="2026-12-17", outstanding_amount=10),
		]
		promise = _dict(reference_name="A", name="TD")
		self.api.get_list.side_effect = [rows, [promise], [], [], []]
		result = unwrap(debt_book.overview)("Shop", "Buyer")
		self.assertTrue(result["rows"][0].overdue)
		self.assertFalse(result["rows"][1].overdue)
		self.assertEqual(result["rows"][0].promise, promise)
		_, tasks, outstanding, late, credits = self.api.get_list.call_args_list
		self.assertEqual(tasks.kwargs["filters"]["allocated_to"], self.api.session.user)
		for call in (outstanding, late, credits):
			self.assertEqual(call.kwargs["group_by"], "party_account_currency")
			self.assertEqual(call.kwargs["filters"]["company"], "Shop")
			self.assertEqual(call.kwargs["filters"]["customer"], "Buyer")
			self.assertEqual(call.kwargs["filters"]["docstatus"], 1)
		self.assertEqual(outstanding.kwargs["filters"]["outstanding_amount"], [">", 0])
		self.assertEqual(late.kwargs["filters"]["due_date"], ["<", "2026-12-17"])
		self.assertEqual(credits.kwargs["filters"]["outstanding_amount"], ["<", 0])

	def test_read_access_checked_before_totals(self):
		self.api.get_doc.return_value.check_permission.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			unwrap(debt_book.overview)("Restricted")
		self.api.get_list.assert_not_called()

	def test_promise_is_an_individual_task(self):
		invoice = self.api.get_doc.return_value
		invoice.docstatus = 1
		invoice.outstanding_amount = 100
		self.api.get_list.return_value = []
		unwrap(debt_book.record_promise)("A", "2026-12-18")
		invoice.check_permission.assert_called_once_with("read")
		invoice.save.assert_not_called()
		task = self.api.new_doc.return_value
		values = task.update.call_args.args[0]
		self.assertEqual(values["date"], date(2026, 12, 18))
		self.assertEqual(values["reference_name"], "A")
		self.assertEqual(values["allocated_to"], self.api.session.user)
		task.insert.assert_called_once_with()

	def test_reject_ineligible_promises(self):
		invoice = self.api.get_doc.return_value
		for status, amount, day, tasks in [
			(0, 100, "2026-12-18", []),
			(1, 0, "2026-12-18", []),
			(1, -10, "2026-12-18", []),
			(1, 100, "2026-12-16", []),
			(1, 100, "2026-12-18", [_dict(reference_name="A")]),
		]:
			invoice.docstatus = status
			invoice.outstanding_amount = amount
			self.api.get_list.return_value = tasks
			with self.assertRaises(ValueError):
				unwrap(debt_book.record_promise)("A", day)
		self.api.new_doc.assert_not_called()

	def test_aging_windows_cover_each_overdue_day_once(self):
		from frappe.utils import add_days

		day = "2026-12-17"
		views = debt_book._views({"company": "Shop"}, day)
		for i in range(91):
			due = add_days(day, -i)
			in_range = [
				key
				for key in ("to30", "to60", "to90")
				if views[key]["due_date"][1][0] <= due <= views[key]["due_date"][1][1]
			]
			self.assertEqual(in_range, ["to" + str(30 * ((i - 1) // 30 + 1))] if i else [])
		self.assertEqual(views["over90"]["due_date"], ["<", add_days(day, -90)])
		self.assertEqual(views["today"]["due_date"], day)
		self.assertEqual(views["upcoming"]["due_date"], [">", day])

	def test_supplier_invoices_only_and_aging_totals_ignore_page_limit(self):
		rows = [_dict(name="PI", due_date="2026-11-17", outstanding_amount=1)]
		promise = _dict(reference_name="PI", name="TD", date="2026-12-01")
		period = [_dict(party_account_currency="YRN", amount=10, count=4)]
		self.api.get_list.side_effect = [rows, [promise], [], [], [], period]
		result = unwrap(debt_book.overview)("Shop", supplier="Vendor", party_type="Supplier", view="to30")
		self.assertEqual(result["rows"][0].days_late, 30)
		self.assertTrue(result["rows"][0].promise_late)
		self.assertEqual(result["period_totals"], period)
		self.assertEqual(
			self.api.get_list.call_args_list[1].kwargs["filters"]["reference_type"], "Purchase Invoice"
		)
		for call in self.api.get_list.call_args_list:
			if call.args[0] == "ToDo":
				continue
			self.assertEqual(call.args[0], "Purchase Invoice")
			self.assertEqual(call.kwargs["filters"]["supplier"], "Vendor")
			self.assertNotIn("customer", call.kwargs["filters"])

	def test_selected_party_advances_use_party_currency(self):
		for kind, side, field in (
			("Supplier", "Pay", "paid_to_account_currency"),
			("Customer", "Receive", "paid_from_account_currency"),
		):
			self.fields.return_value = [field, "unallocated_amount"]
			self.api.get_list.return_value = [{field: "YER", "amount": 80}, {field: "YRN", "amount": 5}]
			advances = debt_book._advances("Shop", kind, "Party")
			self.assertEqual(advances, [{"currency": "YER", "amount": 80}, {"currency": "YRN", "amount": 5}])
			self.assertEqual(self.api.get_list.call_args.kwargs["group_by"], field)
			self.assertEqual(self.api.get_list.call_args.kwargs["filters"]["payment_type"], side)

	def test_customer_explicit_credit_limit_and_no_forbidden_profile_fields(self):
		doc = self.api.get_doc.return_value
		doc.credit_limits = [_dict(company="Other", credit_limit=1), _dict(company="Shop", credit_limit=90)]
		org = _dict(name="Shop", default_currency="YER")
		self.fields.return_value = ["credit_limits", "credit_limit"]
		profile = debt_book._profile(org, "Customer", "Buyer")
		self.assertEqual(profile, {"limit": {"amount": 90, "currency": "YER"}, "advances": None})
		self.fields.return_value = []
		self.assertEqual(debt_book._profile(org, "Customer", "Buyer"), {"advances": None})

	def test_supplier_promise_targets_purchase_invoice(self):
		doc = self.api.get_doc.return_value
		doc.docstatus = 1
		doc.outstanding_amount = 300
		self.api.get_list.return_value = []
		unwrap(debt_book.record_promise)("PI-1", "2026-12-17", "Supplier")
		self.assertEqual(
			self.api.new_doc.return_value.update.call_args.args[0]["reference_type"], "Purchase Invoice"
		)

	def test_party_type_is_closed_and_matches_selector(self):
		for args in (
			{"party_type": "User"},
			{"party_type": "Supplier", "customer": "Bad"},
			{"party_type": "Customer", "supplier": "Bad"},
		):
			with self.assertRaises(ValueError):
				unwrap(debt_book.overview)("Shop", **args)
		self.api.get_list.assert_not_called()
