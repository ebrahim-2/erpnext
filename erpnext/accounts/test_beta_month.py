# License: GNU General Public License v3. See license.txt

from collections import defaultdict
from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts import local_trade
from erpnext.accounts.party import get_party_account
from erpnext.selling import local_sales
from erpnext.stock.doctype.item.test_item import create_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.tests.utils import ERPNextTestSuite


class TestBetaMonth(ERPNextTestSuite):
	def test_thirty_days_of_replayed_sales_and_collections(self):
		"""All postings stay in the test transaction rolled back by ERPNextTestSuite."""
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")
		company = "_Test Company"
		customer = "_Test Customer"
		cash, income = "Cash - _TC", "Sales - _TC"
		control = get_party_account("Customer", customer, company)
		warehouse = "_Test Warehouse - _TC"
		code = create_item(f"Beta month {uuid4().hex}", warehouse=warehouse, company=company).name
		end = today()
		make_stock_entry(
			item_code=code,
			company=company,
			to_warehouse=warehouse,
			posting_date=add_days(end, -30),
			qty=80,
			rate=60,
		)
		types = {"Sales Invoice": 30, "Payment Entry": 30, local_sales.RECEIPT: 60}
		before = {dt: frappe.db.count(dt, {"company": company}) for dt in types}
		expected = {}
		open_amounts = {}
		for i in range(30):
			day = str(add_days(end, i - 29))
			common = dict(
				actor=frappe.session.user, company=company, currency="INR", date=day, control=control
			)
			sale = dict(
				common,
				kind="sale",
				operation=str(uuid4()),
				party=customer,
				lines=[dict(code=code, unit="Nos", qty="2", rate="100", account=income)],
				stock={"warehouse": warehouse, "before": {code: str(80 - 2 * i)}},
				total="200",
			)
			invoice = local_trade.post(**sale)
			paid = 125 if i % 2 else 200
			collection = dict(
				common,
				customer=customer,
				operation=str(uuid4()),
				source=sale["operation"],
				against="",
				account=cash,
				amount=str(paid),
				outstanding="200",
			)
			receipt = local_sales.post_collection(**collection)
			# Simulate lost acknowledgements after both documents have already changed balances.
			self.assertEqual(local_trade.post(**sale), invoice)
			self.assertEqual(local_sales.post_collection(**collection), receipt)
			open_amounts[invoice["name"]] = 200 - paid
			expected["Sales Invoice", invoice["name"], day] = {control: 200, income: -200}
			expected["Payment Entry", receipt["name"], day] = {cash: paid, control: -paid}

		for dt, count in types.items():
			self.assertEqual(frappe.db.count(dt, {"company": company}) - before[dt], count, dt)
		invoices = frappe.get_all(
			"Sales Invoice",
			filters={"name": ["in", list(open_amounts)], "docstatus": 1},
			fields=["name", "grand_total", "outstanding_amount"],
		)
		self.assertEqual({r.name: r.outstanding_amount for r in invoices}, open_amounts)
		# 30 sales at 200. Fifteen paid in full, fifteen with 75 remaining.
		self.assertEqual(sum(r.grand_total for r in invoices), 6000)
		self.assertEqual(sum(r.outstanding_amount for r in invoices), 1125)

		ledger = defaultdict(lambda: defaultdict(int))
		balances = defaultdict(int)
		for row in frappe.get_all(
			"GL Entry",
			filters={
				"company": company,
				"voucher_no": ["in", [key[1] for key in expected]],
				"is_cancelled": 0,
			},
			fields=["voucher_type", "voucher_no", "posting_date", "account", "debit", "credit"],
		):
			net = row.debit - row.credit
			ledger[row.voucher_type, row.voucher_no, str(row.posting_date)][row.account] += net
			balances[row.account] += net
		self.assertEqual(ledger, expected)
		self.assertEqual(balances, {income: -6000, control: 1125, cash: 4875})
		self.assertEqual(sum(balances.values()), 0)
		stock = {"item_code": code, "warehouse": warehouse}
		self.assertEqual(frappe.db.get_value("Bin", stock, "actual_qty"), 20)
		entries = frappe.get_all(
			"Stock Ledger Entry",
			filters={**stock, "voucher_type": "Sales Invoice", "is_cancelled": 0},
			fields=["voucher_no", "actual_qty", "stock_value_difference"],
		)
		self.assertEqual(len(entries), 30)
		self.assertEqual({r.voucher_no for r in entries}, set(open_amounts))
		self.assertEqual(sum(r.actual_qty for r in entries), -60)
		self.assertEqual(sum(r.stock_value_difference for r in entries), -3600)
