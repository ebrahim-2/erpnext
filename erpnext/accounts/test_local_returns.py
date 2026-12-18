# License: GNU General Public License v3. See license.txt

from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts import local_payment, local_trade
from erpnext.accounts.local_returns import record
from erpnext.accounts.party import get_party_account
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalReturns(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")

	def _invoice(self, kind, *, foreign=False, second=False, base_control=False):
		sale = kind == "sale"
		party = "_Test Customer" if sale else "_Test Supplier"
		if foreign and not base_control:
			party += " USD"
		args = {
			"actor": frappe.session.user,
			"company": "_Test Company",
			"currency": "INR",
			"date": today(),
			"party": party,
			"control": get_party_account("Customer" if sale else "Supplier", party, "_Test Company"),
			"total": "200",
			"lines": [
				{
					"code": "_Test Item",
					"qty": "2",
					"rate": "100",
					"unit": frappe.db.get_value("Item", "_Test Item", "stock_uom"),
					"account": "Sales - _TC" if sale else "Cost of Goods Sold - _TC",
				}
			],
		}
		if foreign:
			args["currency"] = "USD"
			args["fx"] = {
				"base_currency": "INR",
				"account_currency": "INR" if base_control else "USD",
				"rate": "0.5" if base_control else "65.25",
				"base_total": "100" if base_control else "13050",
			}
		if second:
			from erpnext.stock.doctype.item.test_item import create_item

			item = create_item("Return line " + uuid4().hex, is_purchase_item=1)
			args["lines"].append(
				args["lines"][0] | {"code": item.name, "qty": "1", "rate": "80", "unit": item.stock_uom}
			)
			args["total"] = "280"
		source = str(uuid4())
		name = local_trade.post(**args, operation=source, kind=kind)["name"]
		return name, dict(args, task="return", trade=kind, operation=str(uuid4()), source=source)

	def _check_return(self, kind):
		name, args = self._invoice(kind)
		result = record(args)
		self.assertEqual(result, record(args))
		self.assertRaises(frappe.ValidationError, record, args | {"operation": str(uuid4())})
		self.assertRaises(frappe.ValidationError, record, args | {"total": "1"})
		doctype = local_trade.INVOICES[kind]
		doc = frappe.get_doc(doctype, name)
		note = frappe.get_doc(doctype, result["name"])
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual(note.docstatus, 1)
		self.assertTrue(note.is_return)
		self.assertEqual(note.return_against, name)
		self.assertEqual(note.items[0].qty, -2)
		self.assertEqual(note.grand_total, -200)
		self.assertEqual(doc.outstanding_amount, 0)
		self.assertEqual(note.outstanding_amount, 0)
		voucher = {"voucher_type": doctype, "voucher_no": note.name}
		self.assertFalse(frappe.db.exists("Stock Ledger Entry", voucher))
		rows = frappe.get_all("GL Entry", filters=voucher, fields=["account", "debit", "credit"])
		sign = -1 if kind == "sale" else 1
		self.assertEqual(
			{r.account: r.debit - r.credit for r in rows},
			{
				args["control"]: sign * 200,
				args["lines"][0]["account"]: -sign * 200,
			},
		)

	def test_sales_credit_note(self):
		self._check_return("sale")

	def test_purchase_debit_note(self):
		self._check_return("purchase")

	def test_reject_wrong_or_cancelled_source(self):
		name, args = self._invoice("sale")
		self.assertRaises(frappe.PermissionError, record, args | {"actor": "Guest"})
		for change in (
			{"date": add_days(today(), -1)},
			{"date": add_days(today(), 1)},
			{"trade": "purchase"},
			{"currency": "YRN"},
			{"company": "_Test Company with perpetual inventory"},
			{"total": "100"},
			{"control": "Cash - _TC"},
			{"source": str(uuid4())},
			{"lines": [args["lines"][0] | {"qty": "1", "rate": "200"}]},
		):
			self.assertRaises(frappe.ValidationError, record, args | change)
		frappe.get_doc("Sales Invoice", name).cancel()
		self.assertRaises(frappe.ValidationError, record, args)

	def test_partial_payment_limits_credits(self):
		name, args = self._invoice("purchase")
		local_payment.post(
			actor=args["actor"],
			company=args["company"],
			date=args["date"],
			currency=args["currency"],
			operation=str(uuid4()),
			supplier=args["party"],
			against=name,
			source="",
			account="Cash - _TC",
			control=args["control"],
			amount="25",
			outstanding="200",
		)
		self.assertRaises(frappe.ValidationError, record, args)
		self.assertEqual(frappe.db.get_value("Purchase Invoice", name, "outstanding_amount"), 175)

		record(args | {"quantities": ["1"]})
		self.assertEqual(frappe.db.get_value("Purchase Invoice", name, "outstanding_amount"), 75)
		self.assertRaises(
			frappe.ValidationError, record, args | {"operation": str(uuid4()), "quantities": ["1"]}
		)

	def test_foreign_partial_returns(self):
		for kind, doctype in local_trade.INVOICES.items():
			name, args = self._invoice(kind, foreign=True)
			changed = args["fx"] | {"rate": "65", "base_total": "13000"}
			self.assertRaises(frappe.ValidationError, record, args | {"fx": changed})
			result = record(args | {"quantities": ["1"]})
			note = frappe.get_doc(doctype, result["name"])
			self.assertEqual(note.base_grand_total, -6525)
			self.assertEqual(note.grand_total, -100)
			self.assertEqual(frappe.db.get_value(doctype, name, "outstanding_amount"), 100)

	@ERPNextTestSuite.change_settings(
		"Accounts Settings", {"allow_multi_currency_invoices_against_single_party_account": 1}
	)
	def test_foreign_returns_against_company_currency_account(self):
		# A USD 200 invoice at 0.5 has an INR 100 outstanding balance. Both
		# a single full note and two consecutive half notes must clear it.
		for kind, doctype in local_trade.INVOICES.items():
			for partial in (False, True):
				name, args = self._invoice(kind, foreign=True, base_control=True)
				self.assertEqual(frappe.db.get_value(doctype, name, "outstanding_amount"), 100)
				for remaining in [50, 0] if partial else [0]:
					if partial:
						args.update(operation=str(uuid4()), quantities=["1"])
					result = record(args)
					note = frappe.get_doc(doctype, result["name"])
					self.assertFalse(note.update_outstanding_for_self)
					self.assertEqual(note.grand_total, -100 if partial else -200)
					self.assertEqual(note.base_grand_total, -50 if partial else -100)
					self.assertEqual(note.outstanding_amount, 0)
					self.assertEqual(frappe.db.get_value(doctype, name, "outstanding_amount"), remaining)

	def test_skip_unselected_lines(self):
		name, args = self._invoice("sale", second=True)
		result = record(args | {"quantities": ["0", "1"]})
		note = frappe.get_doc("Sales Invoice", result["name"])
		self.assertEqual([r.item_code for r in note.items], [args["lines"][1]["code"]])
		self.assertEqual(note.grand_total, -80)
		self.assertRaises(
			frappe.ValidationError, record, args | {"operation": str(uuid4()), "quantities": ["0", "1"]}
		)
		record(args | {"operation": str(uuid4()), "quantities": ["2", "0"]})
		self.assertEqual(frappe.db.get_value("Sales Invoice", name, "outstanding_amount"), 0)

	def test_reject_partial_return(self):
		name, args = self._invoice("sale")
		note = make_return_doc("Sales Invoice", name)
		note.items[0].qty = -1
		note.update_outstanding_for_self = 1
		note.insert()
		note.submit()
		self.assertRaises(frappe.ValidationError, record, args)

	def test_repeated_partial_returns(self):
		for kind, doctype in local_trade.INVOICES.items():
			name, args = self._invoice(kind)
			for invalid in ([], ["0"], ["1", "1"], ["-1"], ["1e0"], ["3"]):
				self.assertRaises(frappe.ValidationError, record, args | {"quantities": invalid})
			payload = args | {"quantities": ["1"]}
			result = record(payload)
			self.assertEqual(result, record(payload))
			note = frappe.get_doc(doctype, result["name"])
			self.assertEqual(note.grand_total, -100)
			self.assertEqual(frappe.db.get_value(doctype, name, "outstanding_amount"), 100)
			self.assertRaises(frappe.ValidationError, record, args | {"operation": str(uuid4())})
			record(payload | {"operation": str(uuid4())})
			self.assertEqual(frappe.db.get_value(doctype, name, "outstanding_amount"), 0)
			self.assertRaises(frappe.ValidationError, record, payload | {"operation": str(uuid4())})

	def _stock_returns(self, tracked=False):
		from erpnext.stock.doctype.item.test_item import create_item

		company, warehouse = "_Test Company with perpetual inventory", "Stores - TCP1"
		item = create_item(
			"Local returns " + uuid4().hex, company=company, warehouse=warehouse, is_purchase_item=1
		)
		serials = [uuid4().hex, uuid4().hex]
		if tracked:
			item.has_serial_no = item.has_batch_no = 1
			item.save()
			batch = (
				frappe.get_doc(
					{
						"doctype": "Batch",
						"batch_id": uuid4().hex,
						"item": item.name,
						"expiry_date": add_days(today(), 90),
					}
				)
				.insert()
				.name
			)

		def stock(before, picks):
			result = {"warehouse": warehouse, "before": {item.name: str(before)}}
			if tracked:
				result["tracking"] = {item.name: {"batch": batch, "serials": picks}}
			return result

		payloads = {}
		for kind in ("purchase", "sale"):
			sale = kind == "sale"
			party = "_Test Customer" if sale else "_Test Supplier"
			args = {
				"actor": frappe.session.user,
				"company": company,
				"currency": "INR",
				"date": today(),
				"party": party,
				"control": get_party_account("Customer" if sale else "Supplier", party, company),
				"total": "250" if sale else "200",
				"lines": [
					{
						"code": item.name,
						"qty": "2",
						"rate": "125" if sale else "100",
						"unit": "Nos",
						"account": "Sales - TCP1" if sale else "Cost of Goods Sold - TCP1",
					}
				],
			}
			source = str(uuid4())
			movement = stock(2 if sale else 0, serials)
			if not sale:
				movement["account"] = "Stock In Hand - TCP1"
			local_trade.post(**args, operation=source, kind=kind, stock=movement)
			payloads[kind] = dict(
				args, task="return", trade=kind, operation=str(uuid4()), source=source, quantities=["1"]
			)
		for kind in ("sale", "purchase"):
			sale = kind == "sale"
			args = payloads[kind]
			self.assertRaises(frappe.ValidationError, record, args)
			self.assertRaises(frappe.ValidationError, record, args | {"stock": stock(6, serials[:1])})
			args["stock"] = stock(0 if sale else 1, serials[:1])
			result = record(args)
			self.assertEqual(result, record(args))
			voucher = {
				"voucher_type": local_trade.INVOICES[kind],
				"voucher_no": result["name"],
				"is_cancelled": 0,
			}
			sle = frappe.db.get_value("Stock Ledger Entry", voucher, ["actual_qty", "stock_value_difference"])
			self.assertEqual(tuple(sle), (1, 100) if sale else (-1, -100))
			entries = frappe.get_all("GL Entry", filters=voucher, fields=["account", "debit", "credit"])
			net = {row.account: row.debit - row.credit for row in entries}
			self.assertEqual(net["Stock In Hand - TCP1"], 100 if sale else -100)
			self.assertEqual(net[args["control"]], -125 if sale else 100)
			if sale:
				self.assertEqual(net["Cost of Goods Sold - TCP1"], -100)
				self.assertEqual(net["Sales - TCP1"], 125)

	def test_partial_stock_returns(self):
		self._stock_returns()

	@ERPNextTestSuite.change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
	def test_partial_serial_and_batch_returns(self):
		self._stock_returns(tracked=True)
