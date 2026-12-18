# License: GNU General Public License v3. See license.txt
"""Authorized cost basis for provisional stock movements on a disconnected device."""

import json
from decimal import Decimal, InvalidOperation

import frappe

from erpnext.accounts import default_accounts
from erpnext.accounts.local_balances import _can_read


def _layers(raw, expected):
	"""Discard incomplete or negative layers. Bin value remains the average-cost fallback."""
	try:
		rows = json.loads(raw, parse_float=Decimal, parse_int=Decimal)
		if not isinstance(rows, list) or len(rows) > 500:
			return
		result = []
		total = Decimal(0)
		for qty, rate in rows:
			if qty <= 0 or rate < 0 or qty.as_tuple().exponent < -6 or rate.as_tuple().exponent < -6:
				return
			total += qty
			result.append([format(qty, "f"), format(rate, "f")])
		if total == Decimal(expected):
			return result
	except (InvalidOperation, TypeError, ValueError, AttributeError):
		return


def add_valuation(company, inventory, books, invoices):
	# Restore original cost on a partial return even after the originating sale has synced.
	names = [row.name for row in invoices if row.get("customer")]
	fields = ["voucher_no", "item_code", "actual_qty", "stock_value_difference"]
	if names and _can_read("Stock Ledger Entry", fields):
		costs = {}
		for row in frappe.get_list(
			"Stock Ledger Entry",
			fields=fields,
			filters={
				"company": company,
				"is_cancelled": 0,
				"voucher_type": "Sales Invoice",
				"voucher_no": ["in", names],
				"actual_qty": ["<", 0],
			},
			limit=0,
		):
			if row.stock_value_difference is not None and row.stock_value_difference <= 0:
				costs.setdefault(row.voucher_no, {})[row.item_code] = dict(
					qty=format(-Decimal(str(row.actual_qty)), ".6f"),
					value=format(-Decimal(str(row.stock_value_difference)), ".6f"),
				)
		inventory["sale_costs"] = costs
	if books["perpetual"]:
		offset = frappe.get_cached_doc("Company", company).get_default_account(
			default_accounts.STOCK_ADJUSTMENT
		)
		if offset in {r.name for r in books["accounts"]}:
			books["defaults"]["adjustment"] = offset
	balances = {(r["item"], r["warehouse"]): r for r in inventory["balances"]}
	fields = ["item_code", "warehouse", "actual_qty", "stock_value"]
	if not balances or not _can_read("Bin", fields):
		return
	filters = {
		"item_code": ["in", list({k[0] for k in balances})],
		"warehouse": ["in", inventory["warehouses"]],
	}
	for r in frappe.get_list("Bin", fields=fields, filters=filters, limit=0):
		row = balances.get((r.item_code, r.warehouse))
		if (
			row
			and r.stock_value is not None
			and r.stock_value >= 0
			and Decimal(row["qty"]) == Decimal(str(r.actual_qty))
		):
			row["value"] = format(Decimal(str(r.stock_value)), ".6f")
	items = [i.name for i in inventory["items"] if i.get("valuation_method") in ("FIFO", "LIFO")]
	fields = ["item_code", "warehouse", "qty_after_transaction", "stock_queue", "stock_value"]
	if not items or not _can_read("Stock Ledger Entry", fields):
		return
	# Bound the history query on busy sites. Never substitute an older layer if the latest
	# readable row disagrees with the bin or was consolidated during reposting.
	seen = set()
	for r in frappe.get_list(
		"Stock Ledger Entry",
		fields=fields,
		filters={**filters, "item_code": ["in", items], "company": company, "is_cancelled": 0},
		order_by="posting_datetime desc, creation desc, name desc",
		limit=5000,
	):
		key = (r.item_code, r.warehouse)
		if key in seen:
			continue
		seen.add(key)
		row = balances.get(key)
		if not row or "value" not in row or not r.stock_queue or r.stock_value is None:
			continue
		if Decimal(row["value"]) != Decimal(str(r.stock_value)) or Decimal(row["qty"]) != Decimal(
			str(r.qty_after_transaction)
		):
			continue
		if layers := _layers(r.stock_queue, row["qty"]):
			row["layers"] = layers
