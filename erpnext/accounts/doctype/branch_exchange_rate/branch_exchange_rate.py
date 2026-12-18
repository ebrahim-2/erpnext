# License: GNU General Public License v3. See license.txt
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.document import Document

from erpnext.accounts.page.exchange_calculator.exchange_calculator import CURRENCIES


def check_branch(company, cost_center):
	frappe.get_doc("Company", company).check_permission("read")
	center = frappe.get_doc("Cost Center", cost_center)
	center.check_permission("read")
	if center.company != company or center.disabled or center.is_group:
		frappe.throw(_("اختر مركز تكلفة نشطًا للفرع ضمن الشركة."))


class BranchExchangeRate(Document):
	def validate(self):
		check_branch(self.company, self.cost_center)
		if self.from_currency == self.to_currency or {self.from_currency, self.to_currency} - CURRENCIES:
			frappe.throw(_("اختر عملتين مختلفتين من القائمة."))
		for value in (self.buying_rate, self.selling_rate):
			if not value or not Decimal(str(value)).is_finite() or value <= 0:
				frappe.throw(_("أدخل سعر شراء وسعر بيع أكبر من الصفر."))

	def before_submit(self):
		# Lock just this branch while checking for both direct and inverse duplicates.
		frappe.db.get_value("Cost Center", self.cost_center, "name", for_update=True)
		pair = ["in", [self.from_currency, self.to_currency]]
		if frappe.db.get_value(
			self.doctype,
			dict(
				company=self.company,
				cost_center=self.cost_center,
				date=self.date,
				docstatus=1,
				from_currency=pair,
				to_currency=pair,
			),
			"name",
			for_update=True,
		):
			frappe.throw(
				_("يوجد سعر معتمد لهاتين العملتين في هذا الفرع والتاريخ. ألغِ السعر السابق قبل تعديله.")
			)
