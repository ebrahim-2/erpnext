import { dependency, request, setDependencies } from "./ledger.js";
import { resolveBatchRefs } from "./tracking.js";
import { resolveMasterRefs } from "./masters.js";

// Older clients can save the version of a new section without keeping its contents.
// Request that section in full on upgrade, even if its server version has not changed.
export function snapshotVersions(data) {
	return Object.fromEntries(
		Object.entries(data.versions || {}).filter(([key]) => Object.hasOwn(data, key))
	);
}

const taskMethods = {
	order: "erpnext.selling.local_orders.record",
	schedule: "erpnext.accounts.local_schedule.record",
	operation: "erpnext.accounts.local_operations.record",
	approval: "erpnext.accounts.local_approval.decide",
	batch: "erpnext.stock.local_lots.create",
	inventory: "erpnext.stock.local_inventory.record",
	master: "erpnext.selling.local_masters.record",
	return: "erpnext.accounts.local_returns.record",
	cash_count: "erpnext.accounts.local_cash_count.record",
};

async function send(body, api, auth, attempt = 0) {
	const { workflow, ...outgoing } = body;
	try {
		const ack = body.task
			? await api(taskMethods[body.task], { payload: outgoing }, workflow)
			: body.kind
			? await api(...request(outgoing), workflow)
			: await api(body.against ? "save_collection" : "save_draft", body);
		if (!ack?.name || ack.operation !== body.operation) throw new Error("receipt");
		return { ack };
	} catch (err) {
		// Frappe reports competing database transactions as 508. Give other
		// cashiers time to finish, retrying the same operation, then back off.
		if (err.status === 508 && attempt < 2) {
			const delay = (150 + Math.random() * 200) * 2 ** attempt;
			await new Promise((resolve) => setTimeout(resolve, delay));
			return send(body, api, auth, attempt + 1);
		}
		// An outage or an ambiguous response must stop the entire run, leaving the same
		// operation ID in the outbox for an idempotent retry after reconnecting.
		if (![400, 403, 404, 409, 413, 417, 422].includes(err.status)) throw err;
		if (err.status === 403) {
			// A revoked item may block just one invoice. A changed session affects all of them.
			const current = await api("session");
			if (current.user !== auth.user) throw new Error("identity");
			if (current.csrf !== auth.csrf) throw err;
		}
		const reason =
			err.reason ||
			(err.status === 403
				? "تحقّق من صلاحية الترحيل."
				: err.status === 413
				? "حجم البيانات أكبر من الحد المسموح به. راجع المرفقات."
				: "راجع الحسابات والمبلغ والتاريخ وحالة المستند قبل إعادة المحاولة.");
		return { reason };
	}
}

function applyReceipts(state, results) {
	const byId = new Map(state.queue.map((q) => [q.body.operation, q]));
	for (const { operation, ack, reason } of results) {
		const current = byId.get(operation);
		if (!ack) {
			current.review = true;
			current.reason = reason;
			continue;
		}
		current.invoice = ack.name;
		if (current.body.mode === "photo") delete current.body.image;
		if (ack.payment) current.payment = ack.payment;
		current.hold = Boolean(ack.waiting);
		current.review = false;
		delete current.reason;
		const resolve =
			current.body.task === "master"
				? resolveMasterRefs
				: current.body.task === "batch"
				? resolveBatchRefs
				: null;
		if (resolve) {
			for (const r of state.queue) if (!r.invoice && !r.resolved) resolve(state, r.body);
		}
	}
	setDependencies(state.queue);
	const done = state.queue.filter((r) => r.invoice && !r.body.kind && !r.body.task).slice(-30);
	state.queue = state.queue.filter((r) => r.body.kind || r.body.task || !r.invoice || done.includes(r));
}

// Each commit encrypts both the entire catalog and a separate outbox. Group independent
// receipts, but persist prerequisites before sending a dependent voucher. Until a commit
// finishes, a device restart will replay the exact original requests with their original IDs.
export async function replayPending({ vault, api, auth, recheck, onProgress, onBlocked }) {
	let results = [];
	let lastWrite = Date.now();
	async function flush() {
		if (!results.length) return;
		const batch = results;
		results = [];
		await vault.commit((state) => applyReceipts(state, batch));
		lastWrite = Date.now();
		onProgress();
	}
	try {
		// A concurrent user save schedules a new run. Only replay the initial set here.
		for (const initial of vault.state.queue) {
			if (initial.invoice || initial.resolved) continue;
			const { body } = initial;
			const find = () => vault.state.queue.find((q) => q.body.operation === body.operation);
			let q = find();
			if (!q || q.invoice || q.resolved || (q.review && body.operation !== recheck)) continue;
			let parent = dependency(q, vault.state.queue);
			if (parent && results.length) {
				await flush();
				q = find();
				parent = dependency(q, vault.state.queue);
			}
			if (parent) {
				if (body.operation === recheck) onBlocked();
				continue;
			}
			const result = await send(q.body, api, auth);
			results.push({ operation: body.operation, ...result });
			if (
				!result.ack ||
				result.ack.waiting ||
				body.task === "master" ||
				body.task === "batch" ||
				body.mode === "photo" ||
				results.length >= 20 ||
				Date.now() - lastWrite >= 2000
			)
				await flush();
		}
	} finally {
		await flush();
	}
}
