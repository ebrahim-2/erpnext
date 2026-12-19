# License: GNU General Public License v3. See license.txt
from frappe.model.document import Document


class LocalOperatorPolicy(Document):
	def validate(self):
		import frappe
		from frappe import _

		if self.discount is None or not 0 <= self.discount <= 100 or (self.maximum or 0) < 0:
			frappe.throw(_("راجع حد العملية ونسبة الخصم."))
		for dt, value in (("Cost Center", self.cost_center), ("Warehouse", self.warehouse)):
			if value and frappe.get_cached_value(dt, value, "company") != self.company:
				frappe.throw(_("اختر فرعًا ومستودعًا للشركة نفسها."))


def on_doctype_update():
	import frappe

	frappe.db.add_unique("Local Operator Policy", ["user", "company"])
