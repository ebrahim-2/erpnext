# License: GNU General Public License v3. See license.txt
"""Check the combined ERPNext and Frappe source catalogs without relying on a site's chosen language."""

import json
import re
from pathlib import Path

import frappe
from babel.messages.pofile import read_po

from erpnext.tests.utils import ERPNextTestSuite

MODULES = (
	"doctype",
	"report",
	"workspace",
	"page",
	"dashboard_chart",
	"number_card",
	"workspace_sidebar",
	"print_format",
)


def _labels(meta, kind):
	for key in ("label", "title", "report_name", "chart_name", "workspace_name"):
		yield meta.get(key)
	if kind != "page":
		yield meta.get("name")
	for group in ("fields", "shortcuts", "links", "items"):
		for field in meta.get(group, []):
			if not isinstance(field, dict):
				continue
			yield field.get("label")
			if field.get("fieldtype") != "Select" or field.get("fieldname") == "naming_series":
				continue
			for option in (field.get("options") or "").splitlines():
				# Internal event and endpoint identifiers must remain literal.
				if option not in {"after_rename", "chat_completions", "anthropic_messages"}:
					yield option


class TestArabicCatalog(ERPNextTestSuite):
	def test_shared_arabic_labels(self):
		translated = set()
		labels = {}
		for app in ("frappe", "erpnext"):
			root = Path(frappe.get_app_path(app))
			with (root / "locale" / "ar.po").open("rb") as stream:
				for message in read_po(stream, locale="ar"):
					if message.id and message.string and not message.context and not message.fuzzy:
						translated.add(message.id)
			for kind in MODULES:
				for path in root.glob(f"*/{kind}/*/*.json"):
					meta = json.loads(path.read_text(encoding="utf-8"))
					if not isinstance(meta, dict) or not meta.get("doctype"):
						continue
					for label in _labels(meta, kind):
						if isinstance(label, str) and re.search("[a-zA-Z]", label):
							labels.setdefault(label, str(path.relative_to(root)))
		self.assertTrue(labels)
		self.assertEqual({label: labels[label] for label in labels.keys() - translated}, {})
