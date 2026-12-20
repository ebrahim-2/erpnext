import { validateOrder } from "./orders.js";
import { validateSchedule } from "./debts.js";
import { validateOperation } from "./operations.js";
import { validateDecision } from "./approval.js";
import { validateBatch, resolveBatchRefs } from "./tracking.js";
import { validateReturn } from "./returns.js";
import { validateCashCount } from "./cash_count.js";
import { validateInventory } from "./inventory.js";
import { validateMaster, resolveMasterRefs } from "./masters.js";
import { validate, setDependencies } from "./ledger.js";
import { openBackup } from "./vault.js";

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const amount = /^[0-9]{1,12}(?:\.[0-9]{1,6})?$/;
const quantity = /^[0-9]{1,9}(?:\.[0-9]{1,6})?$/;
const common = ["actor", "company", "customer", "currency", "date", "operation"];
const payment = [...common, "against", "amount", "account", "outstanding"];

function text(value) {
	return typeof value === "string" && value.trim() && value.length <= 255;
}

function valid(body) {
	if (body && Object.hasOwn(body, "workflow")) {
		if (typeof body.workflow !== "string" || !/^[0-9a-f]{64}$/.test(body.workflow)) return false;
		body = { ...body };
		delete body.workflow;
	}
	if (body?.task) {
		if (body.kind || !uuid.test(body.operation) || ![body.actor, body.company, body.currency].every(text))
			return false;
		try {
			if (body.task === "order") validateOrder(body);
			else if (body.task === "schedule") validateSchedule(body);
			else if (body.task === "operation") validateOperation(body);
			else if (body.task === "return") validateReturn(body);
			else if (body.task === "cash_count") validateCashCount(body);
			else if (body.task === "master") validateMaster(body);
			else if (body.task === "batch") validateBatch(body);
			else if (body.task === "approval") validateDecision(body);
			else if (body.task === "inventory") validateInventory(body);
			else return false;
			return true;
		} catch {
			return false;
		}
	}
	if (body?.kind) {
		try {
			validate(body);
			return true;
		} catch {
			return false;
		}
	}
	if (!body || !common.every((field) => text(body[field]))) return false;
	if (!uuid.test(body.operation) || !/^[A-Z]{3}$/.test(body.currency)) return false;
	if (!/^\d{4}-\d{2}-\d{2}$/.test(body.date)) return false;
	if (Array.isArray(body.lines)) {
		return (
			Object.keys(body).length === common.length + 1 &&
			body.lines.length > 0 &&
			body.lines.length <= 100 &&
			body.lines.every(
				(line) =>
					line &&
					Object.keys(line).length === 3 &&
					text(line.code) &&
					text(line.unit) &&
					text(line.qty) &&
					quantity.test(line.qty) &&
					Number(line.qty) > 0
			)
		);
	}
	return (
		Object.keys(body).length === payment.length &&
		payment.every((field) => text(body[field])) &&
		amount.test(body.amount) &&
		Number(body.amount) > 0 &&
		amount.test(body.outstanding) &&
		Number(body.outstanding) > 0
	);
}

// A restored request may already have reached the server. Keep its original ID,
// require explicit review and never replace either an acknowledgement or a pending edit.
export async function restorePending(vault, file, passphrase) {
	const pending = await openBackup(file, passphrase);
	if (!Array.isArray(pending) || !pending.length || !pending.every(valid)) throw new Error("schema");
	let added = 0;
	await vault.commit(({ data, queue }) => {
		const existing = new Map(queue.map((row) => [row.body.operation, row]));
		for (const body of pending) {
			if (body.actor !== data.user || body.company !== data.company) throw new Error("identity");
			if (
				body.task &&
				body.task !== "cash_count" &&
				(body.fx?.base_currency || body.currency) !== data.currency
			)
				throw new Error("identity");
			if (body.task === "return") validateReturn(body, data.books?.precision);
			resolveMasterRefs({ data, queue }, body);
			resolveBatchRefs({ data, queue }, body);
			const known = existing.get(body.operation);
			if (known) {
				// Successful uploads discard the image. Never reattach or resend it when an
				// older backup also contains other vouchers that still need recovery.
				if (known.invoice && known.body.mode === "photo" && !Object.hasOwn(known.body, "image"))
					delete body.image;
				if (JSON.stringify(known.body) !== JSON.stringify(body)) throw new Error("conflict");
				continue;
			}
			if (body.kind) {
				if (
					!data.books?.can_read_ledger ||
					(body.fx?.base_currency || body.currency) !== data.currency
				)
					throw new Error("identity");
				validate(body, data.books.precision);
			}
			const row = { body, review: true, ...(body.workflow ? { hold: true } : {}) };
			queue.push(row);
			existing.set(body.operation, row);
			added++;
		}
		setDependencies(queue);
	}, true);
	return added;
}

function describe(error) {
	if (error.message === "identity") return "هذه النسخة تخص حسابًا أو شركة أخرى.";
	if (error.message === "conflict") return "توجد عملية بالرقم نفسه وبيانات مختلفة. لم تتغير العمليات.";
	if (error.name === "OperationError")
		return "تعذّر فتح النسخة. تحقّق من عبارة المرور والموقع وسلامة الملف.";
	if (error.name === "QuotaExceededError") return "المساحة غير كافية. حرّر مساحة دون مسح بيانات المتصفح.";
	if (error instanceof RangeError) return "اختر نسخة صالحة لا يتجاوز حجمها ٦٤ ميغابايت.";
	if (error.message === "schema") return "صيغة النسخة غير مدعومة. لم تتغير العمليات.";
	return "تعذّرت العملية. احتفظ بالنسخة الأصلية وأعد المحاولة.";
}

export function setupBackup(vault, render) {
	const status = document.getElementById("backupMessage");
	const save = document.getElementById("exportPending");
	const form = document.getElementById("importPending");
	const file = document.getElementById("backupFile");
	const password = document.getElementById("backupKey");
	const restore = form.querySelector("button");
	save.onclick = async () => {
		save.disabled = true;
		try {
			const backup = await vault.backup();
			if (!backup) {
				status.textContent = "لا توجد عمليات بانتظار المزامنة.";
				return;
			}
			const url = URL.createObjectURL(backup.file);
			const link = document.createElement("a");
			link.download = "pending-" + Date.now() + ".erpbackup";
			link.href = url;
			link.click();
			setTimeout(() => URL.revokeObjectURL(url), 60000);
			status.textContent =
				"عدد العمليات في النسخة المشفّرة " + backup.count + ". تأكد من اكتمال التنزيل.";
		} catch (error) {
			status.textContent = describe(error);
		} finally {
			save.disabled = false;
		}
	};
	form.onsubmit = async (event) => {
		event.preventDefault();
		if (!file.files.length || restore.disabled) return;
		restore.disabled = true;
		try {
			const count = await restorePending(vault, file.files[0], password.value);
			form.reset();
			render();
			status.textContent = count
				? "عدد العمليات المستعادة " + count + ". راجعها ثم اختر إعادة المحاولة لكل عملية."
				: "كل العمليات موجودة بالفعل.";
		} catch (error) {
			status.textContent = describe(error);
		} finally {
			password.value = "";
			restore.disabled = false;
		}
	};
}
