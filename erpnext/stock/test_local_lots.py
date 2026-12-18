# License: GNU General Public License v3. See license.txt

from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.stock.doctype.item.test_item import create_item
from erpnext.stock.local_inventory import COUNT, record, snapshot
from erpnext.stock.local_lots import create
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalLots(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Stock Entry")
		self.company = "_Test Company with perpetual inventory"
		self.source = "Stores - TCP1"

	def _item(self, *, serial=False, batch=True):
		item = create_item(
			"Lot-" + uuid4().hex, company=self.company, warehouse=self.source, is_purchase_item=1
		)
		item.has_serial_no = int(serial)
		item.has_batch_no = int(batch)
		item.save()
		self.code = item.name

	def _snapshot(self):
		return next(i for i in snapshot(self.company)["items"] if i.name == self.code)

	def _common(self):
		return {
			"operation": str(uuid4()),
			"actor": frappe.session.user,
			"company": self.company,
			"currency": "INR",
			"date": today(),
			"item": self.code,
		}

	def _batch(self):
		return dict(self._common(), task="batch", label=uuid4().hex, expiry=add_days(today(), 90))

	def _movement(self, action, before, qty, batch="", serials=None, **extra):
		return dict(
			self._common(),
			task="inventory",
			unit="Nos",
			factor="1",
			warehouse=self.source,
			action=action,
			qty=str(qty),
			before=str(before),
			tracking={"batch": batch, "serials": serials or []},
			**extra,
		)

	def _count(self, payload):
		result = record(payload)
		self.assertEqual(record(payload), result)
		doc = frappe.get_doc(COUNT, result["name"])
		self.assertEqual(doc.docstatus, 1)
		entries = frappe.get_all(
			"GL Entry", filters={"voucher_type": COUNT, "voucher_no": doc.name}, fields=["debit", "credit"]
		)
		self.assertEqual(sum(r.debit - r.credit for r in entries), 0)
		return doc.items[0]

	@ERPNextTestSuite.change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
	def test_first_batch_and_replay(self):
		self._item()
		self.assertEqual(self._snapshot().batches, [])
		payload = self._batch()
		for patch in ({"expiry": add_days(today(), -1)}, {"label": "<abc>"}, {"item": ""}):
			self.assertRaises(frappe.ValidationError, create, payload | patch)
		ack = create(payload)
		self.assertEqual(create(payload), ack)
		lot = self._snapshot().batches[0]
		self.assertEqual((lot["batch"], lot["label"]), (ack["name"], payload["label"]))
		self.assertRaises(frappe.ValidationError, create, payload | {"operation": str(uuid4())})
		self.assertRaises(frappe.ValidationError, create, payload | {"label": uuid4().hex})

	@ERPNextTestSuite.change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
	def test_count_only_selected_batch(self):
		self._item()
		one, two = (create(self._batch())["name"] for _ in range(2))
		record(self._movement("receipt", 0, 3, one, rate="25"))
		record(self._movement("receipt", 3, 5, two, rate="25"))
		payload = self._movement("count", 8, 6, one, count_before={"qty": "3", "serials": []})
		self.assertRaises(
			frappe.ValidationError, record, payload | {"count_before": {"qty": "4", "serials": []}}
		)
		self.assertEqual(self._count(payload).qty, 1)
		self.assertEqual({r["batch"]: float(r["qty"]) for r in self._snapshot().batches}, {one: 1, two: 5})
		self._count(self._movement("count", 6, 8, one, count_before={"qty": "1", "serials": []}))
		self.assertEqual({r["batch"]: float(r["qty"]) for r in self._snapshot().batches}, {one: 3, two: 5})

	@ERPNextTestSuite.change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
	def test_serial_replacement_and_count_zero(self):
		self._item(serial=True, batch=False)
		a, b, c = (uuid4().hex for _ in range(3))
		record(self._movement("receipt", 0, 2, serials=[a, b], rate="25"))
		payload = self._movement("count", 2, 2, serials=[b, c], count_before={"qty": "2", "serials": [a, b]})
		self.assertRaises(
			frappe.ValidationError, record, payload | {"count_before": {"qty": "2", "serials": [a, c]}}
		)
		self.assertRaises(
			frappe.ValidationError, record, payload | {"tracking": {"batch": "", "serials": [b, b]}}
		)
		self._count(payload)
		self.assertCountEqual([s["serial"] for s in self._snapshot().serials], [b, c])
		self._count(self._movement("count", 2, 0, count_before={"qty": "2", "serials": [b, c]}))
		self.assertEqual(self._snapshot().serials, [])

	@ERPNextTestSuite.change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
	def test_serial_batch_count_zero_preserves_other_batch(self):
		self._item(serial=True)
		one, two = (create(self._batch())["name"] for _ in range(2))
		a, b = (uuid4().hex for _ in range(2))
		record(self._movement("receipt", 0, 1, one, [a], rate="25"))
		record(self._movement("receipt", 1, 1, two, [b], rate="25"))
		self._count(self._movement("count", 2, 1, one, count_before={"qty": "1", "serials": [a]}))
		self.assertEqual(self._snapshot().serials, [{"serial": b, "warehouse": self.source, "batch": two}])

	def test_standard_cost_movements_never_set_or_change_the_standard(self):
		from erpnext.stock.doctype.item_standard_cost.test_item_standard_cost import (
			create_item_standard_cost,
			create_standard_cost_item,
			ensure_ppv_account,
		)

		ensure_ppv_account(self.company)
		self.code = create_standard_cost_item().name
		self.assertFalse(any(i.name == self.code for i in snapshot(self.company)["items"]))
		cost = create_item_standard_cost(self.code, 25, self.company)
		item = self._snapshot()
		self.assertEqual(float(item.standard_rate), 25)

		def payload(action, before, qty, **extra):
			body = self._movement(action, before, qty, standard_rate=item.standard_rate, **extra)
			del body["tracking"]
			return body

		receipt = payload("receipt", 0, 4, rate="25")
		self.assertRaises(frappe.ValidationError, record, receipt | {"rate": "30"})
		self.assertRaises(frappe.ValidationError, record, receipt | {"standard_rate": "35"})
		record(receipt)
		record(payload("transfer", 4, 1, target="Finished Goods - TCP1", target_before="0"))
		record(payload("issue", 3, 1, reason="تالف"))
		count = payload("count", 2, 3)
		self.assertRaises(frappe.ValidationError, record, count | {"rate": "55"})
		self.assertEqual(self._count(count).valuation_rate, 25)
		self.assertEqual(
			frappe.get_all(
				"Item Standard Cost", filters={"company": self.company, "item_code": self.code}, pluck="name"
			),
			[cost.name],
		)

	@ERPNextTestSuite.change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
	def test_first_count_in_new_batch_does_not_overwrite_another(self):
		self._item(serial=True)
		one, two = (create(self._batch())["name"] for _ in range(2))
		a, b = (uuid4().hex for _ in range(2))
		record(self._movement("receipt", 0, 1, one, [a], rate="25"))
		body = self._movement("count", 1, 2, two, [b], count_before={"qty": "0", "serials": []}, rate="25")
		self.assertRaises(frappe.ValidationError, record, body | {"tracking": {"batch": two, "serials": [a]}})
		self.assertEqual(self._count(body).qty, 1)
		self.assertCountEqual([r["serial"] for r in self._snapshot().serials], [a, b])
