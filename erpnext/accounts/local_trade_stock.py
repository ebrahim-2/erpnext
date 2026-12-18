# License: GNU General Public License v3. See license.txt
"""Validate and reconcile a stock-updating local invoice in the invoice transaction."""

from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import getdate, nowtime

from erpnext.accounts.default_accounts import PURCHASE_PRICE_VARIANCE, get_default_account
from erpnext.stock import get_warehouse_account, local_inventory, local_tracking
from erpnext.stock.utils import get_combine_datetime


def variance_accounts(company, codes):
	"""Resolve visible variance accounts in native Item → Item Group → Brand → Company order."""
	if (
		not codes
		or not local_tracking._readable("Item", ["item_group", "brand"])
		or not local_tracking._readable(
			"Account", ["disabled", "freeze_account", "is_group", "company", "account_currency"]
		)
	):
		return {}
	items = frappe.get_list(
		"Item", filters={"name": ["in", list(codes)]}, fields=["name", "item_group", "brand"], limit=0
	)
	fallback = get_default_account(company, PURCHASE_PRICE_VARIANCE)
	# Query once per level, independently restricting the child records to
	# readable masters. Never guess a fallback through a concealed override.
	field = "purchase_price_variance_account"
	resolved = {}
	unresolved = {item.name for item in items}
	for parent, table, key in (
		("Item", "item_defaults", "name"),
		("Item Group", "item_group_defaults", "item_group"),
		("Brand", "brand_defaults", "brand"),
	):
		parents = {item[key] for item in items if item.name in unresolved and item[key]}
		if not parents:
			continue
		meta = frappe.get_meta(parent)
		if (
			not frappe.has_permission(parent, "read")
			or meta.get_field(table).permlevel not in meta.get_permlevel_access("read")
			or field not in frappe.get_meta("Item Default").get_permitted_fieldnames(parenttype=parent)
		):
			unresolved.difference_update(item.name for item in items if item[key])
			continue
		allowed = (
			parents
			if parent == "Item"
			else set(frappe.get_list(parent, filters={"name": ["in", list(parents)]}, pluck="name", limit=0))
		)
		defaults = (
			dict(
				frappe.get_all(
					"Item Default",
					filters={
						"parenttype": parent,
						"parentfield": table,
						"parent": ["in", list(allowed)],
						"company": company,
					},
					fields=["parent", field],
					as_list=True,
					limit=0,
				)
			)
			if allowed
			else {}
		)
		for item in items:
			if item.name not in unresolved or not item[key]:
				continue
			if item[key] not in allowed:
				unresolved.remove(item.name)
			elif account := defaults.get(item[key]):
				resolved[item.name] = account
				unresolved.remove(item.name)
	if fallback:
		resolved.update(dict.fromkeys(unresolved, fallback))
	if not resolved:
		return {}
	visible = {
		row.name
		for row in frappe.get_list(
			"Account",
			filters={
				"company": company,
				"account_currency": frappe.get_cached_value("Company", company, "default_currency"),
				"name": ["in", list(set(resolved.values()))],
				"disabled": 0,
				"is_group": 0,
			},
			fields=["name", "freeze_account"],
			limit=0,
		)
		if row.freeze_account != "Yes"
	}
	return {code: name for code, name in resolved.items() if name in visible}


def _variance(doc, item, standard_value, accounts):
	"""Positive for a debit to the variance account, negative for a credit."""
	difference = Decimal(str(item.base_net_amount)) - standard_value
	if difference:
		rate = Decimal(str(doc.conversion_rate))
		if item.item_code not in accounts:
			frappe.throw(_("راجع حساب فرق سعر الشراء."))
		if round(standard_value / rate, item.precision("net_amount")) * rate != standard_value:
			frappe.throw(_("لا يمكن تحويل التكلفة المعيارية بدقة. راجع سعر الصرف."))
	return difference


def _stock_value(doc, item, row, sale, account, rates, variance, expected):
	"""Check item-level costs and split a perpetual purchase between stock and PPV."""
	value = Decimal(str(row.stock_value_difference))
	if item.item_code in rates:
		rate = rates[item.item_code]
		if Decimal(str(row.valuation_rate)) != rate or value != Decimal(str(row.actual_qty)) * rate:
			frappe.throw(_("لم تتطابق قيمة المخزون مع التكلفة المعيارية للصنف."))
		if account and not sale and (difference := _variance(doc, item, value, variance)):
			expected[(account, "", not doc.is_return)] += difference if doc.is_return else -difference
			expected[(variance[item.item_code], "", difference > 0)] += abs(difference)
	elif not sale and value != Decimal(str(item.base_net_amount)):
		frappe.throw(_("لم تتطابق قيمة المخزون مع الفاتورة."))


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
		if isinstance(stock, dict) and "standard_rates" in stock:
			keys.add("standard_rates")
		if perpetual and not sale:
			keys.add("account")
			if isinstance(stock, dict) and "variance_accounts" in stock:
				keys.add("variance_accounts")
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
		units = {item.name: item.stock_uom for item in items}
		standard = {
			item.name
			for item in items
			if (item.valuation_method or company.valuation_method) == "Standard Cost"
		}
		reviewed = stock.get("standard_rates")
		rates = local_inventory.standard_rates(company.name, sorted(standard), lock=True) if standard else {}
		if ("standard_rates" in stock) != bool(standard) or (
			standard
			and (
				not isinstance(reviewed, dict)
				or set(reviewed) != standard
				or set(rates) != standard
				or any(
					local_inventory._number(reviewed[code]) != Decimal(rate) for code, rate in rates.items()
				)
				or frappe.db.exists(
					"Item Standard Cost",
					{
						"company": company.name,
						"item_code": ["in", sorted(standard)],
						"docstatus": 1,
						"effective_date": [">", date],
					},
				)
			)
		):
			frappe.throw(_("تغيّرت التكلفة المعيارية أو تاريخ سريانها. حدّث البيانات وراجع الفاتورة."))
		self.rates = {code: Decimal(rate) for code, rate in rates.items()}
		self.variance = variance_accounts(company.name, standard) if perpetual and not sale else {}
		if stock.get("variance_accounts", {}) != self.variance or ("variance_accounts" in stock) != bool(
			self.variance
		):
			frappe.throw(_("تغيّر حساب فرق سعر الشراء. حدّث البيانات وراجع الفاتورة."))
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

	def validate_prices(self, doc):
		"""Reject unrepresentable standard costs and unmatched variances before approval."""
		if not self.rates:
			return
		precision = frappe.get_precision("GL Entry", "debit_in_account_currency")
		for item in doc.items:
			if item.item_code in self.rates:
				value = Decimal(str(item.qty)) * self.rates[item.item_code]
				if value != round(value, precision):
					frappe.throw(_("راجع الكمية ودقة التكلفة المعيارية."))
				if not self.sale and self.account:
					_variance(doc, item, value, self.variance)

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
				"valuation_rate",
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
			):
				frappe.throw(_("لم تتطابق كمية المخزون أو قيمته مع الفاتورة."))
			_stock_value(doc, item, sle, self.sale, self.account, self.rates, self.variance, expected)
			if self.sale and self.account:
				# Native FIFO / moving-average valuation determines the cost, never the selling price.
				cost = local_inventory._precise(abs(value), precision)
				expected[(item.expense_account, "", not doc.is_return)] += cost
				expected[(self.account, "", bool(doc.is_return))] += cost
