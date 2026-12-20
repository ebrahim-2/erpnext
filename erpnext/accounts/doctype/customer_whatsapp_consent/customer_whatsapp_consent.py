# License: GNU General Public License v3. See license.txt
import frappe
from frappe import _
from frappe.model.document import Document


class CustomerWhatsAppConsent(Document):
	def validate(self):
		from erpnext.accounts.yemen_messaging import phone_number

		frappe.get_doc("Company", self.company).check_permission("read")
		customer = frappe.get_doc("Customer", self.customer)
		customer.check_permission("read")
		if not self.enabled:
			return
		phone = phone_number(self.phone)
		if not phone or phone != phone_number(customer.mobile_no) or customer.disabled:
			frappe.throw(_("طابق رقم واتساب برقم جوال العميل مع مفتاح الدولة."))
		if not (self.evidence or "").strip() or not (self.invoice or self.receipt or self.due):
			frappe.throw(_("حدد الرسائل المسموح بها وسجّل مرجع موافقة العميل وتاريخها."))
		self.phone = "+" + phone


def on_doctype_update():
	frappe.db.add_unique("Customer WhatsApp Consent", ["company", "customer"])
