# License: GNU General Public License v3. See license.txt

import frappe
from frappe.utils import add_days, today

from erpnext.accounts.doctype.remittance_record.remittance_record import create_draft
from erpnext.accounts.page.my_money.my_money import get_overview
from erpnext.tests.utils import ERPNextTestSuite


class TestRemittanceRecord(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Company")
		self.values = {
			"doctype": "Remittance Record",
			"company": "_Test Company",
			"posting_date": today(),
			"direction": "واردة",
			"status": "قيد المتابعة",
			"network": "شبكة الاختبار",
			"reference_no": frappe.generate_hash(),
			"sender_name": "المرسل",
			"receiver_name": "المستلم",
			"sent_currency": "INR",
			"sent_amount": 100,
		}

	def test_rejection_and_network_check(self):
		from erpnext.accounts.doctype.remittance_record.remittance_record import reconcile_network

		doc = frappe.get_doc(
			self.values | dict(direction="صادرة", fee=5, fee_currency="USD", network=frappe.generate_hash())
		).insert()

		def check():
			return reconcile_network(doc.company, doc.network, today(), today())

		result = check()
		self.assertEqual(len(result["issues"]), 2)
		self.assertEqual({r["currency"] for r in result["rows"]}, {"INR", "USD"})
		doc.status = "مرفوضة"
		self.assertRaises(frappe.ValidationError, doc.save)
		doc.reload()
		doc.status = "مرفوضة"
		doc.close_reason = "رفضت الشبكة"
		doc.save()
		self.assertFalse(check()["rows"])
		doc.status = "قيد المتابعة"
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_record_does_not_change_balances(self):
		company = self.values["company"]
		before = get_overview(company)
		record = frappe.get_doc(self.values).insert()
		after = get_overview(company)
		self.assertEqual(after["accounts"], before["accounts"])
		self.assertIn(record.name, [row.name for row in after["remittances"]])
		previous = get_overview(company, add_days(today(), -1))
		self.assertNotIn(record.name, [row.name for row in previous["remittances"]])
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": record.name}))

	def test_duplicate_scoped_to_network(self):
		frappe.get_doc(self.values.copy()).insert()
		values = {**self.values, "reference_no": " " + self.values["reference_no"].upper()}
		self.assertRaises(frappe.ValidationError, frappe.get_doc(values).insert)
		frappe.get_doc({**self.values, "network": "شبكة أخرى"}).insert()

	def test_reject_invalid_amounts_and_public_proof(self):
		for invalid in (
			{"sent_amount": 0},
			{"sent_amount": -1},
			{"status": "تم الاستلام"},
			{"received_amount": 100},
			{"fee": 10},
			{"proof": "/files/receipt.jpg"},
		):
			with self.subTest(invalid=invalid):
				self.assertRaises(frappe.ValidationError, frappe.get_doc({**self.values, **invalid}).validate)

	def test_duplicate_arabic_digits(self):
		frappe.get_doc({**self.values, "reference_no": "١٢٣٤"}).insert()
		self.assertRaises(
			frappe.ValidationError, frappe.get_doc({**self.values, "reference_no": "1234"}).insert
		)

	def test_status_and_follow_up(self):
		record = frappe.get_doc({**self.values, "follow_up_date": today()}).insert()
		record.status = "جاهزة للاستلام"
		record.save()
		record.status = "تم الاستلام"
		record.received_amount = 100
		record.received_currency = "INR"
		record.received_on = today()
		record.save()
		self.assertFalse(record.follow_up_date)
		record.status = "قيد المتابعة"
		self.assertRaises(frappe.ValidationError, record.save)
		record.reload()
		record.status = "مرتجعة"
		record.close_reason = "أعيد المبلغ"
		record.save()
		record.status = "تم الاستلام"
		self.assertRaises(frappe.ValidationError, record.save)

	def test_linked_drafts_no_posting(self):
		self.load_test_records("Sales Invoice")
		self.load_test_records("Journal Entry")
		rec = frappe.get_doc(
			{
				**self.values,
				"customer": "_Test Customer",
				"status": "تم الاستلام",
				"received_amount": 90,
				"received_currency": "INR",
				"fee": 5,
				"fee_currency": "INR",
			}
		).insert()
		for kind, doctype, field, expense in [
			("payment", "Payment Entry", "payment_entry", ""),
			("fee", "Journal Entry", "fee_entry", "Cost of Goods Sold - _TC"),
		]:
			args = dict(
				name=rec.name, modified=str(rec.modified), kind=kind, account="Cash - _TC", expense=expense
			)
			name = create_draft(**args)
			self.assertEqual(name, create_draft(**args))
			rec.reload()
			self.assertEqual(rec.get(field), name)
			doc = frappe.get_doc(doctype, name)
			self.assertEqual(doc.docstatus, 0)
			self.assertFalse(frappe.db.exists("GL Entry", {"voucher_type": doctype, "voucher_no": name}))
			if kind == "payment":
				self.assertEqual(doc.payment_type, "Receive")
				self.assertEqual(doc.received_amount, 90)
			else:
				self.assertEqual(doc.total_debit, 5)
		rec.received_amount = 120
		self.assertRaises(frappe.ValidationError, rec.save)

	def test_outgoing_supplier(self):
		self.load_test_records("Purchase Invoice")
		rec = frappe.get_doc({**self.values, "direction": "صادرة", "supplier": "_Test Supplier"}).insert()
		name = create_draft(rec.name, str(rec.modified), "Cash - _TC", "payment")
		doc = frappe.get_doc("Payment Entry", name)
		self.assertEqual(doc.payment_type, "Pay")
		self.assertEqual(doc.paid_amount, 100)
		self.assertEqual(doc.docstatus, 0)

	def test_reconcile_rechecks_final_payment_and_fee(self):
		from erpnext.accounts.doctype.remittance_record.remittance_record import reconcile_network

		self.load_test_records("Sales Invoice")
		self.load_test_records("Journal Entry")
		for changed in (False, True):
			rec = frappe.get_doc(
				self.values
				| dict(
					network=frappe.generate_hash(),
					customer="_Test Customer",
					status="تم الاستلام",
					received_amount=90,
					received_currency="INR",
					fee=5,
					fee_currency="INR",
				)
			).insert()
			payment_name = create_draft(rec.name, str(rec.modified), "Cash - _TC", "payment")
			rec.reload()
			fee_name = create_draft(
				rec.name, str(rec.modified), "Cash - _TC", "fee", "Cost of Goods Sold - _TC"
			)
			payment = frappe.get_doc("Payment Entry", payment_name)
			fee = frappe.get_doc("Journal Entry", fee_name)
			if changed:
				payment.paid_amount = payment.received_amount = 95
				fee.accounts[0].debit_in_account_currency = fee.accounts[1].credit_in_account_currency = 7
			payment.submit()
			fee.submit()
			result = reconcile_network(rec.company, rec.network, today(), today())
			self.assertEqual(len(result["issues"]), 2 if changed else 0)
			totals = result["rows"][0]
			self.assertEqual(float(totals["received_posted"]), 0 if changed else 90)
			self.assertEqual(float(totals["fees_posted"]), 0 if changed else 5)

	def test_rejected_reason_cannot_be_erased(self):
		doc = frappe.get_doc(self.values | dict(status="مرفوضة", close_reason="خطأ في الاسم")).insert()
		doc.close_reason = " "
		self.assertRaises(frappe.ValidationError, doc.save)
