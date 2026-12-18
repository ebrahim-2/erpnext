# License: GNU General Public License v3. See license.txt
from hashlib import sha256

import frappe
from frappe import _
from frappe.model.document import Document

from erpnext.accounts.party import get_party_account_currency, validate_party_gle_currency


def key(*parts):
	return sha256(frappe.as_json(parts).encode()).hexdigest()


class PartyCurrencyLink(Document):
	def validate(self):
		if self.party_type not in ("Customer", "Supplier") or self.primary_party == self.linked_party:
			frappe.throw(_("اختر سجلين مختلفين للعميل أو المورّد نفسه."))
		frappe.get_doc("Company", self.company).check_permission("read")
		currencies = {}
		for party in sorted([self.primary_party, self.linked_party]):
			doc = frappe.get_doc(self.party_type, party, for_update=True)
			doc.check_permission("read")
			currency = get_party_account_currency(self.party_type, party, self.company)
			if doc.disabled or not currency:
				frappe.throw(_("اختر طرفًا نشطًا له حساب محدد العملة."))
			validate_party_gle_currency(self.party_type, party, self.company, currency)
			currencies[party] = currency
		if len(set(currencies.values())) != 2:
			frappe.throw(_("العملتان متطابقتان. استخدم سجلًا بعملة حساب أخرى."))
		scope = {"company": self.company, "party_type": self.party_type, "name": ["!=", self.name]}
		for field, party in (("primary_party", self.linked_party), ("linked_party", self.primary_party)):
			if frappe.db.get_value(self.doctype, {**scope, field: party}, "name", for_update=True):
				frappe.throw(_("هذا الطرف مرتبط بالفعل. اختر الحساب الرئيسي مباشرة."))
		self.currency = currencies[self.linked_party]
		self.member_id = key(self.company, self.party_type, self.linked_party)
		self.group_currency = key(self.company, self.party_type, self.primary_party, self.currency)
