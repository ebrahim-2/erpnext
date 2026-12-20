# License: GNU General Public License v3. See license.txt
from uuid import uuid4

import frappe
from frappe.utils import today

from erpnext.accounts import local_returns, local_trade
from erpnext.accounts.party import get_party_account
from erpnext.selling import local_sales
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalPOS(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.args = dict(
			actor=frappe.session.user,
			operation=str(uuid4()),
			company="_Test Company",
			kind="sale",
			date=today(),
			currency="INR",
			party="_Test Customer",
			control=get_party_account("Customer", "_Test Customer", "_Test Company"),
			lines=[
				dict(
					code="_Test Item",
					unit=frappe.db.get_value("Item", "_Test Item", "stock_uom"),
					qty="2",
					rate="100",
					account="Sales - _TC",
				)
			],
			total="200",
			cash=dict(account="_Test Cash - _TC", shift="وردية الصباح", payment=str(uuid4()), tendered="250"),
		)

	def test_checkout_partial_refund_and_replay(self):
		result = local_trade.post(**self.args)
		self.assertEqual(result, local_trade.post(**self.args))
		self.assertEqual(frappe.db.get_value("Sales Invoice", result["name"], "outstanding_amount"), 0)
		self.assertEqual(
			frappe.db.get_value("Payment Entry", result["payment"], ["payment_type", "paid_amount"]),
			("Receive", 200),
		)
		self.assertRaises(
			frappe.ValidationError,
			local_trade.post,
			**(self.args | {"cash": self.args["cash"] | {"tendered": "300"}}),
		)
		args = dict(self.args)
		args.pop("kind")
		args.update(source=self.args["operation"], task="return", trade="sale", quantities=["1"])
		for _n in range(2):
			args["operation"] = str(uuid4())
			args["cash"] = {"account": "_Test Cash - _TC", "shift": "وردية الصباح", "payment": str(uuid4())}
			note = local_returns.record(args)
			self.assertEqual(note, local_returns.record(args))
			self.assertEqual(frappe.db.get_value("Sales Invoice", note["name"], "outstanding_amount"), 0)
			self.assertEqual(
				frappe.db.get_value("Payment Entry", note["payment"], ["payment_type", "paid_amount"]),
				("Pay", 100),
			)
		args["operation"] = str(uuid4())
		args["cash"]["payment"] = str(uuid4())
		self.assertRaises(frappe.ValidationError, local_returns.record, args)

	def test_pack_conversion_checked_only_before_new_posting(self):
		from erpnext.stock.doctype.item.test_item import create_item

		self.load_test_records("Stock Entry")
		item = create_item(f"Local pack {uuid4().hex}", stock_uom="Nos")
		item.append("uoms", {"uom": "_Test UOM", "conversion_factor": 12})
		item.save()
		line = self.args["lines"][0]
		line.update(code=item.name, unit="Nos", qty="12", rate="18", pack_unit="_Test UOM", pack_factor="12")
		self.args.update(total="216")
		for change in ({"pack_factor": "6"}, {"pack_unit": "Nos"}, {"pack_factor": "0"}):
			self.assertRaises(
				frappe.ValidationError,
				local_trade.post,
				**(self.args | {"lines": [line | change]}),
			)
		result = local_trade.post(**self.args)
		doc = frappe.get_doc("Sales Invoice", result["name"])
		row = doc.items[0]
		self.assertEqual((row.uom, row.qty, row.rate, doc.grand_total), ("Nos", 12, 18, 216))
		item.reload()
		next(u for u in item.uoms if u.uom == "_Test UOM").conversion_factor = 6
		item.save()
		self.assertEqual(local_trade.post(**self.args), result)
		fresh = self.args | {"operation": str(uuid4()), "cash": self.args["cash"] | {"payment": str(uuid4())}}
		self.assertRaises(frappe.ValidationError, local_trade.post, **fresh)
		self.assertFalse(
			frappe.db.exists(
				local_sales.RECEIPT, local_sales._operation_key(fresh["actor"], fresh["operation"])
			)
		)

	def test_invalid_tender_or_cashbox(self):
		for changed in [{"tendered": "150"}, {"account": "_Test Bank - _TC"}, {"shift": ""}]:
			self.assertRaises(
				frappe.ValidationError,
				local_trade.post,
				**(self.args | {"cash": self.args["cash"] | changed}),
			)

	def test_refund_separate_receipt(self):
		args = self.args.copy()
		cash = args.pop("cash")
		cash.pop("tendered")
		invoice = local_trade.post(**args)
		args.pop("kind")
		args.update(
			operation=str(uuid4()), task="return", trade="sale", source=self.args["operation"], cash=cash
		)
		self.assertRaises(frappe.ValidationError, local_returns.record, args)
		local_sales.post_collection(
			actor=args["actor"],
			operation=str(uuid4()),
			company=args["company"],
			customer=args["party"],
			currency=args["currency"],
			date=args["date"],
			against=invoice["name"],
			amount="200",
			account=cash["account"],
			outstanding="200",
			control=args["control"],
		)
		note = local_returns.record(args)
		self.assertEqual(frappe.db.get_value("Payment Entry", note["payment"], "paid_amount"), 200)
