# License: GNU General Public License v3. See license.txt
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import today

from erpnext.selling.local_masters import record, snapshot
from erpnext.selling.local_sales import save_draft
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalMasters(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")
		self.company = "_Test Company"
		self.directory = snapshot(self.company)

	def _payload(self, action):
		key = str(uuid4())
		values = {
			"task": "master",
			"action": action,
			"actor": frappe.session.user,
			"company": self.company,
			"currency": "INR",
			"operation": key,
			"date": today(),
			"title": "تجربة " + key[:8],
			"group": "_Test " + action.capitalize() + " Group",
		}
		if action == "item":
			values.update(
				code="" if self.directory["item"]["auto_code"] else "ITEM-" + key[:8],
				barcode="BC-" + key[:8],
				unit="_Test UOM",
				tracked=True,
			)
		else:
			values.update(type="Individual", mobile="")
			if action == "customer":
				values["territory"] = ""
		return values

	def test_party_creation_and_replay(self):
		for action in ("customer", "supplier"):
			data = self._payload(action)
			data["mobile"] = "+967777123456"
			result = record(data)
			self.assertEqual(result, record(data))
			doc = frappe.get_doc(action.capitalize(), result["name"])
			self.assertEqual(doc.get(action + "_name"), data["title"])
			self.assertEqual(doc.mobile_no, data["mobile"])
			self.assertTrue(doc.get(action + "_primary_contact"))
			self.assertRaises(frappe.ValidationError, record, data | {"title": "اسم جديد"})
			self.assertRaises(frappe.ValidationError, record, data | {"operation": str(uuid4())})

	def test_item_and_customer_can_feed_a_draft(self):
		item = self._payload("item")
		result = record(item)
		self.assertEqual(result, record(item))
		doc = frappe.get_doc("Item", result["name"])
		self.assertEqual(doc.item_name, item["title"])
		self.assertEqual(doc.stock_uom, item["unit"])
		unit = next(r for r in self.directory["item"]["units"] if r["name"] == doc.stock_uom)
		self.assertEqual(
			unit["whole"], bool(frappe.db.get_value("UOM", doc.stock_uom, "must_be_whole_number"))
		)
		self.assertTrue(doc.is_stock_item)
		self.assertEqual(doc.barcodes[0].barcode, item["barcode"])
		self.assertEqual(doc.barcodes[0].uom, item["unit"])
		self.assertFalse(frappe.db.exists("Stock Ledger Entry", {"item_code": doc.name}))
		customer = record(self._payload("customer"))
		draft = save_draft(
			actor=frappe.session.user,
			operation=str(uuid4()),
			company=self.company,
			customer=customer["name"],
			currency="INR",
			date=today(),
			lines=[{"code": doc.name, "qty": "1", "unit": doc.stock_uom}],
		)
		sale = frappe.get_doc("Sales Invoice", draft["name"])
		self.assertEqual(sale.customer, customer["name"])
		self.assertEqual(sale.items[0].item_code, doc.name)
		self.assertEqual(sale.docstatus, 0)
		other = self._payload("item")
		self.assertRaises(frappe.ValidationError, record, other | {"barcode": item["barcode"]})

	def test_reject_invalid_payloads(self):
		item = self._payload("item")
		for change in (
			{"unit": ""},
			{"currency": "YER"},
			{"group": "All Item Groups"},
			{"tracked": "0"},
			{"barcode": "<test>"},
			{"opening_stock": 42},
			{"date": "2099-01-01"},
			{"operation": "x"},
		):
			self.assertRaises(frappe.ValidationError, record, item | change)
		customer = self._payload("customer")
		self.assertRaises(frappe.ValidationError, record, customer | {"mobile": "+96"})
		self.assertRaises(frappe.PermissionError, record, customer | {"actor": "Guest"})

	def test_revoked_create_permission(self):
		data = self._payload("supplier")
		with patch("erpnext.selling.local_masters._can_create", return_value=False):
			self.assertIsNone(snapshot(self.company))
			self.assertRaises(frappe.PermissionError, record, data)
