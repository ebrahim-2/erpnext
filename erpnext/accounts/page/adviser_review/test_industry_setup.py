# License: GNU General Public License v3. See license.txt
import frappe

from erpnext.accounts.page.adviser_review import industry_setup as setup
from erpnext.tests.utils import ERPNextTestSuite


class TestIndustrySetup(ERPNextTestSuite):
	def test_profiles_are_additive_and_replay_safe(self):
		self.load_test_records("Sales Invoice")
		company = "_Test Company"
		default = frappe.db.get_single_value("Selling Settings", "selling_price_list")
		self.assertEqual(len(setup.PROFILES), 8)
		self.assertIn("تحويلات وصرافة", setup.options())
		for kind in setup.PROFILES:
			plan = setup.prepare(company, kind)
			self.assertTrue(plan["pending"])
			self.assertRaises(frappe.ValidationError, setup.prepare, company, kind, "wrong")
			setup.prepare(company, kind, plan["confirmation"])
			self.assertFalse(setup.prepare(company, kind, plan["confirmation"])["pending"])
			suggestions = setup.item_templates(company, kind)
			self.assertEqual(len(suggestions), len(setup.PROFILES[kind][0]))
			for dt, label in plan["pending"]:
				self.assertTrue(frappe.db.exists(dt, label))
				if dt == "Item Group":
					defaults = frappe.get_doc(dt, label).item_group_defaults
					self.assertEqual(defaults[0].company, company)
					self.assertEqual(defaults[0].default_price_list, plan["records"]["Price List"][0])
		self.assertEqual(frappe.db.get_single_value("Selling Settings", "selling_price_list"), default)

		self.assertFalse(setup.item_templates(company, "الخدمات")["خدمات مهنية"]["values"]["is_stock_item"])
		self.assertFalse(setup.item_templates(company, "المطاعم")["مكونات"]["values"]["is_sales_item"])
		self.assertTrue(
			setup.item_templates(company, "الصيدليات")["أدوية"]["values"]["allow_alternative_item"]
		)
		for kind, label, flag in [
			("الصيدليات", "أدوية", "has_expiry_date"),
			("محلات الإلكترونيات", "أجهزة", "has_serial_no"),
		]:
			profile = setup.item_templates(company, kind)[label]
			self.assertEqual(bool(profile["values"][flag]), not profile["tracking_disabled"])

	def test_no_unreviewed_repairs_to_existing_groups(self):
		self.load_test_records("Sales Invoice")
		company, industry = "_Test Company", "الخدمات"
		plan = setup.prepare(company, industry)
		setup.prepare(company, industry, plan["confirmation"])
		current = setup.prepare(company, industry)
		g1, g2 = current["records"]["Item Group"]
		frappe.delete_doc("Item Group", g2)
		self.assertRaises(frappe.ValidationError, setup.prepare, company, industry, current["confirmation"])
		self.assertFalse(frappe.db.exists("Item Group", g2))
		group = frappe.get_doc("Item Group", g1)
		group.item_group_defaults[0].default_price_list = current["records"]["Price List"][1]
		group.save()
		self.assertRaises(frappe.ValidationError, setup.prepare, company, industry)
