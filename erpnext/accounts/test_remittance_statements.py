# License: GNU General Public License v3. See license.txt
import base64
import io
import os
from unittest.mock import patch

import frappe
from frappe.utils import today
from openpyxl import Workbook

from erpnext.accounts import remittance_statements as feed
from erpnext.accounts.doctype.remittance_record.remittance_record import reconcile_network
from erpnext.tests.utils import ERPNextTestSuite


class TestRemittanceStatements(ERPNextTestSuite):
	columns = "Ref,Direction,Currency,Amount,Fee Currency,Fee"
	row = ("YER", "00123", "OUT", 100, "YRN", 2)
	header = ("Currency", "Ref", "Direction", "Amount", "Fee Currency", "Fee")

	def workbook(self, row):
		book = Workbook()
		book.active.append(self.header)
		book.active.append(row)
		raw = io.BytesIO()
		book.save(raw)
		book.close()
		return base64.b64encode(raw.getvalue()).decode()

	def test_xlsx_and_csv_explicit_mapping(self):
		file = self.workbook(self.row)
		kwargs = dict(columns=self.columns, incoming="IN", outgoing="OUT")
		csv = ",".join(self.header) + "\nYER,00123,OUT,100,YRN,2"
		expected = feed.mapped_statement(text=csv, **kwargs)
		self.assertIn("00123,صادرة,YER,100,YRN,2", expected)
		self.assertEqual(feed.mapped_statement(workbook=file, **kwargs), expected)
		for i, bad in [(1, 123), (2, "UNKNOWN"), (3, "=1+1")]:
			row = list(self.row)
			row[i] = bad
			self.assertRaises(
				frappe.ValidationError, feed.mapped_statement, workbook=self.workbook(row), **kwargs
			)
		self.assertRaises(
			frappe.ValidationError, feed.mapped_statement, text=csv, columns="Ref,Ref,Currency,Amount"
		)

	def test_configured_read_only_feed(self):
		self.load_test_records("Company")
		company, network = "_Test Company", "شبكة تجريبية"
		args = (company, network, today(), today())
		profile = dict(
			enabled=True,
			url="https://example.org/export",
			users=[frappe.session.user],
			token_env="ERPNEXT_FEED_DEMO",
			from_param="start",
			to_param="end",
		)
		config = dict(enabled=True, site=frappe.local.site, companies={company: {network: profile}})
		with patch.dict(frappe.conf, {"yemen_statement_feeds": config}), patch.dict(
			os.environ, {"ERPNEXT_FEED_DEMO": "test"}
		), patch.object(feed, "_download", return_value=feed.HEADER + "\nA,صادرة,YER,100,,0") as download:
			reconcile_network(*args)
			download.assert_not_called()
			result = reconcile_network(*args, use_feed=1)
			self.assertEqual(result["comparison"]["issues"][0][0], "A")
			self.assertEqual(download.call_args.args[2], {"start": today(), "end": today()})
			self.assertRaises(
				frappe.ValidationError, reconcile_network, *args, use_feed=1, statement=feed.HEADER
			)
			profile["url"] = "http://example.org/export"
			self.assertRaises(frappe.ValidationError, reconcile_network, *args, use_feed=1)
			profile["users"] = []
			self.assertRaises(frappe.PermissionError, reconcile_network, *args, use_feed=1)
			download.assert_called_once()

	def test_feed_limits_response_and_refuses_redirects(self):
		with patch.object(feed, "get_safe_request_session") as http:
			session = http.return_value.__enter__.return_value
			response = session.get.return_value.__enter__.return_value
			response.status_code = 302
			args = ("https://example.invalid/download", {"Authorization": "Bearer fake"}, {"start": today()})
			self.assertRaises(ValueError, feed._download, *args)
			self.assertFalse(session.get.call_args.kwargs["allow_redirects"])
			self.assertEqual(session.get_adapter.return_value.max_retries.total, 0)
			session.post.assert_not_called()
			response.status_code = 200
			response.headers = {"Content-Type": "text/csv"}
			response.iter_content.return_value = [b"x" * feed.MAX_BYTES, b"x"]
			self.assertRaises(ValueError, feed._download, *args)
