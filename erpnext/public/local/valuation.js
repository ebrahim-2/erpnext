// The server owns posted stock values. Replay only unsettled movements over the last
// permitted snapshot, with exact integer arithmetic and no guessed zero-cost issues.
import { units, money, withCurrency, tradeLines, converted } from "./ledger.js";
import { movements } from "./inventory.js";
import { taxAmounts } from "./taxes.js";

const scale = 1000000n;
const key = (item, warehouse) => JSON.stringify([item, warehouse]);
function round(n, d, step) {
	const div = d * step;
	return ((n + div / 2n) / div) * step;
}
function take(bin, quantity, step, last) {
	if (quantity === bin.qty) {
		bin.layers = [];
		return bin.value;
	}
	if (!bin.layers?.length) return round(bin.value * quantity, bin.qty, step);
	let sum = 0n;
	while (quantity > 0n) {
		const layer = last ? bin.layers.at(-1) : bin.layers[0];
		if (!layer) return;
		const used = layer.qty < quantity ? layer.qty : quantity;
		sum += used * layer.rate;
		quantity -= used;
		layer.qty -= used;
		if (!layer.qty) last ? bin.layers.pop() : bin.layers.shift();
	}
	return round(sum, scale, step);
}

function project({ data, queue }, candidate) {
	const rows = new Map(),
		prices = new Map(),
		bins = new Map();
	const { inventory, books } = data;
	if (!inventory || !books?.can_read_ledger) return { rows };
	const step = 10n ** BigInt(6 - books.precision);
	const catalog = new Map(inventory.items.map((i) => [i.name, i]));
	for (const b of inventory.balances) {
		if (b.value === undefined || units(b.qty) <= 0n) continue;
		bins.set(key(b.item, b.warehouse), {
			qty: units(b.qty),
			value: units(b.value),
			layers: b.layers?.map(([qty, rate]) => ({ qty: units(qty), rate: units(rate) })),
		});
	}
	let preview;
	for (const q of candidate ? [...queue, { body: candidate }] : queue) {
		const b = q.body;
		if (
			(!b.stock && b.task !== "inventory") ||
			q.included ||
			q.review ||
			q.resolved ||
			q.blocked ||
			q.hold
		)
			continue;
		const purchase = (b.kind || b.trade) === "purchase";
		const lines = b.stock ? tradeLines(b) : [];
		const net = b.stock ? taxAmounts(lines, b.adjustment).net : [];
		const changes = new Map();
		let transferred,
			total = 0n,
			complete = true;
		for (const [i, move] of movements(b).entries()) {
			const { item, warehouse, before, after } = move;
			const id = key(item, warehouse);
			const bin = bins.get(id) || (before === 0n ? { qty: 0n, value: 0n, layers: [] } : null);
			const plus = after > before,
				qty = plus ? after - before : before - after;
			if (!qty) continue;
			if (!bin || bin.qty !== before) {
				complete = false;
				bins.delete(id);
				continue;
			}
			const standard = b.stock?.standard_rates?.[item] || b.standard_rate;
			const method = catalog.get(item)?.valuation_method;
			const layerCost = method === "FIFO" || method === "LIFO";
			let value;
			if (standard) value = round(units(standard) * qty, scale, step);
			else if (purchase) value = converted(net[i], b.fx, books.precision);
			else if (!plus) value = take(bin, qty, step, method === "LIFO");
			else if (b.action === "transfer") value = transferred;
			else if (b.rate) value = round(units(b.rate) * qty, scale, step);
			else {
				const original = prices.get(key(item, b.source));
				const source = queue.find((r) => r.body.operation === b.source)?.invoice;
				const saved = inventory.sale_costs?.[source]?.[item];
				if (original) value = round(original.value * qty, original.qty, step);
				else if (saved) value = round(units(saved.value) * qty, units(saved.qty), step);
				else if (before > 0n) value = round(bin.value * qty, before, step);
			}
			if (value === undefined || (!plus && value > bin.value)) {
				complete = false;
				bins.delete(id);
				continue;
			}
			if (!plus && b.action === "transfer") transferred = value;
			else total += value;
			if (b.kind === "sale") prices.set(key(item, b.operation), { qty, value });
			if (plus && layerCost && bin.layers)
				bin.layers.push({ qty, rate: round(value * scale, qty, 1n) });
			if (!plus && purchase) bin.layers = undefined;
			bin.value += plus ? value : -value;
			bin.qty = after;
			if (after === 0n) bins.delete(id);
			else bins.set(id, bin);
			// Perpetual purchases already carry the inventory debit and price variance.
			const receipt = b.task === "order" && purchase;
			if (!books.perpetual || (purchase && !receipt)) continue;
			const asset = books.warehouse_accounts?.[warehouse];
			const offset = receipt
				? books.stock_account
				: b.stock
				? books.defaults.expense
				: books.defaults.adjustment;
			const delta = plus ? value : -value;
			changes.set(asset, (changes.get(asset) || 0n) + delta);
			if (receipt && net[i] !== delta) {
				const variance = b.stock.variance_accounts?.[item];
				changes.set(variance, (changes.get(variance) || 0n) + net[i] - delta);
			}
			if (b.action !== "transfer")
				changes.set(offset, (changes.get(offset) || 0n) - (receipt ? net[i] : delta));
		}
		if (complete && b === candidate) preview = total;
		if (complete && changes.size && [...changes.keys()].every(Boolean)) {
			const entries = [];
			for (const [account, value] of changes) {
				if (!value) continue;
				entries.push({
					account,
					debit: value > 0n ? money(value, books.precision) : "0",
					credit: value < 0n ? money(-value, books.precision) : "0",
					party: "",
					party_type: "",
				});
			}
			if (entries.length) rows.set(b.operation, entries);
		}
	}
	return { rows, preview };
}
export function projectedCosts(state) {
	return project(state).rows;
}
export function estimatedMovement(state, body, currency) {
	const { books } = state.data;
	if (!books?.can_read_ledger) return "";
	const { preview } = project(state, body);
	return preview === undefined
		? "لا تتوفر تكلفة موثوقة على الجهاز. تُحدّد القيمة عند المزامنة."
		: "التكلفة التقديرية · " +
				withCurrency(money(preview, books.precision), currency[books.currency] || books.currency);
}
