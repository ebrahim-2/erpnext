# License: GNU General Public License v3. See license.txt
"""Validate and reconcile a stock-updating local invoice in the invoice transaction."""

from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import getdate, nowtime

from erpnext.stock import get_warehouse_account, local_inventory, local_tracking
from erpnext.stock.utils import get_combine_datetime


class InvoiceStock:
	def __init__(self, company, sale, lines, date, stock):
		if not local_inventory.can_access() or not local_inventory._can_post(local_inventory.ENTRY):
			raise frappe.PermissionError
		self.sale = sale
		perpetual = company.enable_perpetual_inventory
		codes = {r["code"] for r in lines}
		keys = {"warehouse", "before"}
		if isinstance(stock, dict) and "tracking" in stock:
			keys.add("tracking")
		if perpetual and not sale:
			keys.add("account")
		if (
			not isinstance(stock, dict)
			or set(stock) != keys
			or not isinstance(stock["warehouse"], str)
			or not stock["warehouse"]
			or not isinstance(stock["before"], dict)
			or set(stock["before"]) != codes
			or len(lines) != len(codes)
			or (perpetual and company.enable_item_wise_inventory_account)
		):
			frappe.throw(_("اختر مستودعًا واحدًا وأدخل كل صنف مرة واحدة بوحدة المخزون."))
		warehouse = frappe.get_doc("Warehouse", stock["warehouse"], for_update=True)
		warehouse.check_permission("read")
		if warehouse.company != company.name or warehouse.is_group or warehouse.disabled:
			frappe.throw(_("راجع المستودع والشركة."))
		self.warehouse = warehouse.name
		self.account = None
		if perpetual:
			account = frappe.get_doc("Account", get_warehouse_account(warehouse))
			account.check_permission("read")
			if (
				account.company != company.name
				or account.disabled
				or account.is_group
				or account.account_currency != company.default_currency
				or account.account_type != "Stock"
				or account.root_type != "Asset"
				or (not sale and stock["account"] != account.name)
			):
				frappe.throw(_("تغيّر حساب المستودع. حدّث البيانات وراجع الفاتورة."))
			self.account = account.name

		# The caller has read permission on every item. Lock in a fixed order, even for
		# purchases whose destination bins will only be created on invoice submission.
		items = frappe.db.get_values(
			"Item",
			{
				**local_inventory.ITEM_FILTERS,
				"name": ["in", sorted(codes)],
				"is_sales_item" if sale else "is_purchase_item": 1,
			},
			["name", "stock_uom", "valuation_method", "has_serial_no", "has_batch_no"],
			for_update=True,
			order_by="name",
			as_dict=True,
		)
		units = {
			item.name: item.stock_uom
			for item in items
			if (item.valuation_method or company.valuation_method) != "Standard Cost"
		}
		if set(units) != codes:
			frappe.throw(_("استخدم أصناف المخزون المتاحة على الجهاز فقط."))
		whole = local_inventory._units(set(units.values()))
		self.precision = frappe.get_precision("Bin", "actual_qty")
		self.before = self._bins(codes)
		self.after = {}
		for line in lines:
			code, uom = line["code"], line["unit"]
			qty = Decimal(line["qty"])
			before = local_inventory._number(stock["before"][code], zero=True)
			after = before - qty if sale else before + qty
			if (
				self.precision > 6
				or units[code] != uom
				or uom not in whole
				or (whole[uom] and qty % 1)
				or local_inventory._precise(qty, self.precision) != qty
				or self.before.get(code, (0, 0))[0] != before
				or not 0 <= after < 10**12
			):
				frappe.throw(_("راجع كمية الصنف ووحدته ورصيد المستودع قبل الترحيل."))
			self.after[code] = after

		self.tracking = stock.get("tracking", {})
		quantities = {line["code"]: Decimal(line["qty"]) for line in lines}
		returning = all(q < 0 for q in quantities.values())
		local_tracking.validate(
			items,
			self.tracking,
			self.warehouse,
			quantities,
			company.name,
			inward=(sale == returning),
			returning=returning,
		)
		self.time = nowtime()
		if frappe.db.get_value(
			"Stock Ledger Entry",
			{
				"warehouse": self.warehouse,
				"item_code": ["in", sorted(codes)],
				"is_cancelled": 0,
				"posting_datetime": [">", get_combine_datetime(date, self.time)],
			},
			for_update=True,
		):
			frappe.throw(_("توجد حركة مخزون أحدث. راجع ترتيب الحركات في النظام."))

	def apply(self, doc):
		"""Attach the exact serial numbers and batches selected for each tracked item."""
		local_tracking.apply(doc, self.tracking)

	def _bins(self, codes):
		rows = frappe.db.get_values(
			"Bin",
			{"warehouse": self.warehouse, "item_code": ["in", sorted(codes)]},
			["item_code", "actual_qty", "stock_value"],
			for_update=True,
			order_by="name",
		)
		return {
			code: (local_inventory._precise(qty, self.precision), Decimal(str(value or 0)))
			for code, qty, value in rows
		}

	def verify(self, doc, expected):
		"""Require one native stock row per invoice line, with its matching bin and GL."""
		local_tracking.verify(doc, self.tracking)
		entries = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_type": doc.doctype, "voucher_no": doc.name, "is_cancelled": 0},
			fields=[
				"company",
				"posting_date",
				"warehouse",
				"item_code",
				"voucher_detail_no",
				"actual_qty",
				"qty_after_transaction",
				"stock_value",
				"stock_value_difference",
			],
		)
		by_item = {r.item_code: r for r in entries}
		if len(entries) != len(self.after) or set(by_item) != set(self.after):
			frappe.throw(_("حركات المخزون لا تطابق أصناف الفاتورة."))
		current = self._bins(self.after)
		precision = frappe.get_precision("GL Entry", "debit_in_account_currency")
		for item in doc.items:
			code = item.item_code
			sle = by_item[code]
			qty = Decimal(str(item.qty)) * (-1 if self.sale else 1)
			value = Decimal(str(sle.stock_value_difference))
			if (
				sle.company != doc.company
				or sle.warehouse != self.warehouse
				or getdate(sle.posting_date) != getdate(doc.posting_date)
				or sle.voucher_detail_no != item.name
				or Decimal(str(sle.actual_qty)) != qty
				or Decimal(str(sle.qty_after_transaction)) != self.after[code]
				or current.get(code) != (self.after[code], Decimal(str(sle.stock_value)))
				or self.before.get(code, (0, 0))[1] + value != Decimal(str(sle.stock_value))
				or (self.sale and (value <= 0 if doc.is_return else value >= 0))
				or (not self.sale and value != Decimal(str(item.base_net_amount)))
			):
				frappe.throw(_("لم تتطابق كمية المخزون أو قيمته مع الفاتورة."))
			if self.sale and self.account:
				# Native FIFO / moving-average valuation determines the cost, never the selling price.
				cost = local_inventory._precise(abs(value), precision)
				expected[(item.expense_account, "", not doc.is_return)] += cost
				expected[(self.account, "", bool(doc.is_return))] += cost
