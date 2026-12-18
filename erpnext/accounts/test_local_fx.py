# License: GNU General Public License v3. See license.txt
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import add_days, today

from erpnext.accounts import local_fx, local_trade
from erpnext.accounts.party import get_party_account
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalFX(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")
		self.company = "_Test Company"

	def args(self, kind="sale", *, base_party=False):
		sale = kind == "sale"
		party_type = "Customer" if sale else "Supplier"
		party = "_Test " + party_type + ("" if base_party else " USD")
		return {
			"actor": frappe.session.user,
			"operation": str(uuid4()),
			"company": self.company,
			"date": today(),
			"currency": "USD",
			"kind": kind,
			"party": party,
			"lines": [
				{
					"code": "_Test Item",
					"unit": frappe.db.get_value("Item", "_Test Item", "stock_uom"),
					"qty": "2",
					"rate": "100",
					"account": "Sales - _TC" if sale else "Cost of Goods Sold - _TC",
				}
			],
			"control": get_party_account(party_type, party, self.company),
			"total": "200",
			"fx": {
				"rate": "65.25",
				"base_currency": "INR",
				"account_currency": "INR" if base_party else "USD",
				"base_total": "13050",
			},
		}

	def _verify(self, args):
		result = local_trade.post(**args)
		self.assertEqual(result, local_trade.post(**args))
		doc = frappe.get_doc(local_trade.INVOICES[args["kind"]], result["name"])
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual(doc.grand_total, 200)
		self.assertEqual(doc.base_grand_total, 13050)
		self.assertEqual(doc.party_account_currency, args["fx"]["account_currency"])
		self.assertEqual(doc.outstanding_amount, 200 if doc.party_account_currency == "USD" else 13050)
		rows = frappe.get_all(
			"GL Entry",
			filters={"voucher_type": doc.doctype, "voucher_no": doc.name, "is_cancelled": 0},
			fields=[
				"account",
				"debit",
				"credit",
				"debit_in_transaction_currency",
				"credit_in_transaction_currency",
				"debit_in_account_currency",
				"credit_in_account_currency",
			],
		)
		self.assertEqual(len(rows), 2)
		for row in rows:
			self.assertEqual(abs(row.debit - row.credit), 13050)
			self.assertEqual(abs(row.debit_in_transaction_currency - row.credit_in_transaction_currency), 200)
			self.assertEqual(
				abs(row.debit_in_account_currency - row.credit_in_account_currency),
				doc.outstanding_amount if row.account == args["control"] else 13050,
			)
		self.assertRaises(
			frappe.ValidationError,
			local_trade.post,
			**(args | {"fx": args["fx"] | {"rate": "66", "base_total": "13200"}}),
		)
		undo = {k: args[k] for k in ("actor", "company", "kind", "date")}
		undo.update(operation=str(uuid4()), original=args["operation"])
		reversed_doc = local_trade.reverse(**undo)
		self.assertEqual(reversed_doc, local_trade.reverse(**undo))
		self.assertEqual(frappe.db.get_value(doc.doctype, doc.name, "docstatus"), 2)

	def test_customer_and_supplier_foreign_control(self):
		self._verify(self.args())
		self._verify(self.args("purchase"))

	@ERPNextTestSuite.change_settings(
		"Accounts Settings", {"allow_multi_currency_invoices_against_single_party_account": 1}
	)
	def test_foreign_invoice_with_company_currency_control(self):
		self._verify(self.args(base_party=True))
		self._verify(self.args("purchase", base_party=True))

	def test_open_invoices_are_scoped_to_actor_and_permission(self):
		from erpnext.selling.local_sales import _open_invoices

		args = self.args()
		sale = local_trade.post(**args)
		op = args["operation"]
		self.assertEqual(_open_invoices(self.company, []), [])
		self.assertEqual(_open_invoices(self.company, [str(uuid4())]), [])
		self.assertEqual(_open_invoices("_Test Company 1", [op]), [])
		with patch("erpnext.accounts.local_balances._can_read", return_value=False):
			self.assertEqual(_open_invoices(self.company, [op]), [])
		actor = frappe.session.user
		try:
			frappe.session.user = "Guest"
			self.assertEqual(_open_invoices(self.company, [op]), [])
		finally:
			frappe.session.user = actor
		rows = _open_invoices(self.company, [op])
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].name, sale["name"])
		self.assertEqual(rows[0].party_account_currency, "USD")
		self.assertEqual(Decimal(rows[0].outstanding_amount), 200)

	def test_invalid_rate_projection_and_scope(self):
		args = self.args()
		self.assertRaises(frappe.ValidationError, local_trade.post, **(args | {"fx": None}))
		for change in (
			{"rate": "0"},
			{"rate": "1e3"},
			{"rate": "-1"},
			{"rate": "65.2500000001"},
			{"base_total": "13051"},
			{"base_currency": "YRN"},
			{"account_currency": "INR"},
			{"rate": "65.25", "submit": True},
		):
			self.assertRaises(
				frappe.ValidationError, local_trade.post, **(args | {"fx": args["fx"] | change})
			)
		self.assertRaises(frappe.ValidationError, local_trade.post, **(args | {"currency": "SAR"}))
		org = frappe.get_doc("Company", self.company)
		# Even when the total is exact, component rounding would give a different GL projection.
		with self.assertRaises(frappe.ValidationError):
			local_fx.validate(
				org,
				"USD",
				"USD",
				Decimal(1),
				[{"qty": "1", "rate": "0.01"}, {"qty": "1", "rate": "0.99"}],
				args["fx"] | {"base_total": "65.25"},
			)

	def test_foreign_controls_and_party_mappings(self):
		data = local_fx.snapshot(self.company)
		self.assertIn("USD", data["currencies"])
		for party, account, key in [
			("_Test Customer USD", "_Test Receivable USD - _TC", "customers"),
			("_Test Supplier USD", "_Test Payable USD - _TC", "suppliers"),
		]:
			self.assertIn(account, [r.name for r in data["accounts"]])
			self.assertIn({"name": party, "account": account, "currency": "USD"}, data[key])
		with patch.object(local_fx, "_can_read", return_value=False):
			self.assertIsNone(local_fx.snapshot(self.company))

	def test_only_latest_permitted_branch_quotes(self):
		company = "_Test Company 1"
		center = frappe.db.get_value(
			"Cost Center", {"company": company, "is_group": 0, "disabled": 0}, "name"
		)
		data = dict(
			doctype="Branch Exchange Rate",
			company=company,
			cost_center=center,
			date=today(),
			from_currency="YER",
			to_currency="USD",
			buying_rate=0.002,
			selling_rate=0.0025,
		)
		frappe.get_doc(data | {"date": add_days(today(), -1)}).insert().submit()
		latest = (
			frappe.get_doc(
				data | {"from_currency": "USD", "to_currency": "YER", "buying_rate": 400, "selling_rate": 500}
			)
			.insert()
			.submit()
		)
		frappe.get_doc(data | {"date": add_days(today(), 1)}).insert().submit()
		frappe.get_doc(data | {"date": today()}).insert()
		quotes = [
			q
			for q in local_fx.snapshot(company)["quotes"]
			if q.cost_center == center and "YER" in (q.from_currency, q.to_currency)
		]
		self.assertEqual([q.name for q in quotes], [latest.name])
		self.assertEqual(quotes[0].selling_rate, "500")
