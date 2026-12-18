# License: GNU General Public License v3. See license.txt

from decimal import Decimal
from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.stock.doctype.item.test_item import create_item
from erpnext.stock.local_inventory import COUNT, ENTRY, record, snapshot
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalInventory(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Stock Entry")
		self.item = create_item(f"_Local Inventory {uuid4().hex}", stock_uom="Nos")
		self.base = {
			"task": "inventory",
			"company": "_Test Company with perpetual inventory",
			"currency": "INR",
			"item": self.item.name,
			"warehouse": "Stores - TCP1",
			"unit": "Nos",
			"factor": "1",
			"date": today(),
			"actor": frappe.session.user,
		}

	def _request(self, action, qty, before, **extra):
		return dict(self.base, operation=str(uuid4()), action=action, qty=qty, before=before, **extra)

	def _post(self, payload, changes):
		result = record(payload)
		self.assertEqual(result, record(payload))
		doctype = COUNT if payload["action"] == "count" else ENTRY
		doc = frappe.get_doc(doctype, result["name"])
		self.assertEqual(doc.docstatus, 1)
		voucher = {"voucher_type": doctype, "voucher_no": doc.name, "is_cancelled": 0}
		rows = frappe.get_all(
			"Stock Ledger Entry", filters=voucher, fields=["warehouse", "actual_qty", "qty_after_transaction"]
		)
		if doctype == COUNT:
			# A stock reconciliation records the absolute balance, not a movement.
			self.assertEqual(
				{r.warehouse: r.qty_after_transaction for r in rows},
				{payload["warehouse"]: float(payload["qty"])},
			)
		else:
			self.assertEqual({r.warehouse: r.actual_qty for r in rows}, changes)
		gl = frappe.get_all("GL Entry", filters=voucher, fields=["debit", "credit"])
		self.assertEqual(sum(r.debit - r.credit for r in gl), 0)
		if payload["action"] != "transfer":
			self.assertEqual(sum(r.debit for r in gl), abs(sum(changes.values())) * 25)
		return doc

	def test_receive_transfer_issue_count(self):
		source, dest = self.base["warehouse"], "Finished Goods - TCP1"
		yesterday = add_days(today(), -1)
		receipt = self._request("receipt", "10", "0", rate="25", date=yesterday)
		self._post(receipt, {source: 10})
		self.assertRaises(frappe.ValidationError, record, receipt | {"qty": "9"})
		transfer = self._request("transfer", "4", "10", target=dest, target_before="0", date=yesterday)
		self.assertRaises(frappe.ValidationError, record, transfer | {"target_before": "1"})
		self._post(transfer, {source: -4, dest: 4})
		issue = self._request("issue", "2", "6", reason="تالف", date=yesterday)
		self.assertRaises(frappe.ValidationError, record, issue | {"before": "10"})
		self.assertRaises(frappe.ValidationError, record, issue | {"qty": "7"})
		self.assertEqual(self._post(issue, {source: -2}).remarks, "تالف")
		self._post(self._request("count", "3", "4"), {source: -1})
		self._post(self._request("count", "0", "3"), {source: -3})

	def test_reject_backdated_entry_after_later_stock_activity(self):
		source = self.base["warehouse"]
		self._post(self._request("receipt", "10", "0", rate="25"), {source: 10})
		backdated = self._request("issue", "1", "10", reason="تالف", date=add_days(today(), -1))
		self.assertRaises(frappe.ValidationError, record, backdated)

	def test_units_barcode_and_stock_snapshot(self):
		barcode = uuid4().hex
		self.item.append("uoms", {"uom": "_Test UOM", "conversion_factor": 6})
		self.item.append("barcodes", {"uom": "_Test UOM", "barcode": barcode})
		self.item.save()
		receipt = self._request("receipt", "2", "0", rate="25", unit="_Test UOM", factor="6")
		self.assertRaises(frappe.ValidationError, record, receipt | {"factor": "5"})
		self._post(receipt, {self.base["warehouse"]: 12})
		state = snapshot(self.base["company"])
		self.assertTrue(state["can_count"] and state["can_move"])
		item = next(i for i in state["items"] if i.name == self.item.name)
		self.assertEqual(item.barcodes, [{"unit": "_Test UOM", "barcode": barcode}])
		self.assertEqual({r["unit"]: Decimal(r["factor"]) for r in item.units}, {"Nos": 1, "_Test UOM": 6})
		rows = [b for b in state["balances"] if b["item"] == item.name]
		self.assertEqual(len(rows), 1)
		self.assertEqual(Decimal(rows[0]["qty"]), 12)

	@ERPNextTestSuite.change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
	def test_validation(self):
		receipt = self._request("receipt", "1", "0", rate="25")
		self.assertRaises(frappe.PermissionError, record, receipt | {"actor": "Guest"})
		self.assertRaises(frappe.PermissionError, record, receipt | {"warehouse": "All Warehouses - _TC"})
		for change in (
			{"currency": "YRN"},
			{"unit": "invalid"},
			{"rate": "1e3"},
			{"qty": "-2"},
			{"date": add_days(today(), 1)},
			{"rate": ""},
			{"action": "other"},
			{"action": "count", "date": add_days(today(), -1)},
		):
			self.assertRaises(frappe.ValidationError, record, receipt | change)
		self.item.has_batch_no = 1
		self.item.save()
		self.assertRaises(frappe.ValidationError, record, receipt)
		self.assertNotIn(self.item.name, {i.name for i in snapshot(self.base["company"])["items"]})
