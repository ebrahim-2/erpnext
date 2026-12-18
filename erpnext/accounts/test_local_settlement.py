# License: GNU General Public License v3. See license.txt

from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts import local_fx, local_settlement
from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.utils import get_currency_precision
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalSettlement(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")
		self.company = "_Test Company 1"
		frappe.db.set_value("Currency", "YER", "enabled", 1)
		self.center = (
			frappe.get_doc(
				dict(
					doctype="Cost Center",
					company=self.company,
					parent_cost_center="_Test Company 1 - _TC1",
					cost_center_name="Offline Settlement Branch",
				)
			)
			.insert()
			.name
		)
		self.quote = (
			frappe.get_doc(
				dict(
					doctype="Branch Exchange Rate",
					company=self.company,
					cost_center=self.center,
					date=today(),
					from_currency="YER",
					to_currency="USD",
					buying_rate=0.002,
					selling_rate=0.0025,
				)
			)
			.insert()
			.submit()
		)
		self.cash = (
			frappe.get_doc(
				dict(
					doctype="Account",
					company=self.company,
					account_name="Offline Settlement Cash",
					parent_account="Cash In Hand - _TC1",
					account_currency="YER",
					account_type="Cash",
				)
			)
			.insert()
			.name
		)

	def payment(self, sale=True, day=None):
		args = dict(
			company=self.company,
			cost_center=self.center,
			posting_date=day or today(),
			warehouse="Stores - _TC1",
			expense_account="Cost of Goods Sold - _TC1",
			qty=1,
			rate=10,
			currency="USD",
			conversion_rate=1,
		)
		if sale:
			doc = create_sales_invoice(**args, debit_to="Debtors - _TC1", income_account="Sales - _TC1")
		else:
			doc = make_purchase_invoice(**args, supplier_warehouse="Stores - _TC1")
		state = local_settlement.snapshot(self.company, local_fx.snapshot(self.company))
		kind = "collection" if sale else "payment"
		quote = next(r for r in state["rates"] if r["center"] == self.center and r["kind"] == kind)
		self.assertIn(self.cash, {r.name for r in state["accounts"]})
		self.assertIn(doc.name, {r.name for r in state["invoices"]})
		self.assertEqual(quote["rate"], "0.002" if sale else "0.0025")
		base = "3" if sale else "2.5"
		return doc, {
			"actor": frappe.session.user,
			"operation": str(uuid4()),
			"date": day or today(),
			"company": self.company,
			"kind": kind,
			"currency": "USD",
			"amount": "5",
			"outstanding": "10",
			"against": doc.name,
			"source": "",
			"control": doc.debit_to if sale else doc.credit_to,
			("customer" if sale else "supplier"): doc.customer if sale else doc.supplier,
			"settlement": {
				"center": self.center,
				"currency": "USD",
				"rate": "1",
				"quote": "",
				"original_rate": "1",
				"gain_account": "",
				"total": "5",
				"value": "5",
				"precision": get_currency_precision(),
				"round_even": state["round_even"],
				"payments": [
					dict(
						account=self.cash,
						currency="YER",
						amount="1000",
						rate=quote["rate"],
						quote=quote["quote"],
						value="2" if sale else "2.5",
					),
					dict(account="Cash - _TC1", currency="USD", amount=base, rate="1", quote="", value=base),
				],
			},
		}

	def test_both_sides_exactly_once(self):
		for sale in (True, False):
			invoice, data = self.payment(sale)
			receipt = local_settlement.post(data)
			self.assertEqual(local_settlement.post(data), receipt)
			doc = frappe.get_doc("Journal Entry", receipt["name"])
			self.assertEqual(doc.docstatus, 1)
			self.assertEqual(doc.total_debit, 5)
			self.assertEqual(doc.total_credit, 5)
			self.assertEqual(invoice.reload().outstanding_amount, 5)
			with self.assertRaises(frappe.ValidationError):
				local_settlement.post(dict(data, operation=str(uuid4())))
			doc.cancel()
			self.assertEqual(invoice.reload().outstanding_amount, 10)

	def test_unreviewed_changes_rejected(self):
		invoice, data = self.payment()
		line = data["settlement"]["payments"][0]
		for field, value in (
			("rate", "0.03"),
			("quote", "changed"),
			("value", "3"),
			("account", "Cash - _TC1"),
		):
			original = line[field]
			line[field] = value
			with self.assertRaises(frappe.ValidationError):
				local_settlement.post(data)
			line[field] = original
		with self.assertRaises(frappe.PermissionError):
			local_settlement.post(dict(data, actor="Guest"))
		self.quote.cancel()
		with self.assertRaises(frappe.ValidationError):
			local_settlement.post(data)
		self.assertEqual(invoice.reload().outstanding_amount, 10)

	def test_foreign_control_at_invoice_rate_with_exchange_gain(self):
		control = frappe.get_doc(
			dict(
				doctype="Account",
				company=self.company,
				account_name="Offline Rial Receivable",
				parent_account="Accounts Receivable - _TC1",
				account_type="Receivable",
				account_currency="YER",
			)
		).insert()
		customer = frappe.get_doc(
			dict(
				doctype="Customer",
				customer_name="Offline Rial Customer",
				customer_type="Individual",
				customer_group="_Test Customer Group",
				territory="_Test Territory",
				default_currency="YER",
				accounts=[dict(company=self.company, account=control.name)],
			)
		).insert()
		invoice = create_sales_invoice(
			company=self.company,
			customer=customer.name,
			debit_to=control.name,
			currency="YER",
			conversion_rate=0.001,
			rate=1000,
			qty=1,
			income_account="Sales - _TC1",
			expense_account="Cost of Goods Sold - _TC1",
			cost_center=self.center,
			warehouse="Stores - _TC1",
		)
		state = local_settlement.snapshot(self.company, local_fx.snapshot(self.company))
		quote = dict(currency="YER", rate="0.002", quote=self.quote.name, value="1")
		data = dict(
			actor=frappe.session.user,
			operation=str(uuid4()),
			date=today(),
			company=self.company,
			kind="collection",
			currency="USD",
			amount="1000",
			outstanding="1000",
			against=invoice.name,
			source="",
			control=control.name,
			customer=customer.name,
			settlement=dict(
				**quote,
				center=self.center,
				original_rate="0.001",
				gain_account=state["gain"],
				total="2",
				precision=get_currency_precision(),
				round_even=state["round_even"],
				payments=[
					dict(**quote, account=self.cash, amount="500"),
					dict(account="Cash - _TC1", currency="USD", amount="1", rate="1", quote="", value="1"),
				],
			),
		)
		receipt = local_settlement.post(data)
		self.assertEqual(invoice.reload().outstanding_amount, 0)
		doc = frappe.get_doc("Journal Entry", receipt["name"])
		self.assertEqual(doc.total_debit, 2)
		self.assertEqual(doc.accounts[-1].account, state["gain"])
		self.assertEqual(doc.accounts[-1].credit, 1)

	def test_delayed_sync_uses_original_posting_date(self):
		yesterday = str(add_days(today(), -1))
		prior = frappe.copy_doc(self.quote)
		prior.update(dict(date=yesterday, buying_rate=0.004, selling_rate=0.005))
		prior.insert().submit()
		invoice, data = self.payment(day=yesterday)
		with self.assertRaises(frappe.ValidationError):
			local_settlement.post(data)
		foreign, base = data["settlement"]["payments"]
		foreign.update(dict(rate="0.004", value="4", quote=prior.name))
		base.update(dict(amount="1", value="1"))
		result = local_settlement.post(data)
		journal = frappe.get_doc("Journal Entry", result["name"])
		self.assertEqual(str(journal.posting_date), yesterday)
		self.assertEqual(invoice.reload().outstanding_amount, 5)
