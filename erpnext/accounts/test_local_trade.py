# License: GNU General Public License v3. See license.txt

from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts.local_trade import INVOICES, _verify_ledger, post, reverse
from erpnext.accounts.party import get_party_account
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalTrade(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")

	def _args(self, kind):
		sale = kind == "sale"
		party = "_Test Customer" if sale else "_Test Supplier"
		company = "_Test Company"
		return {
			"actor": frappe.session.user,
			"operation": str(uuid4()),
			"company": company,
			"date": today(),
			"currency": "INR",
			"kind": kind,
			"party": party,
			"lines": [
				{
					"code": "_Test Item",
					"unit": frappe.db.get_value("Item", "_Test Item", "stock_uom"),
					"qty": "2",
					"rate": "100",
					"account": "Sales - _TC" if sale else "Cost of Goods Sold - _TC",
				},
			],
			"control": get_party_account("Customer" if sale else "Supplier", party, company),
			"total": "200",
		}

	def _round_trip(self, kind):
		args = self._args(kind)
		result = post(**args)
		self.assertEqual(result, post(**args))
		self.assertRaises(frappe.ValidationError, post, **(args | {"total": "99"}))
		doc = frappe.get_doc(INVOICES[kind], result["name"])
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual(doc.outstanding_amount, 200)
		voucher = {"voucher_type": doc.doctype, "voucher_no": doc.name}
		rows = frappe.get_all("GL Entry", filters=voucher, fields=["account", "debit", "credit"])
		sign = 1 if kind == "sale" else -1
		self.assertEqual(
			{row.account: row.debit - row.credit for row in rows},
			{args["control"]: sign * 200, args["lines"][0]["account"]: -sign * 200},
		)
		self.assertFalse(frappe.db.exists("Stock Ledger Entry", voucher))
		self.assertTrue(frappe.db.exists("Payment Ledger Entry", voucher))
		undo = {key: args[key] for key in ("company", "date", "actor", "kind")}
		undo.update(operation=str(uuid4()), original=args["operation"])
		self.assertRaises(frappe.ValidationError, reverse, **(undo | {"original": str(uuid4())}))
		self.assertRaises(frappe.PermissionError, reverse, **(undo | {"actor": "Guest"}))
		other_kind = "sale" if kind == "purchase" else "purchase"
		self.assertRaises(frappe.ValidationError, reverse, **(undo | {"kind": other_kind}))
		cancelled = reverse(**undo)
		self.assertEqual(cancelled, reverse(**undo))
		self.assertEqual(cancelled["name"], doc.name)
		doc.reload()
		self.assertEqual(doc.docstatus, 2)
		self.assertRaises(frappe.ValidationError, reverse, **(undo | {"operation": str(uuid4())}))
		rows = frappe.get_all("GL Entry", filters=voucher, fields=["account", "debit", "credit"])
		for account in (args["control"], args["lines"][0]["account"]):
			self.assertEqual(sum(row.debit - row.credit for row in rows if row.account == account), 0)

	def test_sale(self):
		self._round_trip("sale")

	def test_purchase(self):
		self._round_trip("purchase")

	def test_reject_changed_invoice(self):
		args = self._args("sale")
		self.assertRaises(frappe.PermissionError, post, **(args | {"actor": "Guest"}))
		for change in (
			{"currency": "YRN"},
			{"date": add_days(today(), 1)},
			{"total": "110"},
			{"control": "Cash - _TC"},
		):
			self.assertRaises(frappe.ValidationError, post, **(args | change))
		for change in ({"unit": "invalid"}, {"rate": "1e3"}, {"qty": "-2"}, {"account": "Cash - _TC"}):
			self.assertRaises(frappe.ValidationError, post, **(args | {"lines": [args["lines"][0] | change]}))

	def test_detect_changed_ledger_account(self):
		args = self._args("sale")
		doc = frappe.get_doc("Sales Invoice", post(**args)["name"])
		wrong = [args["lines"][0] | {"account": "Cash - _TC"}]
		self.assertRaises(
			frappe.ValidationError, _verify_ledger, doc, True, args["control"], args["party"], wrong, 200
		)

	def _stock_round_trip(self, perpetual):
		from erpnext.accounts.default_accounts import COST_OF_GOODS_SOLD, get_default_account
		from erpnext.stock.doctype.item.test_item import create_item

		company = "_Test Company with perpetual inventory" if perpetual else "_Test Company"
		warehouse = "Stores - TCP1" if perpetual else "_Test Warehouse - _TC"
		asset = "Stock In Hand - TCP1"
		cost = get_default_account(company, COST_OF_GOODS_SOLD, required=True)
		income = "Sales - TCP1" if perpetual else "Sales - _TC"
		code = create_item(
			f"Invoice stock {uuid4().hex}", is_purchase_item=1, warehouse=warehouse, company=company
		).name
		for kind in ("purchase", "sale"):
			sale = kind == "sale"
			args = self._args(kind)
			args["company"] = company
			args["control"] = get_party_account("Customer" if sale else "Supplier", args["party"], company)
			line = args["lines"][0]
			line.update(
				code=code,
				unit="Nos",
				rate="125" if sale else "100",
				qty="1" if sale else "2",
				account=income if sale else cost,
			)
			args["total"] = "125" if sale else "200"
			stock = {"warehouse": warehouse, "before": {code: "2" if sale else "0"}}
			if perpetual and not sale:
				stock["account"] = asset
				self.assertRaises(frappe.ValidationError, post, **args, stock=stock | {"account": cost})
			self.assertRaises(frappe.ValidationError, post, **args, stock=stock | {"before": {code: "5"}})
			if sale:
				self.assertRaises(
					frappe.ValidationError, post, **(args | {"date": add_days(today(), -1)}), stock=stock
				)
			result = post(**args, stock=stock)
			self.assertEqual(result, post(**args, stock=stock))
			self.assertRaises(frappe.ValidationError, post, **args)
			doc = frappe.get_doc(INVOICES[kind], result["name"])
			self.assertTrue(doc.update_stock)
			self.assertEqual(doc.docstatus, 1)
			self.assertEqual(doc.outstanding_amount, int(args["total"]))
			voucher = {"voucher_type": doc.doctype, "voucher_no": doc.name, "is_cancelled": 0}
			rows = frappe.get_all(
				"Stock Ledger Entry",
				filters=voucher,
				fields=["warehouse", "actual_qty", "stock_value_difference"],
			)
			self.assertEqual(len(rows), 1)
			self.assertEqual(rows[0].warehouse, warehouse)
			self.assertEqual(rows[0].actual_qty, -1 if sale else 2)
			self.assertEqual(rows[0].stock_value_difference, -100 if sale else 200)
			rows = frappe.get_all("GL Entry", filters=voucher, fields=["account", "debit", "credit"])
			if sale:
				expected = {args["control"]: 125, income: -125}
				if perpetual:
					expected.update({cost: 100, asset: -100})
			else:
				expected = {args["control"]: -200, asset if perpetual else cost: 200}
			self.assertEqual({row.account: row.debit - row.credit for row in rows}, expected)
			undo = {key: args[key] for key in ("company", "date", "actor", "kind")}
			self.assertRaises(
				frappe.ValidationError, reverse, **undo, operation=str(uuid4()), original=args["operation"]
			)

	def test_periodic_stock_invoices(self):
		self._stock_round_trip(False)

	def test_perpetual_stock_invoices(self):
		self._stock_round_trip(True)

	@ERPNextTestSuite.change_settings(
		"Stock Settings", {"allow_negative_stock": 1, "enable_serial_and_batch_no_for_item": 1}
	)
	def test_reject_invalid_stock_invoices(self):
		from erpnext.stock.doctype.item.test_item import create_item

		item = create_item(f"Unavailable item {uuid4().hex}", is_purchase_item=1)
		args = self._args("sale")
		line = args["lines"][0]
		line.update(code=item.name, unit=item.stock_uom)
		stock = {"warehouse": "_Test Warehouse - _TC", "before": {item.name: "0"}}
		# Never overdraw the reviewed balance even if the site allows negative stock.
		self.assertRaises(frappe.ValidationError, post, **args, stock=stock)
		args = self._args("purchase")
		args["lines"][0].update(code=item.name, unit=item.stock_uom)
		duplicate = args | {"total": "400", "lines": args["lines"] * 2}
		self.assertRaises(frappe.ValidationError, post, **duplicate, stock=stock)
		for change in ({"before": {}}, {"warehouse": "Stores - TCP1"}, {"account": "Cash - _TC"}):
			self.assertRaises(frappe.ValidationError, post, **args, stock=stock | change)
		item.has_batch_no = 1
		item.save()
		self.assertRaises(frappe.ValidationError, post, **args, stock=stock)
