# License: GNU General Public License v3. See license.txt
from uuid import uuid4

import frappe
from frappe.utils import today

from erpnext.selling.local_sales import save_collection, save_draft
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalSales(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.args = {
			"actor": frappe.session.user,
			"operation": str(uuid4()),
			"company": "_Test Company",
			"customer": "_Test Customer",
			"currency": "INR",
			"date": today(),
			"lines": [
				{
					"code": "_Test Item",
					"qty": "2",
					"unit": frappe.db.get_value("Item", "_Test Item", "stock_uom"),
				}
			],
		}

	def test_replay_only_acknowledges_original_draft(self):
		result = save_draft(**self.args)
		self.assertEqual(result, save_draft(**self.args))
		doc = frappe.get_doc("Sales Invoice", result["name"])
		self.assertEqual(doc.docstatus, 0)
		self.assertEqual(doc.items[0].qty, 2)
		for ledger in ("GL Entry", "Payment Ledger Entry", "Stock Ledger Entry"):
			self.assertFalse(frappe.db.exists(ledger, {"voucher_no": doc.name}))
		self.args["lines"][0]["qty"] = "3"
		self.assertRaises(frappe.ValidationError, save_draft, **self.args)

	def test_reject_changed_actor_or_unit(self):
		self.assertRaises(frappe.PermissionError, save_draft, **{**self.args, "actor": "Guest"})
		self.args["lines"][0]["unit"] = "Other"
		self.assertRaises(frappe.ValidationError, save_draft, **self.args)

	def test_invalid_request_id(self):
		self.assertRaises(frappe.ValidationError, save_draft, **(self.args | {"operation": "invalid"}))

	def test_stock_respects_warehouse_access(self):
		from unittest.mock import patch

		from erpnext.selling.local_sales import _add_stock

		item = frappe._dict(name="_Test Item")
		with patch("frappe.has_permission", return_value=False), patch("frappe.get_list") as query:
			_add_stock([item], "_Test Company")
			query.assert_not_called()
		with patch("frappe.has_permission", return_value=True), patch(
			"frappe.get_list", side_effect=[["Stores"], [frappe._dict(item_code=item.name, quantity=3)]]
		) as query:
			_add_stock([item], "_Test Company")
			self.assertEqual(query.call_args_list[0].kwargs["filters"]["company"], "_Test Company")
			self.assertEqual(query.call_args.kwargs["filters"]["warehouse"], ["in", ["Stores"]])
			self.assertEqual(item.stock, 3)

	def test_invalid_quantity(self):
		for value in ("-1", "0", "NaN", "1e999", "1.0000001", "1234567890"):
			self.args["lines"][0]["qty"] = value
			self.assertRaises(frappe.ValidationError, save_draft, **self.args)

	def test_collection_is_a_replayable_draft(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		invoice = create_sales_invoice(rate=100, qty=1)
		invoice.reload()
		args = {k: v for k, v in self.args.items() if k != "lines"}
		args.update(
			against=invoice.name,
			account="Cash - _TC",
			amount="25",
			outstanding=str(invoice.outstanding_amount),
		)
		for changed in [{"currency": "YRN"}, {"amount": "101"}, {"amount": "0"}, {"outstanding": "50"}]:
			self.assertRaises(frappe.ValidationError, save_collection, **(args | changed))
		result = save_collection(**args)
		self.assertEqual(result, save_collection(**args))
		self.assertRaises(frappe.ValidationError, save_collection, **(args | {"amount": "10"}))
		doc = frappe.get_doc("Payment Entry", result["name"])
		self.assertEqual(doc.docstatus, 0)
		self.assertEqual(doc.references[0].allocated_amount, 25)
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": doc.name}))
		invoice.reload()
		self.assertEqual(invoice.outstanding_amount, 100)

	def test_post_collection_and_reverse_exactly_once(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
		from erpnext.selling.local_sales import post_collection, reverse_collection

		invoice = create_sales_invoice(rate=100, qty=1)
		args = {k: v for k, v in self.args.items() if k != "lines"}
		args.update(
			against=invoice.name,
			account="Cash - _TC",
			control=invoice.debit_to,
			amount="25",
			outstanding="100",
		)
		self.assertRaises(frappe.ValidationError, post_collection, **(args | {"outstanding": "90"}))
		self.assertRaises(frappe.PermissionError, post_collection, **(args | {"actor": "Guest"}))
		result = post_collection(**args)
		self.assertEqual(post_collection(**args), result)
		invoice.reload()
		self.assertEqual(invoice.outstanding_amount, 75)
		self.assertEqual(frappe.db.get_value("Payment Entry", result["name"], "docstatus"), 1)
		rev = dict(
			actor=args["actor"],
			operation=str(uuid4()),
			company=invoice.company,
			date=today(),
			original=args["operation"],
		)
		self.assertRaises(frappe.ValidationError, reverse_collection, **(rev | {"original": str(uuid4())}))
		self.assertEqual(reverse_collection(**rev), reverse_collection(**rev))
		invoice.reload()
		self.assertEqual(invoice.outstanding_amount, 100)
		self.assertEqual(frappe.db.get_value("Payment Entry", result["name"], "docstatus"), 2)

	def test_snapshot_sends_only_changed_sections(self):
		from erpnext.selling.local_sales import snapshot

		first = snapshot(self.args["company"])
		versions = first["versions"].copy()
		versions["customers"] = "old"
		second = snapshot(self.args["company"], versions=versions)
		self.assertEqual(first["customers"], second["customers"])
		for section in (
			"orders",
			"pos",
			"schedule",
			"operations",
			"items",
			"recent",
			"books",
			"fx",
			"taxes",
			"approvals",
			"settlement",
			"collections",
			"payables",
			"inventory",
			"masters",
			"cash_count",
		):
			self.assertNotIn(section, second)
		self.assertEqual(first["versions"], second["versions"])

	def test_offline_access_window(self):
		from erpnext.selling.local_sales import snapshot

		before = frappe.conf.get("local_offline_hours")
		try:
			for hours, expected in [(336, 336), (800, 720), (48, 48), (-1, 1)]:
				frappe.conf.local_offline_hours = hours
				self.assertEqual(snapshot(self.args["company"])["offline_hours"], expected)
		finally:
			if before is None:
				frappe.conf.pop("local_offline_hours", None)
			else:
				frappe.conf.local_offline_hours = before
