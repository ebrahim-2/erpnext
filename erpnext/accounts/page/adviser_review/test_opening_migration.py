# License: GNU General Public License v3. See license.txt
from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts.doctype.account.test_account import create_account
from erpnext.accounts.doctype.opening_invoice_creation_tool.test_opening_invoice_creation_tool import (
	make_customer,
)
from erpnext.accounts.page.adviser_review import opening_migration as migration
from erpnext.accounts.page.adviser_review.opening_review import SHEETS, undo_masters
from erpnext.stock.doctype.item.test_item import create_item
from erpnext.tests.utils import ERPNextTestSuite


def sheet(label, data):
	return {label: SHEETS[label][0] + "\n" + data}


class TestOpeningMigration(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")
		self.company = "_Test Company"
		self.day = today()
		if not frappe.db.exists(
			"Account", {"company": self.company, "account_type": "Temporary", "is_group": 0}
		):
			self.account("Temporary")

	def account(self, kind):
		return create_account(
			company=self.company,
			account_name="Opening " + uuid4().hex,
			account_currency="INR",
			account_type=kind,
			parent_account="Cash In Hand - _TC",
		)

	def migrate(self, sheets):
		args = dict(company=self.company, sheets=sheets, posting_date=self.day)
		plan = migration.preview(**args)
		self.assertRaises(frappe.ValidationError, migration.apply, **args, confirmation="stale")
		result = migration.apply(**args, confirmation=plan["confirmation"])
		self.assertEqual(result, migration.apply(**args, confirmation=plan["confirmation"]))
		self.assertRaises(frappe.ValidationError, undo_masters, self.company, result["batch"])
		self.assertRaises(frappe.ValidationError, migration.preview, **args)
		return result["mapping"]

	def test_cash_and_trial(self):
		cash = self.account("Cash")
		sheets = sheet("النقد", f"{cash},INR,150")
		self.assertRaises(
			frappe.ValidationError, migration.preview, self.company, sheets, add_days(self.day, 1)
		)
		self.assertRaises(
			frappe.ValidationError,
			migration.preview,
			self.company,
			sheet("النقد", f"{cash},USD,150"),
			self.day,
		)
		self.assertFalse(frappe.db.exists("GL Entry", {"account": cash}))
		je = self.migrate(sheets)[0][2]
		self.assertEqual(frappe.db.get_value("GL Entry", {"account": cash, "voucher_no": je}, "debit"), 150)
		a, b = self.account("Cash"), self.account("Cash")
		name = self.migrate(sheet("ميزان الافتتاح", f"{a},INR,25,0\n{b},INR,0,25"))[0][2]
		self.assertEqual(frappe.db.get_value("Journal Entry", name, "total_debit"), 25)

	def test_opening_inventory(self):
		code = create_item(uuid4().hex).name
		sheets = sheet("المخزون الافتتاحي", f"{code},_Test Warehouse - _TC,Nos,5,20,INR")
		self.assertIsNone(migration.preview(self.company, sheets, self.day)["temporary"])
		name = self.migrate(sheets)[0][2]
		self.assertFalse(
			frappe.db.exists("GL Entry", {"voucher_no": name, "voucher_type": "Stock Reconciliation"})
		)
		self.assertEqual(
			frappe.db.get_value("Bin", {"item_code": code}, ["actual_qty", "stock_value"]), (5, 100)
		)

	def test_catalog(self):
		code = create_item(uuid4().hex).name
		prices = frappe.get_doc(
			dict(doctype="Price List", price_list_name=uuid4().hex, currency="INR", selling=1)
		).insert()
		barcode = uuid4().hex
		data = sheet("الباركود", f"{barcode},{code},Nos") | sheet(
			"الأسعار", f"{code},Nos,{prices.name},INR,123"
		)
		self.migrate(data)
		self.assertEqual(frappe.db.get_value("Item Barcode", {"barcode": barcode}, "parent"), code)
		self.assertEqual(frappe.db.get_value("Item Price", {"item_code": code}, "price_list_rate"), 123)

	def test_open_invoices(self):
		customer = make_customer(uuid4().hex)
		supplier = frappe.get_doc(
			dict(
				doctype="Supplier",
				supplier_name=uuid4().hex,
				supplier_type="Company",
				supplier_group="_Test Supplier Group",
			)
		).insert()
		data = sheet("ديون العملاء", f"{customer},INR,90") | sheet(
			"الفواتير المفتوحة", f"شراء,{supplier.name},X01,INR,75"
		)
		records = self.migrate(data)
		for dt, entry, total in (("Sales Invoice", records[0], 90), ("Purchase Invoice", records[1], 75)):
			doc = frappe.get_doc(dt, entry[2])
			self.assertEqual(doc.docstatus, 1)
			self.assertEqual(doc.outstanding_amount, total)
			self.assertEqual(doc.is_opening, "Yes")

	def test_reordered_upload_and_previously_posted_rows(self):
		a, b = self.account("Cash"), self.account("Cash")
		lines = [f"{a},INR,10", f"{b},INR,20"]
		data = sheet("النقد", "\n".join(lines))
		plan = migration.preview(self.company, data, self.day)
		token = plan["confirmation"]
		changed = sheet("النقد", f"{a},INR,20\n{b},INR,20")
		self.assertRaises(frappe.ValidationError, migration.apply, self.company, changed, self.day, token)
		result = migration.apply(self.company, data, self.day, token)
		reordered = sheet("النقد", "\r\n".join(reversed(lines)))
		self.assertEqual(result, migration.apply(self.company, reordered, self.day, token))
		self.assertRaises(frappe.ValidationError, migration.preview, self.company, reordered, self.day)
		self.assertRaises(
			frappe.ValidationError, migration.preview, self.company, sheet("النقد", lines[0]), self.day
		)
		self.assertEqual(frappe.db.count("GL Entry", {"account": ["in", [a, b]]}), 2)

	def test_accounts_manager_can_review_but_cannot_import(self):
		from erpnext.accounts.page.adviser_review import industry_setup, opening_review

		user = frappe.get_doc(
			dict(
				doctype="User",
				email=uuid4().hex + "@example.com",
				first_name="Opening",
				send_welcome_email=0,
				roles=[{"role": "Accounts Manager"}],
			)
		).insert()
		with self.set_user(user.name):
			data = sheet("النقد", "A,INR,25")
			self.assertIn("النقد", opening_review.templates())
			self.assertTrue(industry_setup.options())
			self.assertRaises(frappe.PermissionError, industry_setup.prepare, self.company, "المطاعم")
			self.assertRaises(frappe.PermissionError, opening_review.import_masters, self.company, data, {})
			self.assertRaises(frappe.PermissionError, migration.preview, self.company, data, self.day)
			self.assertRaises(frappe.PermissionError, migration.apply, self.company, data, self.day, "test")

	def test_masters_retry_and_deliberate_reimport(self):
		from erpnext.accounts.page.adviser_review.opening_review import import_masters

		lines = [f"{uuid4().hex},صنف {i},Nos" for i in range(2)]
		data = sheet("الأصناف", "\n".join(lines))
		groups = {"item_group": "All Item Groups"}
		result = import_masters(self.company, data, groups)
		self.assertEqual(
			result, import_masters(self.company, sheet("الأصناف", "\n".join(reversed(lines))), groups)
		)
		undo_masters(self.company, result["batch"])
		again = import_masters(self.company, data, groups)
		self.assertNotEqual(again["batch"], result["batch"])
		self.assertEqual(again, import_masters(self.company, data, groups))

	def test_perpetual_inventory_posts_value_once(self):
		self.company = "_Test Company with perpetual inventory"
		warehouse = "Stores - TCP1"
		code = create_item(uuid4().hex, warehouse=warehouse, company=self.company).name
		sheets = sheet("المخزون الافتتاحي", f"{code},{warehouse},Nos,3,40,INR")
		temp = migration.preview(self.company, sheets, self.day)["temporary"]
		self.assertTrue(temp)
		name = self.migrate(sheets)[0][2]
		self.assertEqual(
			frappe.db.get_value("GL Entry", {"voucher_no": name, "account": temp}, "credit"), 120
		)
