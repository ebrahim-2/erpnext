# License: GNU General Public License v3. See license.txt

from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts import local_returns
from erpnext.accounts.local_trade import post
from erpnext.accounts.party import get_party_account
from erpnext.stock.doctype.item.test_item import create_item
from erpnext.stock.local_inventory import record, snapshot
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalTracking(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Stock Entry")
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")
		self.company = "_Test Company with perpetual inventory"
		self.source = "Stores - TCP1"
		self.target = "Finished Goods - TCP1"

	def _create(self, *, serial=False, batch=False):
		item = create_item(
			"Track-" + uuid4().hex, company=self.company, warehouse=self.source, is_purchase_item=1
		)
		item.has_serial_no = int(serial)
		item.has_batch_no = int(batch)
		item.save()
		self.code = item.name
		self.batch = ""
		if batch:
			self.batch = (
				frappe.get_doc(
					{
						"doctype": "Batch",
						"batch_id": uuid4().hex,
						"item": self.code,
						"expiry_date": add_days(today(), 90),
					}
				)
				.insert()
				.name
			)

	def _row(self, serials):
		return {"batch": self.batch, "serials": serials}

	def _common(self):
		return {
			"operation": str(uuid4()),
			"actor": frappe.session.user,
			"company": self.company,
			"currency": "INR",
			"date": today(),
		}

	def _request(self, action, qty, before, serials, **extra):
		return dict(
			self._common(),
			task="inventory",
			item=self.code,
			unit="Nos",
			factor="1",
			warehouse=self.source,
			action=action,
			qty=qty,
			before=before,
			tracking=self._row(serials),
			**extra,
		)

	def _item(self):
		return next(i for i in snapshot(self.company)["items"] if i.name == self.code)

	@ERPNextTestSuite.change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
	def test_serial_transfer_issue_and_conflicts(self):
		self._create(serial=True)
		serials = [uuid4().hex, uuid4().hex]
		receive = self._request("receipt", "2", "0", serials, rate="25")
		self.assertRaises(frappe.ValidationError, record, receive | {"tracking": self._row([serials[0]] * 2)})
		self.assertRaises(frappe.ValidationError, record, receive | {"tracking": self._row(serials[:1])})
		self.assertEqual(record(receive), record(receive))
		self.assertCountEqual([r["serial"] for r in self._item().serials], serials)
		self.assertRaises(
			frappe.ValidationError, record, self._request("receipt", "2", "2", serials, rate="25")
		)
		transfer = self._request("transfer", "1", "2", serials[:1], target=self.target, target_before="0")
		self.assertEqual(record(transfer), record(transfer))
		self.assertRaises(
			frappe.ValidationError, record, self._request("issue", "1", "1", serials[:1], reason="تالف")
		)
		record(self._request("issue", "1", "1", serials[1:], reason="تالف"))
		self.assertEqual(
			self._item().serials, [{"serial": serials[0], "warehouse": self.target, "batch": ""}]
		)
		self.assertRaises(
			frappe.ValidationError, record, self._request("count", "1", "0", serials[1:], rate="25")
		)

	@ERPNextTestSuite.change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
	def test_batch_expiry_and_picks(self):
		self._create(batch=True)
		record(self._request("receipt", "4", "0", [], rate="25"))
		lot = self._item().batches[0]
		self.assertEqual((lot["batch"], lot["warehouse"], float(lot["qty"])), (self.batch, self.source, 4))
		record(self._request("transfer", "1", "4", [], target=self.target, target_before="0"))
		self.assertEqual(len(self._item().batches), 2)
		frappe.db.set_value("Batch", self.batch, "expiry_date", add_days(today(), -1))
		self.assertRaises(frappe.ValidationError, record, self._request("receipt", "1", "3", [], rate="25"))
		self.assertRaises(
			frappe.ValidationError,
			record,
			self._request("transfer", "1", "3", [], target=self.target, target_before="1"),
		)
		record(self._request("issue", "3", "3", [], reason="منتهي الصلاحية"))
		self.assertEqual(self._item().batches[0]["warehouse"], self.target)

	def _invoice(self, sale, serials):
		party = "_Test Customer" if sale else "_Test Supplier"
		stock = {
			"warehouse": self.source,
			"before": {self.code: "2" if sale else "0"},
			"tracking": {self.code: self._row(serials)},
		}
		if not sale:
			stock["account"] = "Stock In Hand - TCP1"
		return dict(
			self._common(),
			kind="sale" if sale else "purchase",
			party=party,
			stock=stock,
			control=get_party_account("Customer" if sale else "Supplier", party, self.company),
			total="125" if sale else "200",
			lines=[
				{
					"code": self.code,
					"qty": "1" if sale else "2",
					"unit": "Nos",
					"rate": "125" if sale else "100",
					"account": "Sales - TCP1" if sale else "Cost of Goods Sold - TCP1",
				}
			],
		)

	@ERPNextTestSuite.change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
	def test_invoice_with_serials_and_batch(self):
		self._create(serial=True, batch=True)
		serials = [uuid4().hex, uuid4().hex]
		buy = self._invoice(False, serials)
		self.assertEqual(post(**buy), post(**buy))
		self.assertRaises(frappe.ValidationError, post, **self._invoice(True, [uuid4().hex]))
		sale = self._invoice(True, serials[:1])
		self.assertEqual(post(**sale), post(**sale))
		self.assertEqual(
			self._item().serials, [{"serial": serials[1], "warehouse": self.source, "batch": self.batch}]
		)

	def _partial(self, invoice, serial, before):
		note = dict(
			invoice, task="return", operation=str(uuid4()), source=invoice["operation"], quantities=["1"]
		)
		note["trade"] = note.pop("kind")
		note["stock"] = {
			**invoice["stock"],
			"before": {self.code: before},
			"tracking": {self.code: self._row([serial])},
		}
		return note

	@ERPNextTestSuite.change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
	def test_return_rejects_unrelated_serial_in_same_batch(self):
		self._create(serial=True, batch=True)
		serials = [uuid4().hex for _ in range(3)]
		buy = self._invoice(False, serials[:2])
		post(**buy)
		# This third unit has the same warehouse, item and batch as the invoice's units.
		record(self._request("receipt", "1", "2", serials[2:], rate="100"))
		with self.assertRaisesRegex(frappe.ValidationError, "الفاتورة الأصلية"):
			local_returns.record(self._partial(buy, serials[2], "3"))
		self.assertCountEqual([r["serial"] for r in self._item().serials], serials)

	@ERPNextTestSuite.change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
	def test_resold_serial_cannot_be_credited_twice_to_the_same_sale(self):
		self._create(serial=True, batch=True)
		serials = [uuid4().hex, uuid4().hex]
		post(**self._invoice(False, serials))
		sale = self._invoice(True, serials)
		sale["lines"][0]["qty"] = "2"
		sale["total"] = "250"
		post(**sale)
		local_returns.record(self._partial(sale, serials[0], "0"))
		resale = self._invoice(True, serials[:1])
		resale["stock"]["before"][self.code] = "1"
		post(**resale)
		with self.assertRaisesRegex(frappe.ValidationError, "سبق إرجاع"):
			local_returns.record(self._partial(sale, serials[0], "0"))
		local_returns.record(self._partial(sale, serials[1], "0"))
		self.assertEqual([r["serial"] for r in self._item().serials], serials[1:])
