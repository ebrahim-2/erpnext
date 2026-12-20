# License: GNU General Public License v3. See license.txt
from erpnext.accounts.page.adviser_review.opening_review import SHEETS, _parse
from erpnext.tests.utils import ERPNextTestSuite


class TestOpeningReview(ERPNextTestSuite):
	def parse(self, sheet, content):
		return _parse(sheet, SHEETS[sheet][0] + "\n" + content, ["YER", "YRN"], "YER")

	def test_duplicate_and_currency(self):
		self.assertEqual(self.parse("العملاء", "C١,علي,\nc1,محمد,")["errors"], 1)
		self.assertEqual(self.parse("النقد", "A,ريال,100")["errors"], 1)
		result = self.parse("ديون العملاء", "أ,YER,١٠٠\nأ,YRN,٤٠٠")
		self.assertEqual(result["totals"], [["YER", "المبلغ", "100"], ["YRN", "المبلغ", "400"]])

	def test_balance_and_inventory(self):
		self.assertEqual(self.parse("ميزان الافتتاح", "A,YER,١٢٫٥,٠\nB,YER,0,12.50")["errors"], 0)
		self.assertEqual(self.parse("ميزان الافتتاح", "A,YER,1,0")["errors"], 1)
		self.assertEqual(
			self.parse("المخزون الافتتاحي", "A,مخزن,وحدة,٣,٢٫٥,YER")["totals"],
			[["YER", "قيمة المخزون", "7.5"]],
		)

	def test_normalized_batch_keys_and_original_line_numbers(self):
		from erpnext.accounts.page.adviser_review.opening_review import review_batch

		self.load_test_records("Company")
		sheets = {
			"النقد": SHEETS["النقد"][0] + "\nCash ١,INR,10",
			"البنوك": SHEETS["البنوك"][0] + "\n\ncASH 1,INR,10",
		}
		result = review_batch("_Test Company", sheets)
		self.assertEqual(result["errors"], 1)
		self.assertEqual(result["issues"][0][:2], ["البنوك", 3])

	def test_undo_preflights_the_entire_batch(self):
		import frappe

		from erpnext.accounts.page.adviser_review.opening_review import import_masters, undo_masters

		self.load_test_records("Purchase Invoice")
		first, second = frappe.generate_hash(), frappe.generate_hash()
		sheets = {"الأصناف": SHEETS["الأصناف"][0] + f"\n{first},First,Nos\n{second},Second,Nos"}
		result = import_masters("_Test Company", sheets, {"item_group": "All Item Groups"})
		item = frappe.get_doc("Item", first)
		item.description = "changed since import"
		item.save()
		self.assertRaises(frappe.ValidationError, undo_masters, "_Test Company", result["batch"])
		self.assertTrue(frappe.db.exists("Item", second))
