import { orderDetails, orderRoute } from "./orders.js";
import { operationLabel, operationRoute, evidenceAction } from "./operations.js";
import { voucherActions } from "./printing.js";
import { scheduleLabel } from "./debts.js";
import { approvals, decisionLabel } from "./approval.js";
import { translatedBatchRef, batchLabel, resolveBatchRefs } from "./tracking.js";
import { setupCashCount, cashCountLabel } from "./cash_count.js";
import { setupReturns } from "./returns.js";
import { setupInventory, inventoryLabel, stockCatalog } from "./inventory.js";
import {
	setupMasters,
	masterDirectory,
	masterLabel,
	masterName,
	translatedMasterRef,
	resolveMasterRefs,
} from "./masters.js";
import { setupRecovery } from "./recovery.js";
import { setupDebts } from "./debts.js";
import { setupPosting } from "./posting.js";
import { setupReports } from "./reports.js";
import {
	enqueue,
	request,
	dependency,
	setDependencies,
	updateSnapshot,
	withCurrency,
	tradeAmount,
	money,
} from "./ledger.js";
let posting, refreshDebts, refreshReports;
import { setupBackup } from "./backup.js";
import { setupCollections } from "./collect.js";
import { openDatabase, read, rescue, unlock } from "./vault.js";

let refreshCollections, inventory, masters, cashCount, recovery;
const el = (id) => document.getElementById(id);
const currency = { YER: "ريال يمني قديم", YRN: "ريال يمني جديد", USD: "دولار أمريكي", SAR: "ريال سعودي" };
const today = () =>
	new Intl.DateTimeFormat("sv-SE", { timeZone: vault?.state.data.time_zone || "Asia/Aden" }).format(
		new Date()
	);
const localTime = (ms) => new Date(ms).toLocaleString("ar-YE", { dateStyle: "short", timeStyle: "short" });
const expiry = (data) => Math.min(data.offline_hours || 24, 720) * 3600000;
let profileId;
let db,
	vault,
	auth,
	syncing = false,
	retry = 0,
	timer,
	inactivity,
	locked = false;

function notice(message = "") {
	el("notice").textContent = message;
	el("notice").hidden = !message;
}
function status(text) {
	el("connection").textContent = text;
}
function lock() {
	locked = true;
	document.body.replaceChildren();
	location.reload();
}
function expired() {
	const age = Date.now() - vault.state.updated;
	if (age >= 0 && age <= expiry(vault.state.data)) return false;
	lock();
	return true;
}
function resetTimer() {
	if (!vault) return;
	clearTimeout(inactivity);
	inactivity = setTimeout(lock, 15 * 60000);
}
async function api(method, data, workflow) {
	const controller = new AbortController();
	const timeout = setTimeout(() => controller.abort(), 20000);
	try {
		const headers = profileId ? { "X-ERPNext-Profile": profileId } : {};
		const options = { headers, cache: "no-store", redirect: "error", signal: controller.signal };
		if (data)
			Object.assign(options, {
				method: "POST",
				headers: {
					...headers,
					"Content-Type": "application/json",
					"X-Frappe-CSRF-Token": auth.csrf,
					...(workflow ? { "X-ERPNext-Workflow": workflow } : {}),
				},
				body: JSON.stringify(data),
			});
		const path = method.startsWith("erpnext.") ? method : "erpnext.selling.local_sales." + method;
		const response = await fetch("/api/method/" + path, options);
		if (response.headers.get("X-ERPNext-Profile-Revoked") === "1") {
			await new Promise((resolve, reject) => {
				const tx = db.transaction("profiles", "readwrite");
				tx.oncomplete = resolve;
				tx.onabort = () => reject(tx.error);
				tx.objectStore("profiles").put(true, ["revoked", profileId]);
			});
			if (vault) lock();
			throw new Error("revoked");
		}
		if (!response.ok) {
			let reason = "";
			if (response.status === 417 || response.status === 422) {
				const payload = await response.json().catch(() => ({}));
				const message =
					payload.errors?.[0]?.message || payload.exception?.split(": ").slice(1).join(": ");
				if (typeof message === "string" && /[ء-ي]/.test(message))
					reason = message.replace(/<[^>]*>/g, "").slice(0, 260);
			}
			throw Object.assign(new Error(method), { status: response.status, reason });
		}
		const result = await response.json();
		if (!result.message) throw new Error("response");
		return result.message;
	} finally {
		clearTimeout(timeout);
	}
}
async function install() {
	try {
		const registration = await navigator.serviceWorker.register("./sw.js", { updateViaCache: "none" });
		const ready = await Promise.race([
			navigator.serviceWorker.ready,
			new Promise((_, reject) => setTimeout(() => reject(new Error("timeout")), 15000)),
		]);
		if (!ready.active || ready.scope !== registration.scope) throw new Error("scope");
		const persisted = await navigator.storage?.persisted?.();
		const space = await navigator.storage?.estimate?.();
		if (space?.quota && space.quota - space.usage < 32 * 1024 * 1024) {
			el("ready").textContent = "مساحة الجهاز منخفضة. زامن العمليات ونزّل نسخة احتياطية قبل المتابعة.";
			return;
		}
		el("ready").textContent = persisted
			? "جاهز للعمل دون اتصال"
			: "ملفات التطبيق جاهزة. زامن بانتظام، فقد يفرغ المتصفح مساحة التخزين.";
	} catch {
		el("ready").textContent = "لم يكتمل تجهيز التطبيق للعمل دون اتصال. أعد فتحه عند توفر الشبكة.";
	}
}
function configure() {
	const setup = !el("profile").value;
	el("setup").hidden = el("company").disabled = el("confirmBox").hidden = !setup;
	el("confirm").required = setup;
	el("enter").textContent = setup ? "تجهيز الجهاز" : "فتح ملف العمل";
	el("enter").disabled = setup && !el("company").value;
	el("password").value = el("confirm").value = "";
	el("login").hidden = !setup || Boolean(auth);
}
async function start() {
	if (!window.isSecureContext || !crypto.subtle || !navigator.locks || !window.indexedDB) {
		return notice("يلزم متصفح حديث واتصال آمن لتجهيز الجهاز.");
	}
	install();
	db = await openDatabase();
	const ids = await read(db);
	for (const id of ids) el("profile").add(new Option("ملف " + id.slice(0, 6), id));
	el("profile").add(new Option("تجهيز ملف جديد", ""));
	el("profiles").hidden = !ids.length;
	el("profile").onchange = configure;
	configure();
	try {
		auth = await api("session");
		for (const { name } of auth.companies)
			el("company").add(new Option(name, name, false, name === auth.default));
		el("identity").textContent =
			"الحساب · " + (auth.user === "Administrator" ? "مدير النظام" : auth.user);
		status("متصل");
		if (!el("profile").value) configure();
	} catch (error) {
		status(error.status ? "يلزم تسجيل الدخول" : "دون اتصال");
		if (!ids.length)
			notice(
				"لأول استخدام، اتصل بالشبكة وسجّل الدخول بحساب لديه صلاحية المبيعات أو المحاسبة أو المخزون."
			);
	}
}

el("access").onsubmit = async (event) => {
	event.preventDefault();
	const setup = !el("profile").value;
	const id = el("profile").value || crypto.randomUUID();
	const password = el("password").value;
	if (setup && password !== el("confirm").value) return notice("عبارتا المرور غير متطابقتين.");
	el("enter").disabled = true;
	notice();
	if (setup) navigator.storage.persist?.().catch(() => {});
	try {
		await navigator.locks.request("erpnext-sales:" + id, { ifAvailable: true }, async (token) => {
			if (!token) return notice("الملف مفتوح في تبويب آخر. أغلقه ثم حاول مجددًا.");
			profileId = id;
			let revoked = await read(db, ["revoked", id]);
			if (!setup && auth) {
				try {
					auth = await api("session");
					if (revoked) {
						await new Promise((resolve, reject) => {
							const tx = db.transaction("profiles", "readwrite");
							tx.objectStore("profiles").delete(["revoked", id]);
							tx.oncomplete = resolve;
							tx.onabort = () => reject(tx.error);
						});
						revoked = false;
					}
				} catch (error) {
					if (error.message === "revoked") throw error;
				}
			}
			if (revoked) return notice("أوقف المسؤول هذا الملف. تواصل معه لاستعادة العمليات المعلّقة.");
			let initial;
			if (setup) {
				const data = await api("snapshot", { company: el("company").value });
				if (data.user !== auth.user) return lock();
				initial = { version: 1, data, updated: Date.now(), queue: [] };
			}
			const opened = await unlock(db, id, password, initial);
			if (
				auth &&
				(auth.user !== opened.state.data.user ||
					!auth.companies.some((c) => c.name === opened.state.data.company))
			)
				return notice("سجّل الدخول بالحساب الذي جهّز هذا الملف.");
			if (
				Date.now() < opened.state.updated ||
				Date.now() - opened.state.updated > expiry(opened.state.data)
			) {
				auth = await api("session");
				if (auth.user !== opened.state.data.user) return notice("سجّل الدخول بالحساب الأصلي.");
				const data = await download(opened.state);
				if (data.user !== auth.user) return lock();
				await opened.commit((s) => {
					updateSnapshot(s, data);
				});
			}
			vault = opened;
			setupBackup(vault, render);
			const context = { vault, el, row, today, number, notice, render, sync, expired, tab, currency };
			inventory = setupInventory(context);
			masters = setupMasters(context);
			cashCount = setupCashCount(context);
			posting = setupPosting({ ...context, returns: setupReturns(context) });
			refreshDebts = setupDebts(context);
			refreshReports = setupReports({ vault, currency, row, el });
			refreshCollections = setupCollections({
				vault,
				number,
				today,
				notice,
				tab,
				render,
				sync,
				currency,
				expired,
			});
			el("access").reset();
			el("gate").hidden = true;
			el("workspace").hidden = el("lock").hidden = false;
			el("account").title = id;
			el("account").textContent =
				"ملف " +
				id.slice(0, 6) +
				" · " +
				(vault.state.data.user === "Administrator" ? "مدير النظام" : vault.state.data.user) +
				" · قفل تلقائي بعد ١٥ دقيقة من الخمول";
			resetTimer();
			render();
			addLine();
			recovery = setupRecovery({
				...context,
				posting,
				inventory,
				masters,
				cashCount,
				addLine,
				translate: (value, name) =>
					name === "batch"
						? translatedBatchRef(vault.state, value)
						: translatedMasterRef(vault.state, value),
			});
			sync();
			await new Promise((resolve) => window.addEventListener("pagehide", resolve, { once: true }));
		});
	} catch (err) {
		if (err.message === "revoked") notice("أوقف المسؤول هذا الملف.");
		else if (err.name === "OperationError") {
			const copy = await rescue(db, id, password).catch(() => null);
			if (
				copy &&
				window.confirm(
					"تعذّر فتح الملف. هل تريد تنزيل نسخة مشفّرة من العمليات المعلّقة لاستعادتها في ملف جديد؟"
				)
			) {
				const link = document.createElement("a");
				link.download = "recovery-" + Date.now() + ".erpbackup";
				link.href = URL.createObjectURL(copy.file);
				link.click();
				setTimeout(() => URL.revokeObjectURL(link.href), 60000);
			}
			notice(
				copy ? "جهّز ملفًا جديدًا واستعد النسخة من السجل." : "تعذّر فتح الملف. تحقّق من عبارة المرور."
			);
		} else if (!setup && (err.status || err.name === "TypeError"))
			notice(
				"يلزم اتصال وتسجيل دخول لتحديث صلاحيات الملف بعد انتهاء مهلة العمل دون اتصال. عملياتك محفوظة."
			);
		else notice("تعذّر تجهيز الملف. تحقّق من الاتصال والصلاحيات ومساحة التخزين.");
	} finally {
		if (!locked) el("enter").disabled = false;
	}
};

function row(parent, title, detail, badge, kind = "") {
	const line = document.createElement("div");
	line.className = "entry row";
	const text = document.createElement("div");
	const strong = document.createElement("strong");
	strong.textContent = title;
	const desc = document.createElement("small");
	desc.textContent = detail;
	text.append(strong, desc);
	line.append(text);
	if (badge) {
		const tag = document.createElement("small");
		tag.textContent = badge;
		tag.className = kind;
		line.append(tag);
	}
	parent.append(line);
	return line;
}
function invoiceLink(line, name, payment = false) {
	const a = document.createElement("a");
	a.textContent = "فتح";
	a.href = (payment ? "/desk/payment-entry/" : "/desk/sales-invoice/") + encodeURIComponent(name);
	line.append(a);
}
function describe(item) {
	const rate = item.reference;
	const code = vault.state.data.currency;
	const unit = item.unit || item.stock_uom;
	const price =
		rate == null
			? unit
			: unit +
			  " · " +
			  withCurrency(
					Number(rate).toLocaleString("en-US", { maximumFractionDigits: 6 }),
					currency[code] || code
			  );
	return item.stock == null
		? price
		: price +
				" · الرصيد عند التحديث " +
				Number(item.stock).toLocaleString("en-US", { maximumFractionDigits: 6 });
}
function directory() {
	const { customers, items, suppliers } = masterDirectory(vault.state);
	const query = el("find").value.trim().toLowerCase();
	const target = el("results");
	target.replaceChildren();
	const matches = [...customers, ...suppliers, ...items].filter((r) =>
		[
			r.name,
			r.customer_name,
			r.item_name,
			r.supplier_name,
			r.code,
			r.barcode,
			...(barcodes.get(r.name) || []),
		]
			.join(" ")
			.toLowerCase()
			.includes(query)
	);
	for (const r of matches.slice(0, 50)) {
		row(
			target,
			label(r),
			r.local ? "محلي" : r.name,
			r.customer_name ? "عميل" : r.supplier_name ? "مورّد" : describe(r)
		);
	}
	if (matches.length > 50) target.append("تظهر أول ٥٠ نتيجة. اكتب لتضييق البحث.");
	if (!matches.length) target.append("لا توجد نتائج في النسخة المحلية.");
}
const label = (r) => r.customer_name || r.item_name || r.supplier_name;
let barcodes = new Map();
function lookup(list, input) {
	const value = input.value.trim();
	if (!value) return null;
	const matches = list.filter(
		(r) =>
			r.name === value ||
			label(r) === value ||
			r.code === value ||
			r.barcode === value ||
			(r.stock_uom && barcodes.get(r.name)?.includes(value))
	);
	return matches.length === 1 ? matches[0] : null;
}
function render() {
	const { queue, data, updated } = vault.state;
	el("title").textContent = data.company;
	el("currency").textContent = currency[data.currency] || data.currency;
	el("updated").textContent =
		"آخر تحديث · " + localTime(updated) + " · متاح دون اتصال حتى " + localTime(updated + expiry(data));
	barcodes = new Map(
		data.inventory?.items.map((i) => [
			i.name,
			i.barcodes.filter((b) => b.unit === i.stock_uom).map((b) => b.barcode),
		])
	);
	const directoryData = masterDirectory(vault.state);
	const stock = stockCatalog(vault.state);
	el("limit").hidden = !data.limited;
	el("count").textContent = queue.filter((q) => !q.invoice && !q.resolved).length || "";
	for (const key of ["customers", "items"]) {
		el(key).replaceChildren(
			...directoryData[key].map((r) => new Option(label(r), r.local ? label(r) : r.name))
		);
	}
	const out = el("outbox");
	out.replaceChildren();
	approvals(out, { vault, row, notice, sync, render, expired, currency, today });
	if (!queue.length && !out.childElementCount) out.textContent = "لا توجد عمليات محلية.";
	for (const q of [...queue].reverse()) {
		const info = q.body;
		if (info.kind) {
			posting.history(q, out, (id) => {
				if (!syncing) sync(id);
				else notice("انتظر اكتمال المزامنة ثم أعد المحاولة.");
			});
			voucherActions(out.lastElementChild, vault, q, currency);
			evidenceAction(out.lastElementChild, q, { vault, notice, sync, render, today });
			continue;
		}
		const task = info.task;
		const lines =
			task === "order"
				? orderDetails(info)
				: task === "schedule"
				? scheduleLabel(info)
				: task === "operation"
				? operationLabel(info)
				: task === "return"
				? [
						info.trade === "sale" ? "مرتجع مبيعات" : "مرتجع مشتريات",
						masterName(vault.state, info.party),
						withCurrency(
							money(tradeAmount(info), data.books?.precision),
							currency[info.currency] || info.currency
						),
						queue.find((r) => r.body.operation === info.source)?.invoice ||
							info.source.slice(0, 8),
				  ].join(" · ")
				: task === "cash_count"
				? cashCountLabel(info, currency)
				: task === "batch"
				? batchLabel(info)
				: task === "approval"
				? decisionLabel(info)
				: task === "master"
				? masterLabel(info)
				: task === "inventory"
				? inventoryLabel(info, stock)
				: info.against
				? "قبض · " +
				  withCurrency(info.amount, currency[info.currency] || info.currency) +
				  " · " +
				  info.against +
				  " · " +
				  info.account
				: info.lines.map((r) => masterName(vault.state, r.code) + " × " + r.qty).join("، ");
		const entry = row(
			out,
			task ? lines : masterName(vault.state, info.customer),
			[info.date, q.invoice, q.payment, task ? "" : lines, q.review && !q.resolved ? q.reason : ""]
				.filter(Boolean)
				.join(" · "),
			q.resolved
				? q.closed
					? "انتهت المراجعة دون ترحيل"
					: "تمت المعالجة يدويًا"
				: q.hold && !q.review && !q.blocked
				? q.invoice
					? "بانتظار الموافقة"
					: "طلب موافقة على الجهاز"
				: q.invoice
				? "تمت المزامنة"
				: q.review
				? "تحتاج إلى مراجعة"
				: q.blocked
				? "بانتظار معالجة الأصل"
				: "بانتظار المزامنة",
			q.resolved ? "resolved" : q.invoice && !q.hold ? "accepted" : q.review ? "review" : "pending"
		);
		voucherActions(entry, vault, q, currency);
		if (info.mode === "remit") evidenceAction(entry, q, { vault, notice, sync, render, today });
		if (q.invoice && task) {
			const route =
				task === "order"
					? orderRoute(info)
					: task === "operation"
					? operationRoute(info)
					: task === "schedule"
					? "todo"
					: task === "return"
					? info.trade === "sale"
						? "sales-invoice"
						: "purchase-invoice"
					: task === "cash_count"
					? "cashbox-close"
					: task === "batch"
					? "batch"
					: task === "approval"
					? info.doctype.toLowerCase().replaceAll(" ", "-")
					: task === "master"
					? info.action
					: info.action === "count"
					? "stock-reconciliation"
					: "stock-entry";
			const link = document.createElement("a");
			link.textContent = "فتح";
			link.href = "/desk/" + route + "/" + encodeURIComponent(q.invoice);
			entry.append(link);
		} else if (q.invoice) invoiceLink(entry, q.invoice, Boolean(info.against));
		else if ((q.review || q.blocked) && !q.resolved) {
			const retryButton = document.createElement("button");
			retryButton.textContent = "إعادة المحاولة";
			retryButton.onclick = () => {
				if (!syncing) sync(info.operation);
			};
			const resolveButton = document.createElement("button");
			resolveButton.textContent = "تمت المعالجة يدويًا";
			resolveButton.onclick = async () => {
				if (
					syncing ||
					!window.confirm(
						"هل راجعت السجلات في النظام وعالجت هذه العملية يدويًا؟ ستبقى في السجل المحلي ولن تُرسل أو تُضمّن في النسخ الاحتياطية."
					)
				)
					return;
				try {
					await vault.commit((s) => {
						const current = s.queue.find((r) => r.body.operation === info.operation);
						if ((current?.review || current?.blocked) && !current.invoice)
							current.resolved = true;
						setDependencies(s.queue);
					});
					render();
					notice("تم إيقاف المزامنة لهذه العملية فقط.");
				} catch {
					notice("تعذّر حفظ التغيير. العملية لا تزال بانتظار المراجعة.");
				}
			};
			const controls = document.createElement("div");
			if (!q.blocked) controls.append(retryButton);
			controls.append(resolveButton);
			entry.append(controls);
		}
	}
	const recent = el("recent");
	recent.replaceChildren();
	for (const r of data.recent) {
		const amount = Number(r.grand_total).toLocaleString("en-US", { maximumFractionDigits: 6 });
		const entry = row(
			recent,
			r.customer_name,
			r.name + " · " + ["مسودة", "معتمدة", "ملغاة"][r.docstatus],
			withCurrency(amount, currency[r.currency] || r.currency)
		);
		invoiceLink(entry, r.name);
	}
	if (!data.recent.length) recent.textContent = "لا توجد فواتير للعرض.";
	inventory.render();
	masters.render();
	cashCount.render();
	refreshCollections();
	posting.refresh();
	refreshReports();
	refreshDebts();
	recovery?.();
	directory();
}
function tab(name) {
	for (const b of document.querySelectorAll("nav button")) {
		el(b.dataset.tab).hidden = b.dataset.tab !== name;
		b.setAttribute("aria-pressed", String(b.dataset.tab === name));
	}
}
function addLine() {
	const line = el("line").content.firstElementChild.cloneNode(true);
	const field = line.querySelector("input");
	field.oninput = () => {
		const item = lookup(masterDirectory(vault.state).items, field);
		line.querySelector("small").textContent = item ? item.item_name + " · " + describe(item) : "";
	};
	line.querySelector("button").onclick = () => line.remove();
	el("lines").append(line);
}
function number(s) {
	return s
		.trim()
		.replace(/[٠-٩]/g, (d) => "٠١٢٣٤٥٦٧٨٩".indexOf(d))
		.replace("٫", ".");
}
el("invoice").onsubmit = async (event) => {
	event.preventDefault();
	if (el("save").disabled || vault.state.data.can_sell === false) return;
	const { data } = vault.state;
	if (expired()) return;
	const { customers, items } = masterDirectory(vault.state);
	const customer = lookup(customers, el("customer"));
	if (!customer) return notice("اختر العميل من الدليل أو أدخل رقمه.");
	if (customer.default_currency && customer.default_currency !== data.currency)
		return notice("عملة العميل مختلفة. أنشئ هذه الفاتورة في النظام عند الاتصال.");
	const lines = [];
	for (const line of el("lines").children) {
		const [input, quantity] = line.querySelectorAll("input");
		const item = lookup(items, input);
		const qty = number(quantity.value);
		if (!item || !/^[0-9]{1,9}(\.[0-9]{1,6})?$/.test(qty) || Number(qty) <= 0)
			return notice("اختر الصنف من الدليل وأدخل كمية موجبة.");
		lines.push({ code: item.name, unit: item.stock_uom, qty });
	}
	const body = {
		actor: data.user,
		company: data.company,
		customer: customer.name,
		currency: data.currency,
		date: today(),
		operation: crypto.randomUUID(),
		lines,
	};
	el("save").disabled = true;
	try {
		await vault.commit((s) => enqueue(s, body, "sale"), true);
		el("invoice").reset();
		el("lines").replaceChildren();
		addLine();
		notice("حُفظت على الجهاز. ستظهر كمسودة في النظام عند المزامنة.");
		render();
		tab("history");
		sync();
	} catch {
		notice("لم يتم الحفظ. تحقّق من مساحة التخزين وأعد المحاولة.");
	} finally {
		el("save").disabled = false;
	}
};

async function download(state) {
	const pending = state.queue
		.filter(
			(q) =>
				(q.body.kind || ["inventory", "return", "order"].includes(q.body.task)) &&
				!q.invoice &&
				!q.resolved
		)
		.map((q) => q.body.operation);
	const versions = state.data.versions || {};
	const invoices = state.queue
		.filter((q) => q.invoice && !q.body.original && ["sale", "purchase"].includes(q.body.kind))
		.map((q) => q.body.operation);
	const waiting = state.queue.filter((q) => q.hold && !q.resolved).map((q) => q.body.operation);
	const data = await api("snapshot", { company: state.data.company, pending, versions, invoices, waiting });
	for (const key of [
		"orders",
		"pos",
		"schedule",
		"operations",
		"customers",
		"items",
		"books",
		"approvals",
		"settlement",
		"taxes",
		"fx",
		"recent",
		"collections",
		"payables",
		"inventory",
		"masters",
		"cash_count",
	]) {
		if (Object.hasOwn(data, key)) continue;
		if (!versions[key] || versions[key] !== data.versions?.[key] || !Object.hasOwn(state.data, key))
			throw new Error("snapshot");
		data[key] = state.data[key];
	}
	return data;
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
let rerun = false;
async function pulse() {
	const queue = vault.state.queue.filter((q) => !q.resolved);
	const result = await api("erpnext.accounts.local_control.pulse", {
		company: vault.state.data.company,
		pending: queue.filter((q) => !q.invoice).length,
		review: queue.filter((q) => q.review || q.blocked || q.hold).length,
		version: 21,
	});
	return result.upgrade;
}

async function sync(recheck) {
	if (!vault || locked) return;
	if (expired()) return;
	if (syncing) {
		rerun = true;
		return;
	}
	clearTimeout(timer);
	syncing = el("sync").disabled = true;
	status("جارٍ المزامنة…");
	try {
		auth = await api("session");
		if (
			auth.user !== vault.state.data.user ||
			!auth.companies.some((c) => c.name === vault.state.data.company)
		)
			return lock();
		el("login").hidden = true;
		if (await pulse()) {
			status("حدّث التطبيق للمزامنة");
			return;
		}
		let interrupted = false;
		// Resolve against the latest committed queue. A previous acknowledgement
		// may have replaced temporary local names in a dependent invoice.
		for (const { body } of vault.state.queue) {
			const q = vault.state.queue.find((r) => r.body.operation === body.operation);
			if (!q || q.invoice || q.resolved || (q.review && q.body.operation !== recheck)) continue;
			if (dependency(q, vault.state.queue)) {
				if (q.body.operation === recheck) notice("راجع العملية الأصلية وأرسلها أولًا.");
				continue;
			}
			let ack, reason;
			try {
				const { workflow, ...outgoing } = q.body;
				ack = q.body.task
					? await api(taskMethods[q.body.task], { payload: outgoing }, workflow)
					: q.body.kind
					? await api(...request(outgoing), workflow)
					: await api(q.body.against ? "save_collection" : "save_draft", q.body);
				if (!ack.name || ack.operation !== q.body.operation) throw new Error("receipt");
			} catch (err) {
				ack = null;
				reason =
					err.reason ||
					(err.status === 403
						? "تحقّق من صلاحية الترحيل."
						: "راجع الحسابات والمبلغ والتاريخ وحالة المستند قبل إعادة المحاولة.");
				if (err.status === 401) throw err;
				if (err.status === 403) {
					// A revoked item can block this invoice without invalidating the whole session.
					const current = await api("session");
					if (current.user !== auth.user) return lock();
					if (current.csrf !== auth.csrf) throw err;
				}
				if (![400, 403, 404, 417, 422].includes(err.status)) {
					if (!err.status || err.status === 429) throw err;
					interrupted = true;
					continue;
				}
			}
			await vault.commit((s) => {
				const current = s.queue.find((r) => r.body.operation === q.body.operation);
				if (ack) {
					current.invoice = ack.name;
					if (current.body.mode === "photo") delete current.body.image;
					if (ack.payment) current.payment = ack.payment;
					current.hold = Boolean(ack.waiting);
					if (current.body.task === "batch") {
						for (const r of s.queue) if (!r.invoice && !r.resolved) resolveBatchRefs(s, r.body);
					}
					if (current.body.task === "master") {
						for (const r of s.queue) if (!r.invoice && !r.resolved) resolveMasterRefs(s, r.body);
					}
					current.review = false;
				} else {
					current.review = true;
					current.reason = reason;
				}
				setDependencies(s.queue);
				const done = s.queue.filter((r) => r.invoice && !r.body.kind && !r.body.task).slice(-30);
				s.queue = s.queue.filter((r) => r.body.kind || r.body.task || !r.invoice || done.includes(r));
			});
			render();
		}
		const data = await download(vault.state);
		if (data.user !== auth.user || data.company !== vault.state.data.company) return lock();
		await vault.commit((s) => {
			const blocked = s.queue.filter((q) => q.blocked && !q.invoice && !q.resolved && !q.review);
			updateSnapshot(s, data);
			// A decision from this device or a different approver can release a blocked voucher.
			if (blocked.some((q) => !q.blocked)) rerun = true;
		});
		render();
		await pulse();
		if (interrupted) throw new Error("retry");
		retry = 0;
		status("متصل");
		if (vault.state.queue.some((q) => (q.review || q.blocked) && !q.resolved))
			notice("تحتاج بعض العمليات إلى مراجعة. افتح السجل لمراجعة السبب قبل إعادة الإرسال.");
		else if (!vault.state.queue.some((q) => !q.invoice && !q.resolved)) notice();
	} catch (err) {
		if (locked) return;
		if ([401, 403].includes(err.status)) {
			el("workspace").prepend(el("login"));
			el("login").hidden = false;
			notice("تعذّرت المزامنة. تأكّد من تسجيل الدخول وصلاحياتك. ما زالت العمليات محفوظة.");
		}
		if (err.name === "QuotaExceededError")
			notice("مساحة التخزين غير كافية. لا تمسح بيانات المتصفح، وحرر مساحة ثم أعد المزامنة.");
		status(err.status ? "توقفت المزامنة" : navigator.onLine ? "بانتظار الاتصال" : "دون اتصال");
		retry = Math.min(6, retry + 1);
		if (!navigator.onLine && vault.state.queue.some((q) => !q.invoice && !q.review && !q.resolved)) {
			navigator.serviceWorker.ready
				.then((reg) => reg.sync?.register("erpnext-pending"))
				.catch(() => {});
		}
	} finally {
		if (!locked) {
			syncing = el("sync").disabled = false;
			timer = setTimeout(
				() => sync(),
				rerun ? 0 : retry ? Math.min(120000, 2000 * 2 ** retry) : 300000
			);
			rerun = false;
		}
	}
}
el("lock").onclick = lock;
el("add").onclick = () => {
	if (el("lines").children.length < 100) addLine();
};
el("sync").onclick = () => sync();
el("find").oninput = directory;
for (const b of document.querySelectorAll("nav button"))
	b.onclick = () => {
		if (
			b.dataset.tab === "posting" &&
			["payment", "collection"].includes(el("kind").value) &&
			!el("postFields").querySelector('[name="amount"]')?.value
		)
			posting.build();
		tab(b.dataset.tab);
	};
document.addEventListener("visibilitychange", () => {
	if (!document.hidden && vault && !locked) sync();
});
navigator.serviceWorker?.addEventListener("message", (e) => {
	if (e.data === "erpnext-reconnect" && navigator.onLine && vault && !locked) sync();
});
window.addEventListener("online", () => sync());
window.addEventListener("offline", () => status("دون اتصال"));
window.addEventListener("pageshow", (event) => {
	if (event.persisted) lock();
});
for (const event of ["pointerdown", "keydown", "input"]) document.addEventListener(event, resetTimer);
start().catch(() => notice("لم يفتح التخزين المحلي. استخدم متصفحًا يتيح حفظ البيانات."));
