# License: GNU General Public License v3. See license.txt
import json
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import frappe
from frappe.utils import today

from erpnext.accounts import local_backup, local_control, pilot_review
from erpnext.accounts.page.adviser_review import opening_review as opening
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalControl(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Company")
		self.company = "_Test Company"

	def test_limits(self):
		policy = frappe._dict(maximum=100, discount=5, warehouse="A", allow_rate=1)
		base = dict(doctype="Sales Invoice", base_grand_total=100, warehouse="A")
		local_control.enforce(frappe._dict(base), "before_submit", policy)
		for values in [
			{"warehouse": "B"},
			{"base_grand_total": 101},
			{"is_return": 1},
			{"additional_discount_percentage": 6},
			{"items": [frappe._dict(price_list_rate=100, rate=94)]},
		]:
			self.assertRaises(
				frappe.PermissionError,
				local_control.enforce,
				frappe._dict({**base, **values}),
				"before_submit",
				policy,
			)
		self.assertRaises(
			frappe.PermissionError, local_control.enforce, frappe._dict(base), "before_cancel", policy
		)

	def test_branch_and_amount_apply_to_submit_and_cancel(self):
		policy = frappe._dict(
			maximum=100, discount=5, warehouse="A", cost_center="C", allow_rate=1, allow_cancel=1
		)
		base = dict(doctype="Sales Invoice", base_grand_total=100, warehouse="A", cost_center="C")
		for method in ("before_submit", "before_cancel"):
			local_control.enforce(frappe._dict(base), method, policy)
			for changes in (
				{"base_grand_total": -101},
				{"taxes": [{"cost_center": "Other"}]},
				{"packed_items": [{"target_warehouse": "Other"}]},
				{"set_from_warehouse": "Other"},
				{"write_off_amount": 5, "write_off_cost_center": "Other"},
			):
				with self.subTest(method=method, changes=changes):
					self.assertRaises(
						frappe.PermissionError,
						local_control.enforce,
						frappe._dict(base | changes),
						method,
						policy,
					)

	def test_stock_limit_counts_both_sides_without_float_rounding(self):
		policy = frappe._dict(maximum=0.3, discount=100)
		doc = frappe._dict(
			doctype="Stock Reconciliation",
			items=[{"amount_difference": 0.1}, {"amount_difference": -0.2}],
		)
		local_control.enforce(doc, "before_submit", policy)
		doc["items"][0]["amount_difference"] = 0.2
		self.assertRaises(frappe.PermissionError, local_control.enforce, doc, "before_submit", policy)

	def test_native_invoice_hooks(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		self.load_test_records("Sales Invoice")
		submitted = create_sales_invoice()
		draft = create_sales_invoice(do_not_submit=True)
		frappe.get_doc(
			dict(
				doctype="Local Operator Policy",
				company=self.company,
				user=frappe.session.user,
				maximum=50,
				allow_cancel=1,
			)
		).insert()
		self.assertRaises(frappe.PermissionError, draft.submit)
		self.assertRaises(frappe.PermissionError, submitted.cancel)
		self.assertEqual(frappe.db.get_value("Sales Invoice", draft.name, "docstatus"), 0)
		self.assertEqual(frappe.db.get_value("Sales Invoice", submitted.name, "docstatus"), 1)
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": draft.name}))

	def test_sales_only_rechecks_queued_writes_but_allows_receipt_replay(self):
		from erpnext.accounts.local_journal import post
		from erpnext.accounts.test_local_journal import _line
		from erpnext.selling.local_sales import save_draft

		self.load_test_records("Journal Entry")
		self.load_test_records("Sales Invoice")
		common = dict(actor=frappe.session.user, company=self.company, currency="INR", date=today())
		journal = dict(
			**common,
			operation=str(uuid4()),
			remark="تحويل إلى البنك",
			lines=[_line("_Test Bank - _TC", debit="120.25"), _line("_Test Cash - _TC", credit="120.25")],
		)
		accepted = post(**journal)
		frappe.get_doc(
			dict(
				doctype="Local Operator Policy",
				company=self.company,
				user=frappe.session.user,
				sales_only=1,
			)
		).insert()
		self.assertEqual(post(**journal), accepted)
		self.assertRaises(frappe.PermissionError, post, **(journal | {"operation": str(uuid4())}))
		draft = save_draft(
			**common,
			operation=str(uuid4()),
			customer="_Test Customer",
			lines=[
				dict(code="_Test Item", qty="2", unit=frappe.db.get_value("Item", "_Test Item", "stock_uom"))
			],
		)
		self.assertEqual(frappe.db.get_value("Sales Invoice", draft["name"], "docstatus"), 0)

	def test_operator(self):
		from erpnext.selling.local_sales import snapshot

		frappe.get_doc(
			dict(
				doctype="Local Operator Policy",
				company=self.company,
				user=frappe.session.user,
				sales_only=1,
				maximum=50,
				discount=0,
			)
		).insert()
		doc = frappe._dict(doctype="Payment Entry", company=self.company, base_paid_amount=60)
		self.assertRaises(frappe.PermissionError, local_control.authorize, doc, "before_submit")
		result = snapshot(self.company)
		self.assertFalse(result["inventory"])
		self.assertFalse(result["masters"])
		self.assertFalse(result["collections"])
		self.assertFalse(any(result["books"]["permissions"].values()))
		for key in ("profit", "accounts", "buy_items", "recent", "can_read_ledger"):
			self.assertFalse(result["books"][key])

	def test_network(self):
		row = frappe._dict(
			reference_no="X",
			direction="صادرة",
			sent_currency="YER",
			sent_amount=20,
			fee=1,
			fee_currency="YRN",
		)
		header = "رقم الحوالة,النوع,العملة,المبلغ,عملة العمولة,العمولة"
		line = "\nX,صادرة,YER,٢٠,YRN,١"
		result = pilot_review.compare_statement([row], header + line, "YER,100,80\nYRN,20,19")
		self.assertEqual(len(result["closing"]), 2)
		self.assertFalse(result["issues"])
		self.assertEqual(len(result["totals"]), 2)
		self.assertEqual(len(pilot_review.compare_statement([row], header + line + line)["issues"]), 1)
		self.assertRaises(
			frappe.ValidationError, pilot_review.compare_statement, [row], header + line.replace("٢٠", "NaN")
		)

	def test_quote(self):
		record = frappe._dict(
			date=today(),
			from_currency="USD",
			to_currency="YRN",
			buying_rate=100,
			selling_rate=125,
			cost_center="A",
		)
		self.assertEqual(pilot_review.quote_for([record], "A", "YRN", "USD", today(), True), Decimal("0.008"))
		self.assertIsNone(pilot_review.quote_for([record], "B", "YRN", "USD", today(), True))

	def test_batch(self):
		self.load_test_records("Purchase Invoice")
		code = str(uuid4())
		sheets = {"الأصناف": opening.SHEETS["الأصناف"][0] + f"\n{code},Test,Nos"}
		result = opening.import_masters(self.company, sheets, {"item_group": "All Item Groups"})
		self.assertTrue(opening.review_batch(self.company, sheets)["errors"])
		opening.undo_masters(self.company, result["batch"])
		self.assertFalse(frappe.db.exists("Item", code))
		self.assertRaises(frappe.ValidationError, opening.undo_masters, self.company, result["batch"])

	def test_backup(self):
		with TemporaryDirectory() as directory:
			root = Path(directory)
			records = {}
			for key in local_backup.PARTS:
				path = root / key
				path.write_bytes(b"test")
				records[key] = {"name": key, "sha256": local_backup._digest(path)}
			(root / "manifest.json").write_text(json.dumps({"files": records}))
			self.assertEqual(set(local_backup.verify(root)), set(records))
			self.assertRaises(ValueError, local_backup.restore_drill, root, "live.example.org")
			(root / "db").write_bytes(b"changed")
			self.assertRaises(ValueError, local_backup.verify, root)

	def test_bad_device_and_operation_ids_are_validation_errors(self):
		from unittest.mock import patch

		from erpnext.selling.local_sales import _operation_key

		with patch("frappe.get_request_header", return_value="invalid"):
			self.assertRaises(frappe.ValidationError, local_control.pulse, self.company, 0, 0, 1)
		for value in (None, [], 1, "invalid"):
			self.assertRaises(frappe.ValidationError, _operation_key, frappe.session.user, value)

	def test_revocation_and_upgrade(self):
		from unittest.mock import patch

		from erpnext.selling.local_sales import check_profile

		key = str(uuid4())
		with patch("frappe.get_request_header", return_value=key), patch.dict(
			frappe.conf, {"local_min_client_version": 22, "local_revoked_profiles": ["other"]}
		), patch.dict(frappe.local.response_headers):
			self.assertTrue(local_control.pulse(self.company, 2, 1, 21)["upgrade"])
			frappe.db.set_value("Local Work Device", key, "revoked", 1)
			self.assertRaises(frappe.PermissionError, check_profile)
			self.assertEqual(frappe.local.response_headers["X-ERPNext-Profile-Revoked"], "1")
