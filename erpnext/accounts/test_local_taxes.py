# License: GNU General Public License v3. See license.txt

from decimal import Decimal
from uuid import uuid4

import frappe
from frappe.utils import today

from erpnext.accounts import local_returns, local_taxes, local_trade
from erpnext.accounts.party import get_party_account
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalTaxes(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.load_test_records("Purchase Invoice")
		self.company = frappe.get_doc("Company", "_Test Company")

	def _template(self, kind):
		tax = frappe.db.get_value(
			"Account", {"company": self.company.name, "account_type": "Tax", "is_group": 0, "disabled": 0}
		)
		self.assertTrue(tax)
		template = frappe.new_doc(local_taxes.TEMPLATES[kind])
		template.company = self.company.name
		template.title = f"Local tax {uuid4().hex}"
		template.append(
			"taxes",
			{
				"charge_type": "On Net Total",
				"account_head": tax,
				"cost_center": self.company.cost_center,
				"description": "Test tax",
				"rate": 10,
				"category": "Total",
				"add_deduct_tax": "Add",
			},
		)
		return template.insert()

	def _invoice(self, kind, *, taxed=True):
		sale = kind == "sale"
		party = "_Test Customer" if sale else "_Test Supplier"
		name = self._template(kind).name if taxed else ""
		snapshot = local_taxes.snapshot(self.company.name)
		adjustment = {key: snapshot[key] for key in ("precision", "rounding", "row_wise")}
		rows = next(row["rows"] for row in snapshot[kind] if row["name"] == name) if taxed else []
		adjustment.update(template=name, rows=rows, discount="20", subtotal="200")
		return {
			"actor": frappe.session.user,
			"operation": str(uuid4()),
			"company": self.company.name,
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
				}
			],
			"control": get_party_account("Customer" if sale else "Supplier", party, self.company.name),
			"total": "198" if taxed else "180",
			"adjustment": adjustment,
		}

	def _roundtrip(self, kind, partial):
		payload = self._invoice(kind)
		receipt = local_trade.post(**payload)
		self.assertEqual(receipt, local_trade.post(**payload))
		invoice = frappe.get_doc(local_trade.INVOICES[kind], receipt["name"])
		self.assertEqual(invoice.discount_amount, 20)
		self.assertEqual(invoice.net_total, 180)
		self.assertEqual(invoice.total_taxes_and_charges, 18)
		self.assertEqual(invoice.outstanding_amount, 198)
		request = {**payload, "task": "return", "trade": kind, "source": payload["operation"]}
		del request["kind"]
		parts = 2 if partial else 1
		for _ in range(parts):
			request.update(operation=str(uuid4()), quantities=["1" if partial else "2"])
			result = local_returns.record(request)
			self.assertEqual(result, local_returns.record(request))
			note = frappe.get_doc(invoice.doctype, result["name"])
			self.assertEqual(note.return_against, invoice.name)
			self.assertEqual(note.net_total, -180 / parts)
			self.assertEqual(note.total_taxes_and_charges, -18 / parts)
			self.assertEqual(note.grand_total, -198 / parts)
		invoice.reload()
		self.assertEqual(invoice.outstanding_amount, 0)

	def test_partial_credit_notes(self):
		self._roundtrip("sale", True)

	def test_complete_debit_note(self):
		self._roundtrip("purchase", False)

	def test_discount_only(self):
		args = self._invoice("sale", taxed=False)
		result = local_trade.post(**args)
		invoice = frappe.get_doc("Sales Invoice", result["name"])
		self.assertEqual(invoice.grand_total, 180)
		self.assertEqual(invoice.net_total, 180)
		self.assertFalse(invoice.taxes)

	def test_untrusted_adjustments(self):
		args = self._invoice("sale")
		original = args["adjustment"]
		for extra in (
			{"rows": [{**original["rows"][0], "rate": "5"}]},
			{"rows": [{**original["rows"][0], "account": args["control"]}]},
			{"subtotal": "201"},
			{"discount": "-2"},
			{"discount": "200"},
			{"precision": False},
			{"template": ""},
		):
			self.assertRaises(
				frappe.ValidationError, local_trade.post, **(args | {"adjustment": original | extra})
			)
		self.assertRaises(frappe.ValidationError, local_trade.post, **(args | {"total": "200"}))
		template = frappe.get_doc(local_taxes.TEMPLATES["sale"], original["template"])
		template.taxes[0].rate = 11
		template.save()
		self.assertRaises(frappe.ValidationError, local_trade.post, **args)

	def test_precision_and_distribution(self):
		rows = [{"qty": "1", "rate": "10"}] * 3
		adjustment = {
			"subtotal": "30",
			"discount": "1",
			"precision": 2,
			"rounding": "even",
			"row_wise": False,
			"rows": [{"rate": "5"}],
		}
		result = local_taxes.amounts(rows, adjustment)
		self.assertEqual(result.net, [Decimal("9.67"), Decimal("9.66"), Decimal("9.67")])
		self.assertEqual(result.total, Decimal("30.45"))
		self.assertRaises(frappe.ValidationError, local_taxes.amounts, rows[:1], adjustment)
		adjustment["row_wise"] = True
		self.assertEqual(local_taxes.amounts(rows, adjustment).total, Decimal("30.44"))
		adjustment.update(subtotal="20", discount="0.01", rounding="legacy")
		self.assertEqual(local_taxes.amounts(rows[:2], adjustment).net, [Decimal("10"), Decimal("9.99")])

	def test_inclusive_compound(self):
		for kind in ("sale", "purchase"):
			args = self._invoice(kind)
			template = frappe.get_doc(local_taxes.TEMPLATES[kind], args["adjustment"]["template"])
			template.taxes[0].included_in_print_rate = 1
			accounts = frappe.get_all(
				"Account",
				filters={
					"name": ["!=", template.taxes[0].account_head],
					"company": self.company.name,
					"account_type": "Tax",
					"is_group": 0,
					"disabled": 0,
				},
				pluck="name",
				limit=2,
			)
			for charge, account in zip(
				("On Previous Row Total", "On Previous Row Amount"), accounts, strict=True
			):
				template.append(
					"taxes",
					{
						"charge_type": charge,
						"account_head": account,
						"description": charge,
						"cost_center": self.company.cost_center,
						"category": "Total",
						"add_deduct_tax": "Add",
						"rate": 5,
						"row_id": 1,
					},
				)
			template.save()
			rows = next(
				t["rows"] for t in local_taxes.snapshot(self.company.name)[kind] if t["name"] == template.name
			)
			args["adjustment"].update(rows=rows, discount="0", subtotal="220")
			args["lines"][0]["rate"] = "110"
			args["total"] = "232"
			result = local_trade.post(**args)
			invoice = frappe.get_doc(local_trade.INVOICES[kind], result["name"])
			self.assertEqual(invoice.net_total, 200)
			self.assertEqual(invoice.grand_total, 232)
			self.assertEqual([r.tax_amount for r in invoice.taxes], [20, 11, 1])
			args.pop("kind")
			note = local_returns.record(
				args
				| dict(
					operation=str(uuid4()),
					task="return",
					trade=kind,
					source=args["operation"],
					quantities=["1"],
				)
			)
			self.assertEqual(frappe.db.get_value(invoice.doctype, note["name"], "grand_total"), -116)
