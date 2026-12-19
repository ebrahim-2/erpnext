# License: GNU General Public License v3. See license.txt
from uuid import uuid4

import frappe
from frappe.utils import today

from erpnext.selling import local_orders
from erpnext.stock import local_inventory
from erpnext.stock.doctype.item.test_item import create_item
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalOrders(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")
		self.company = "_Test Company with perpetual inventory"
		self.wh = "Stores - TCP1"
		self.code = create_item(
			"Order-" + uuid4().hex, is_purchase_item=1, warehouse=self.wh, company=self.company
		).name

	def body(self, mode, source=""):
		sale = mode not in ("purchaseOrder", "purchaseReceipt")
		body = dict(
			actor=frappe.session.user,
			company=self.company,
			date=today(),
			currency="INR",
			operation=str(uuid4()),
			task="order",
			mode=mode,
			trade="sale" if sale else "purchase",
			party="_Test Customer" if sale else "_Test Supplier",
			due=today(),
			warehouse=self.wh,
			reserve=False,
			source=source,
			lines=[
				dict(
					code=self.code,
					qty="1" if sale else "2",
					rate="125" if sale else "100",
					unit="Nos",
					account="Sales - TCP1" if sale else "Cost of Goods Sold - TCP1",
				)
			],
			total="125" if sale else "200",
		)
		if mode in local_orders.MOVES:
			body["stock"] = {"warehouse": self.wh, "before": {self.code: "2" if sale else "0"}}
			if not sale:
				body["stock"]["account"] = "Stock In Hand - TCP1"
		return body

	def submit(self, body):
		ack = local_orders.record(body)
		self.assertEqual(local_orders.record(body), ack)
		doc = frappe.get_doc(local_orders.MODES[body["mode"]], ack["name"])
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual(doc.grand_total, float(body["total"]))
		return doc

	def test_quotation_to_sales_order(self):
		body = self.body("quotation")
		doc = self.submit(body)
		order = self.submit(self.body("salesOrder", body["operation"]))
		self.assertEqual(order.items[0].prevdoc_docname, doc.name)
		self.assertEqual(order.items[0].quotation_item, doc.items[0].name)
		self.assertRaises(
			frappe.ValidationError, local_orders.record, self.body("salesOrder", body["operation"])
		)

	def test_purchase_to_delivery(self):
		purchase = self.body("purchaseOrder")
		po = self.submit(purchase)
		receipt = self.submit(self.body("purchaseReceipt", purchase["operation"]))
		self.assertEqual(receipt.items[0].purchase_order, po.name)
		so = self.body("salesOrder")
		order = self.submit(so)
		delivery = self.submit(self.body("deliveryNote", so["operation"]))
		self.assertEqual(delivery.items[0].against_sales_order, order.name)
		self.assertEqual(
			frappe.db.get_value("Bin", {"item_code": self.code, "warehouse": self.wh}, "actual_qty"), 1
		)

	def test_invalid_requests(self):
		data = self.body("purchaseOrder")
		for change in (
			{"total": "201"},
			{"mode": "payment"},
			{"trade": "sale"},
			{"source": "invalid"},
			{"warehouse": ""},
		):
			self.assertRaises(
				frappe.ValidationError, local_orders.record, self.body("purchaseOrder") | change
			)
		self.assertRaises(frappe.PermissionError, local_orders.record, data | {"reserve": True})
		self.assertRaises(frappe.PermissionError, local_orders.record, data | {"actor": "Guest"})
		self.assertFalse(frappe.db.exists("Purchase Order Item", {"item_code": self.code}))

	def test_reservation(self):
		self.submit(self.body("purchaseReceipt"))
		with self.change_settings("Stock Settings", {"enable_stock_reservation": 1}):
			doc = self.submit(self.body("salesOrder") | {"reserve": True})
			self.assertEqual(
				frappe.db.get_value(
					"Stock Reservation Entry", {"voucher_no": doc.name, "docstatus": 1}, "reserved_qty"
				),
				1,
			)

	def test_reorder_level(self):
		item = frappe.get_doc("Item", self.code)
		item.append(
			"reorder_levels",
			dict(
				warehouse=self.wh,
				warehouse_reorder_level=1,
				warehouse_reorder_qty=10,
				material_request_type="Purchase",
			),
		)
		item.save()
		rows = [frappe._dict(name=self.code)]
		local_inventory._reorder_levels(rows, [self.wh], 3)
		self.assertEqual(float(rows[0].reorder[self.wh]), 1)
