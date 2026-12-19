# License: GNU General Public License v3. See license.txt
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import today

from erpnext.accounts import local_operations
from erpnext.selling import local_sales
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalOperations(ERPNextTestSuite):
	def setUp(self):
		self.load_test_records("Sales Invoice")
		self.data = dict(
			task="operation",
			company="_Test Company",
			actor=frappe.session.user,
			operation=str(uuid4()),
			date=today(),
			currency="INR",
		)

	def test_directory_retry_and_conflict(self):
		item = frappe.get_doc("Item", "_Test Item")
		payload = self.data | dict(
			mode="itemEdit", target=item.name, modified=str(item.modified), value="صنف تجريبي"
		)
		self.assertRaises(frappe.PermissionError, local_operations.record, payload | dict(actor="Guest"))
		ack = local_operations.record(payload)
		self.assertEqual(local_operations.record(payload), ack)
		self.assertEqual(item.reload().item_name, payload["value"])
		self.assertRaises(frappe.ValidationError, local_operations.record, payload | dict(value="تغيير"))
		self.assertRaises(
			frappe.ValidationError,
			local_operations.record,
			payload | dict(operation=str(uuid4()), modified="stale"),
		)

	def test_reject_unlinked_photo(self):
		data = self.data | dict(mode="photo", source=str(uuid4()), voucher="Sales Invoice", image="eA==")
		self.assertRaises(frappe.ValidationError, local_operations.record, data)

	def test_revoked_profile(self):
		profile = str(uuid4())
		with patch.dict(frappe.conf, local_revoked_profiles=[profile]), patch.object(
			frappe, "get_request_header", return_value=profile
		):
			self.assertRaises(frappe.PermissionError, local_sales.check_profile)
		with patch.dict(frappe.conf, local_revoked_profiles=[]):
			local_sales.check_profile()

	def test_reject_changed_exchange(self):
		payload = self.data | dict(
			mode="exchange",
			kind="journal",
			exchange=dict(
				side="collection",
				base="A",
				foreign="B",
				code="YRN",
				amount="400",
				quote="original",
				center="",
			),
		)
		with patch.object(local_operations, "calculate", return_value={"record": "changed"}):
			self.assertRaises(frappe.ValidationError, local_operations.record, payload)
