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
