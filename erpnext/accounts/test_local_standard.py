# License: GNU General Public License v3. See license.txt

from uuid import uuid4

import frappe
from frappe.utils import today

from erpnext.accounts import local_returns, local_trade
from erpnext.accounts.default_accounts import COST_OF_GOODS_SOLD, get_default_account
from erpnext.accounts.local_trade_stock import variance_accounts
from erpnext.accounts.party import get_party_account
from erpnext.stock.doctype.item_standard_cost.test_item_standard_cost import (
	PI_COMPANY,
	PI_STORES,
	TEST_COMPANY,
	TEST_WAREHOUSE,
	create_item_standard_cost,
	create_standard_cost_item,
	ensure_ppv_account,
)
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalStandard(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")

	def _invoice(self, company, item, price, sale=False):
		perpetual = company == PI_COMPANY
		customer = "_Test Customer" if sale else "_Test Supplier"
		cost = get_default_account(company, COST_OF_GOODS_SOLD)
		stock = {
			"warehouse": PI_STORES if perpetual else TEST_WAREHOUSE,
			"before": {item.name: "2" if sale else "0"},
			"standard_rates": {item.name: "100"},
		}
		if perpetual and not sale:
			stock["account"] = "Stock In Hand - TCP1"
			stock["variance_accounts"] = variance_accounts(company, [item.name])
		return {
			"company": company,
			"party": customer,
			"actor": frappe.session.user,
			"currency": "INR",
			"date": today(),
			"kind": "sale" if sale else "purchase",
			"control": get_party_account("Customer" if sale else "Supplier", customer, company),
			"operation": str(uuid4()),
			"stock": stock,
			"total": str(price * 2),
			"lines": [
				{
					"code": item.name,
					"unit": item.stock_uom,
					"qty": "2",
					"rate": str(price),
					"account": "Sales - TCP1" if sale else cost,
				}
			],
		}

	def _return(self, args, before, qty):
		code = args["lines"][0]["code"]
		request = {
			**args,
			"task": "return",
			"trade": args["kind"],
			"operation": str(uuid4()),
			"source": args["operation"],
			"quantities": [str(qty)],
			"stock": {**args["stock"], "before": {code: str(before)}},
		}
		del request["kind"]
		receipt = local_returns.record(request)
		self.assertEqual(receipt, local_returns.record(request))
		return receipt["name"]

	def _variance(self, price, override):
		default = ensure_ppv_account(PI_COMPANY)
		account = "Stock Adjustment - TCP1" if override else default
		defaults = (
			[
				{
					"company": PI_COMPANY,
					"default_warehouse": PI_STORES,
					"purchase_price_variance_account": account,
				}
			]
			if override
			else []
		)
		item = create_standard_cost_item(item_defaults=defaults)
		create_item_standard_cost(item.name, 100, PI_COMPANY)
		args = self._invoice(PI_COMPANY, item, price)
		self.assertEqual(args["stock"]["variance_accounts"], {item.name: account})
		receipt = local_trade.post(**args)
		self.assertEqual(receipt, local_trade.post(**args))
		note = self._return(args, 2, 1)
		for name, qty in ((receipt["name"], 2), (note, -1)):
			filters = {"voucher_type": "Purchase Invoice", "voucher_no": name, "is_cancelled": 0}
			gl = frappe.get_all("GL Entry", filters=filters, fields=["account", "debit", "credit"])
			self.assertEqual(
				{row.account: row.debit - row.credit for row in gl},
				{
					"Stock In Hand - TCP1": qty * 100,
					account: qty * (price - 100),
					args["control"]: -qty * price,
				},
			)
			self.assertEqual(
				frappe.db.get_value("Stock Ledger Entry", filters, "stock_value_difference"), qty * 100
			)

	def test_positive_purchase_variance(self):
		self._variance(120, False)

	def test_negative_purchase_variance_item_override(self):
		self._variance(80, True)

	@ERPNextTestSuite.change_settings(
		"Accounts Settings", {"allow_multi_currency_invoices_against_single_party_account": 1}
	)
	def test_foreign_purchase_variance(self):
		account = ensure_ppv_account(PI_COMPANY)
		item = create_standard_cost_item()
		create_item_standard_cost(item.name, 100, PI_COMPANY)
		args = self._invoice(PI_COMPANY, item, 60)
		args.update(
			currency="USD",
			fx={"base_currency": "INR", "account_currency": "INR", "rate": "2", "base_total": "240"},
		)
		receipt = local_trade.post(**args)
		note = self._return(args, 2, 1)
		for name, qty in ((receipt["name"], 2), (note, -1)):
			filters = {"voucher_type": "Purchase Invoice", "voucher_no": name, "is_cancelled": 0}
			gl = frappe.get_all(
				"GL Entry",
				filters=filters,
				fields=["account", "debit_in_transaction_currency", "credit_in_transaction_currency"],
			)
			self.assertEqual(
				{
					row.account: row.debit_in_transaction_currency - row.credit_in_transaction_currency
					for row in gl
				},
				{"Stock In Hand - TCP1": qty * 50, account: qty * 10, args["control"]: -qty * 60},
			)

	def test_perpetual_sale_and_return(self):
		ensure_ppv_account(PI_COMPANY)
		item = create_standard_cost_item()
		create_item_standard_cost(item.name, 100, PI_COMPANY)
		local_trade.post(**self._invoice(PI_COMPANY, item, 100))
		args = self._invoice(PI_COMPANY, item, 140, sale=True)
		sale = local_trade.post(**args)
		note = self._return(args, 0, 2)
		for name, qty in ((sale["name"], -2), (note, 2)):
			filters = {"voucher_type": "Sales Invoice", "voucher_no": name, "is_cancelled": 0}
			self.assertEqual(
				frappe.db.get_value("Stock Ledger Entry", filters, "stock_value_difference"), qty * 100
			)

	def test_periodic_purchase_different_price(self):
		item = create_standard_cost_item()
		create_item_standard_cost(item.name, 100, TEST_COMPANY)
		args = self._invoice(TEST_COMPANY, item, 120)
		local_trade.post(**args)
		self._return(args, 2, 1)

	def test_stale_cost_or_account(self):
		ensure_ppv_account(PI_COMPANY)
		item = create_standard_cost_item()
		create_item_standard_cost(item.name, 100, PI_COMPANY)
		args = self._invoice(PI_COMPANY, item, 130)
		stock = args["stock"]
		for key, value in (
			("standard_rates", {item.name: "99"}),
			("variance_accounts", {item.name: args["control"]}),
		):
			self.assertRaises(
				frappe.ValidationError, local_trade.post, **(args | {"stock": stock | {key: value}})
			)
			stripped = {k: v for k, v in stock.items() if k != key}
			self.assertRaises(frappe.ValidationError, local_trade.post, **(args | {"stock": stripped}))
