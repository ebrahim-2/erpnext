# License: GNU General Public License v3. See license.txt
from unittest.mock import patch

import frappe

from erpnext.accounts import local_timeline
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalTimeline(ERPNextTestSuite):
	def test_scoped_to_company_actor_and_readable_amount_currency_pairs(self):
		def read(dt, **kwargs):
			self.assertEqual(dt, "Sales Invoice")
			self.assertEqual(kwargs["filters"], {"company": "A", "owner": frappe.session.user})
			self.assertNotIn("grand_total", kwargs["fields"])
			self.assertNotIn("customer", kwargs["fields"])
			return [frappe._dict(name="I-1", modified="2026-12-18", docstatus=1)]

		with (
			patch.object(frappe, "has_permission", side_effect=lambda dt, p: dt == "Sales Invoice"),
			patch.object(local_timeline, "_visible", return_value={"company", "grand_total"}),
			patch.object(frappe, "get_list", side_effect=read) as query,
		):
			rows = local_timeline.snapshot("A", "YER")
			query.assert_called_once()
		self.assertEqual(len(rows), 1)
		self.assertIsNone(rows[0]["party"])
		self.assertNotIn("amount", rows[0])
		self.assertEqual(rows[0]["changes"], [])

	def test_no_permission_no_query(self):
		with (
			patch.object(frappe, "has_permission", return_value=False),
			patch.object(frappe, "get_list") as query,
		):
			self.assertEqual(local_timeline.snapshot("A", "YER"), [])
			query.assert_not_called()

	def test_only_readable_changes_and_exact_voucher_pairs(self):
		key = ("Sales Invoice", "I-1")
		rows = {key: {"changes": []}, ("Payment Entry", "P-1"): {"changes": []}}
		data = '{"changed":[["docstatus",0,1],["notes","private","secret"],["due_date","a","b"]]}'
		version = frappe._dict(ref_doctype=key[0], docname=key[1], creation="2026-12-18", data=data)
		wrong_pair = version.copy().update(docname="P-1")
		with (
			patch.object(frappe, "has_permission", return_value=True),
			patch.object(local_timeline, "_visible", return_value={"ref_doctype", "docname", "data"}),
			patch.object(frappe, "get_list", return_value=[version, wrong_pair]) as query,
		):
			local_timeline._versions(rows, {key[0]: {"docstatus", "notes"}}, frappe.session.user)
			self.assertEqual(query.call_args.kwargs["filters"]["owner"], frappe.session.user)
		self.assertEqual(rows[key]["changes"], [{"at": "2026-12-18", "fields": [["docstatus", 0, 1]]}])
		self.assertEqual(rows[("Payment Entry", "P-1")]["changes"], [])
		for invalid in ("", "null", '{"changed":[["company","a","b"],["docstatus",0,1]]}'):
			self.assertEqual(local_timeline._changes(invalid, {"docstatus"}), [])

	def test_linked_payments_require_visible_invoice_and_payment(self):
		invoice = "Sales Invoice", "I-1"
		payment = "Payment Entry", "P-1"
		rows = {invoice: {"links": []}, payment: {"links": []}}
		values = [
			frappe._dict(parent="P-1", reference_doctype="Sales Invoice", reference_name=name)
			for name in ("I-1", "I-1", "PRIVATE")
		]
		original = frappe.get_list

		def read(dt, *args, **kwargs):
			if dt != "Payment Entry Reference":
				return original(dt, *args, **kwargs)
			self.assertEqual(kwargs["parent_doctype"], "Payment Entry")
			self.assertEqual(kwargs["filters"]["parent"], ["in", ["P-1"]])
			return values

		with patch.object(frappe, "get_list", side_effect=read):
			local_timeline._references(rows)
		self.assertEqual(rows[invoice]["links"], [payment])
		self.assertEqual(rows[payment]["links"], [invoice])
