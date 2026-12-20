# License: GNU General Public License v3. See license.txt
"""Read-only adapters for network reconciliation. No transfer or voucher API."""
import base64
import csv
import io
import os
import re
from contextlib import closing
from urllib.parse import urlsplit
from zipfile import ZipFile

import frappe
from frappe import _
from frappe.utils import getdate
from frappe.utils.safe_exec import get_safe_request_session

from erpnext.accounts.yemen_messaging import settings

HEADER = "رقم الحوالة,النوع,العملة,المبلغ,عملة العمولة,العمولة"
MAX_BYTES = 2_000_000


def _workbook(encoded):
	from openpyxl import load_workbook

	if len(encoded) > 2_666_668:
		raise ValueError
	raw = base64.b64decode(encoded, validate=True)
	if len(raw) > MAX_BYTES:
		raise ValueError
	with ZipFile(io.BytesIO(raw)) as archive:
		files = archive.infolist()
		if len(files) > 100 or sum(f.file_size for f in files) > 10_000_000:
			raise ValueError
		for part in files:
			if (
				part.flag_bits & 1
				or part.filename.lower().endswith(".bin")
				or "externalLinks/" in part.filename
			):
				raise ValueError
			if part.filename.endswith((".xml", ".rels")) and b"<!DOCTYPE" in archive.read(part).replace(
				b"\0", b""
			):
				raise ValueError
	with closing(load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)) as book:
		if len(book.worksheets) != 1:
			raise ValueError
		sheet = book.worksheets[0]
		sheet.reset_dimensions()
		for row in sheet.iter_rows():
			if len(row) > 100 or any(cell.data_type in ("f", "e") for cell in row):
				raise ValueError
			yield [cell.value for cell in row]


def mapped_statement(text="", workbook="", columns="", incoming="واردة", outgoing="صادرة"):
	"""Resolve exact column titles, never guess identifiers, signs, currency or direction."""
	try:
		if bool(text) == bool(workbook) or len(text.encode()) > MAX_BYTES:
			raise ValueError
		if not incoming.strip() or not outgoing.strip() or incoming.strip() == outgoing.strip():
			raise ValueError
		wanted = [s.strip() for s in next(csv.reader([columns or HEADER], strict=True))]
		if len(wanted) not in (4, 6) or len(set(wanted)) != len(wanted) or not all(wanted):
			raise ValueError
		rows = (
			_workbook(workbook) if workbook else csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True)
		)
		head = [str(v or "").strip() for v in next(rows)]
		if any(head.count(s) != 1 for s in wanted):
			raise ValueError
		indices = [head.index(s) for s in wanted]
		out = io.StringIO()
		writer = csv.writer(out)
		writer.writerow(HEADER.split(","))
		for index, row in enumerate(rows, 2):
			if index > 10001:
				raise ValueError
			if not any(v not in ("", None) for v in row):
				continue
			if not workbook and len(row) != len(head):
				raise ValueError
			if not isinstance(row[indices[0]], str):
				raise ValueError
			values = [str(row[i]).strip() if i < len(row) and row[i] is not None else "" for i in indices]
			values[1] = {incoming.strip(): "واردة", outgoing.strip(): "صادرة"}[values[1]]
			if len(values) == 4:
				values.extend(["", "0"])
			writer.writerow(values)
			if out.tell() > MAX_BYTES:
				raise ValueError
		return out.getvalue()
	except Exception:
		frappe.throw(
			_("راجع الملف وعناوين الأعمدة واتجاه الحوالة. استخدم ورقة واحدة دون صيغ ورقم حوالة نصيًا.")
		)


def _download(url, headers, params):
	from requests.adapters import Retry

	with get_safe_request_session() as session:
		session.get_adapter(url).max_retries = Retry(total=0)
		with session.get(
			url, headers=headers, params=params, timeout=(5, 15), allow_redirects=False, stream=True
		) as result:
			if (
				result.status_code != 200
				or result.headers.get("Content-Type", "").split(";")[0].lower() != "text/csv"
			):
				raise ValueError
			data = bytearray()
			for chunk in result.iter_content(65536):
				if len(data) + len(chunk) > MAX_BYTES:
					raise ValueError
				data.extend(chunk)
			return data.decode("utf-8-sig")


def fetch_statement(company, network, start, end):
	frappe.only_for(("Accounts Manager", "System Manager"))
	profiles = settings("yemen_statement_feeds").get(company)
	cfg = profiles.get(network) if isinstance(profiles, dict) else None
	if (
		not isinstance(cfg, dict)
		or cfg.get("enabled") is not True
		or not isinstance(cfg.get("users"), list)
		or frappe.session.user not in cfg["users"]
	):
		raise frappe.PermissionError
	try:
		url = cfg["url"]
		target = urlsplit(url)
		if (
			target.scheme != "https"
			or not target.hostname
			or target.username is not None
			or target.port not in (None, 443)
			or target.query
			or target.fragment
			or "\\" in url
		):
			raise ValueError
		params = [cfg["from_param"], cfg["to_param"]]
		if len(set(params)) != 2 or not all(re.fullmatch("[a-zA-Z0-9_-]{1,64}", p) for p in params):
			raise ValueError
		if not re.fullmatch("ERPNEXT_FEED_[A-Z0-9_]+", cfg["token_env"]):
			raise ValueError
		token = os.environ[cfg["token_env"]]
		if not token:
			raise ValueError
		text = _download(
			url,
			{"Authorization": f"Bearer {token}", "Accept": "text/csv"},
			{params[0]: str(getdate(start)), params[1]: str(getdate(end))},
		)
	except Exception:
		frappe.throw(_("تعذر جلب الكشف. راجع إعدادات الشبكة أو أرفق ملفًا يدويًا."))
	return mapped_statement(
		text=text,
		columns=cfg.get("columns", ""),
		incoming=cfg.get("incoming", "واردة"),
		outgoing=cfg.get("outgoing", "صادرة"),
	)
