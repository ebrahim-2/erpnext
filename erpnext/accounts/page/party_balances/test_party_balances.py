# License: GNU General Public License v3. See license.txt
import frappe
from frappe.utils import today

from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.page.business_day.business_day import details
from erpnext.accounts.page.business_health.business_health import review
from erpnext.accounts.page.exchange_calculator.exchange_calculator import calculate
from erpnext.accounts.page.party_balances.party_balances import prepare, profile
from erpnext.tests.utils import ERPNextTestSuite


class TestPartyBalances(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.company = "_Test Company 1"
		self.branch = (
			frappe.get_doc(
				dict(
					doctype="Cost Center",
					company=self.company,
					parent_cost_center="_Test Company 1 - _TC1",
					cost_center_name="Test Currency Branch",
				)
			)
			.insert()
			.name
		)
		self.quote = dict(
			doctype="Branch Exchange Rate",
			company=self.company,
			cost_center=self.branch,
			date=today(),
			from_currency="YER",
			to_currency="USD",
			buying_rate=0.002,
			selling_rate=0.0025,
		)

	def test_branch_approval_and_duplicate(self):
		quote = frappe.get_doc(self.quote).insert()

		def convert(side):
			return calculate(
				"YER", "USD", "1000", side, today(), company=self.company, cost_center=self.branch
			)

		self.assertEqual(convert("for_buying")["source"], "missing")
		quote.submit()
		self.assertEqual(convert("for_buying")["converted"], "2.00")
		self.assertEqual(convert("for_selling")["converted"], "2.50")
		self.assertEqual(
			calculate(
				"USD", "YER", "1", "for_buying", today(), company=self.company, cost_center=self.branch
			)["converted"],
			"400.00",
		)
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({**self.quote, "from_currency": "USD", "to_currency": "YER"}).insert().submit()
		quote.cancel()
		self.assertEqual(convert("for_buying")["source"], "missing")

	def test_independent_balances(self):
		invoice = create_sales_invoice(rate=12, qty=1)
		usd = create_sales_invoice(
			customer="_Test Customer USD",
			debit_to="_Test Receivable USD - _TC",
			currency="USD",
			conversion_rate=65,
			rate=7,
			qty=1,
		)
		link = dict(
			doctype="Party Currency Link",
			company=invoice.company,
			party_type="Customer",
			primary_party=invoice.customer,
			linked_party=usd.customer,
		)
		frappe.get_doc(link).insert()
		data = profile(invoice.company, "Customer", usd.customer)
		self.assertEqual(data["primary"], invoice.customer)
		self.assertEqual({r["currency"] for r in data["balances"]}, {"INR", "USD"})
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({**link, "primary_party": usd.customer, "linked_party": invoice.customer}).insert()

	def test_mixed_payment_and_reversal(self):
		frappe.get_doc(self.quote).insert().submit()
		cash = frappe.get_doc(
			dict(
				doctype="Account",
				company=self.company,
				account_name="Test Settlement Cash",
				parent_account="Cash In Hand - _TC1",
				account_type="Cash",
				account_currency="YER",
			)
		).insert()
		invoice = create_sales_invoice(
			company=self.company,
			customer="_Test Customer",
			debit_to="Debtors - _TC1",
			currency="USD",
			conversion_rate=1,
			rate=10,
			qty=1,
			income_account="Sales - _TC1",
			expense_account="Cost of Goods Sold - _TC1",
			cost_center=self.branch,
			warehouse="Stores - _TC1",
		)
		args = dict(
			company=self.company,
			party_type="Customer",
			party=invoice.customer,
			invoice=invoice.name,
			allocation="5",
			lines=[{"account": cash.name, "amount": "1000"}, {"account": "Cash - _TC1", "amount": "3"}],
			cost_center=self.branch,
		)
		with self.assertRaises(frappe.ValidationError):
			prepare(**{**args, "allocation": "7"})
		with self.assertRaises(frappe.ValidationError):
			prepare(**{**args, "allocation": "11"})
		result = prepare(**args)
		self.assertEqual(result["total"], 5)
		self.assertEqual(result["gain"], 0)
		je = frappe.get_doc(
			dict(
				doctype="Journal Entry",
				company=self.company,
				posting_date=today(),
				multi_currency=1,
				voucher_type="Journal Entry",
				accounts=result["accounts"],
			)
		).insert()
		self.assertEqual(invoice.reload().outstanding_amount, 10)
		je.submit()
		self.assertEqual(invoice.reload().outstanding_amount, 5)
		self.assertEqual(je.total_debit, je.total_credit)
		je.cancel()
		self.assertEqual(invoice.reload().outstanding_amount, 10)

	def test_daily_and_month_activity(self):
		before = review("_Test Company")["periods"][0]
		invoice = create_sales_invoice(rate=32, qty=1)
		after = review(invoice.company)["periods"][0]
		self.assertAlmostEqual(after["net"] - before["net"], 32)
		self.assertEqual(details(invoice.company, today())["profit"]["currency"], "INR")

	def test_receivable_exchange_gain(self):
		frappe.get_doc(self.quote).insert().submit()
		account = frappe.get_doc(
			dict(
				doctype="Account",
				company=self.company,
				account_name="Rial Receivable",
				parent_account="Accounts Receivable - _TC1",
				account_type="Receivable",
				account_currency="YER",
			)
		).insert()
		customer = frappe.get_doc(
			dict(
				doctype="Customer",
				customer_name="Rial Customer",
				customer_type="Individual",
				customer_group="_Test Customer Group",
				territory="_Test Territory",
				default_currency="YER",
				accounts=[dict(company=self.company, account=account.name)],
			)
		).insert()
		invoice = create_sales_invoice(
			company=self.company,
			customer=customer.name,
			debit_to=account.name,
			currency="YER",
			conversion_rate=0.001,
			rate=1000,
			qty=1,
			income_account="Sales - _TC1",
			expense_account="Cost of Goods Sold - _TC1",
			cost_center=self.branch,
			warehouse="Stores - _TC1",
		)
		result = prepare(
			self.company,
			"Customer",
			customer.name,
			invoice.name,
			"1000",
			[dict(account="Cash - _TC1", amount="2")],
			self.branch,
		)
		self.assertEqual(result["gain"], 1)
		journal = (
			frappe.get_doc(
				dict(
					doctype="Journal Entry",
					company=self.company,
					posting_date=today(),
					multi_currency=1,
					voucher_type="Journal Entry",
					accounts=result["accounts"],
				)
			)
			.insert()
			.submit()
		)
		self.assertEqual(invoice.reload().outstanding_amount, 0)
		self.assertEqual(journal.total_credit, 2)
		self.assertEqual(details(self.company, today())["profit"]["exchange"], 1)
