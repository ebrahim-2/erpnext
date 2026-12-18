import { setupDebts } from "./debts.js";
import { setupPosting } from "./posting.js";
import { setupReports } from "./reports.js";
import { request, dependency, setDependencies, updateSnapshot, withCurrency } from "./ledger.js";
let posting, refreshDebts, refreshReports;
import { setupBackup } from "./backup.js";
import { setupCollections } from "./collect.js";
import { openDatabase, read, unlock } from "./vault.js";

let refreshCollections;
const el = (id) => document.getElementById(id);
const currency = { YER: "ريال يمني قديم", YRN: "ريال يمني جديد", USD: "دولار أمريكي", SAR: "ريال سعودي" };
const today = () => new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Aden" }).format(new Date());
const localTime = (ms) => new Date(ms).toLocaleString("ar-YE", { dateStyle: "short", timeStyle: "short" });
const expiry = 24 * 60 * 60 * 1000;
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
	if (age >= 0 && age <= expiry) return false;
	lock();
	return true;
}
function resetTimer() {
	if (!vault) return;
	clearTimeout(inactivity);
	inactivity = setTimeout(lock, 15 * 60000);
}
async function api(method, data) {
	const controller = new AbortController();
	const timeout = setTimeout(() => controller.abort(), 20000);
	try {
		const options = { cache: "no-store", redirect: "error", signal: controller.signal };
		if (data)
			Object.assign(options, {
				method: "POST",
				headers: { "Content-Type": "application/json", "X-Frappe-CSRF-Token": auth.csrf },
				body: JSON.stringify(data),
			});
		const path = method.startsWith("erpnext.accounts.")
			? method
			: "erpnext.selling.local_sales." + method;
		const response = await fetch("/api/method/" + path, options);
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
			notice("لأول استخدام، اتصل بالشبكة وسجّل الدخول بحساب لديه صلاحية المبيعات أو القبض.");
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
			if (Date.now() < opened.state.updated || Date.now() - opened.state.updated > expiry) {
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
			posting = setupPosting({
				vault,
				currency,
				row,
				el,
				number,
				today,
				notice,
				expired,
				render,
				tab,
				sync,
			});
			refreshDebts = setupDebts({ vault, el, row, currency, today });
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
			el("account").textContent =
				"ملف " +
				id.slice(0, 6) +
				" · " +
				(vault.state.data.user === "Administrator" ? "مدير النظام" : vault.state.data.user) +
				" · قفل تلقائي بعد ١٥ دقيقة من الخمول";
			resetTimer();
			render();
			addLine();
			sync();
			await new Promise((resolve) => window.addEventListener("pagehide", resolve, { once: true }));
		});
	} catch (err) {
		if (err.name === "OperationError") notice("تعذّر فتح الملف. تحقّق من عبارة المرور.");
		else if (!setup && (err.status || err.name === "TypeError"))
			notice("يلزم اتصال وتسجيل دخول لتحديث صلاحيات الملف بعد ٢٤ ساعة. عملياتك محفوظة.");
		else notice("تعذّر تجهيز الملف. تحقّق من الاتصال والصلاحيات ومساحة التخزين.");
	} finally {
		el("enter").disabled = false;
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
	const { customers, items } = vault.state.data;
	const query = el("find").value.trim().toLowerCase();
	const target = el("results");
	target.replaceChildren();
	const matches = [...customers, ...items].filter((r) =>
		[r.name, r.customer_name, r.item_name].join(" ").toLowerCase().includes(query)
	);
	for (const r of matches.slice(0, 50)) {
		row(target, r.customer_name || r.item_name, r.name, r.customer_name ? "عميل" : describe(r));
	}
	if (matches.length > 50) target.append("تظهر أول ٥٠ نتيجة. اكتب لتضييق البحث.");
	if (!matches.length) target.append("لا توجد نتائج في النسخة المحلية.");
}
const label = (r) => r.customer_name || r.item_name;
function lookup(list, input) {
	const value = input.value.trim();
	const exact = list.find((r) => r.name === value);
	if (exact) return exact;
	const matches = list.filter((r) => label(r) === value);
	return matches.length === 1 ? matches[0] : null;
}
function render() {
	const { queue, data, updated } = vault.state;
	el("title").textContent = data.company;
	el("currency").textContent = currency[data.currency] || data.currency;
	el("updated").textContent = "آخر تحديث للدليل · " + localTime(updated);
	el("limit").hidden = !data.limited;
	el("count").textContent = queue.filter((q) => !q.invoice && !q.resolved).length || "";
	for (const key of ["customers", "items"]) {
		el(key).replaceChildren(...data[key].map((r) => new Option(label(r), r.name)));
	}
	const out = el("outbox");
	out.replaceChildren();
	if (!queue.length) out.textContent = "لا توجد عمليات محلية.";
	for (const q of [...queue].reverse()) {
		const info = q.body;
		if (info.kind) {
			posting.history(q, out, (id) => {
				if (!syncing) sync(id);
				else notice("انتظر اكتمال المزامنة ثم أعد المحاولة.");
			});
			continue;
		}
		const lines = info.against
			? "قبض · " +
			  withCurrency(info.amount, currency[info.currency] || info.currency) +
			  " · " +
			  info.against +
			  " · " +
			  info.account
			: info.lines.map((r) => r.code + " × " + r.qty).join("، ");
		const entry = row(
			out,
			info.customer,
			(q.invoice || info.date) + " · " + lines,
			q.resolved
				? "تمت المعالجة يدويًا"
				: q.invoice
				? "تمت المزامنة"
				: q.review
				? "تحتاج إلى مراجعة"
				: "بانتظار المزامنة",
			q.resolved ? "resolved" : q.invoice ? "accepted" : q.review ? "review" : "pending"
		);
		if (q.invoice) invoiceLink(entry, q.invoice, Boolean(info.against));
		else if (q.review && !q.resolved) {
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
						"هل راجعت السجلات في النظام وعالجت هذه المسودة يدويًا؟ ستبقى في السجل المحلي ولن تُرسل أو تُضمّن في النسخ الاحتياطية."
					)
				)
					return;
				try {
					await vault.commit((s) => {
						const current = s.queue.find((r) => r.body.operation === info.operation);
						if (current?.review && !current.invoice) current.resolved = true;
					});
					render();
					notice("تم إيقاف المزامنة لهذه المسودة فقط.");
				} catch {
					notice("تعذّر حفظ التغيير. المسودة لا تزال بانتظار المراجعة.");
				}
			};
			const controls = document.createElement("div");
			controls.append(retryButton, resolveButton);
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
	refreshCollections();
	posting.refresh();
	refreshReports();
	refreshDebts();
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
		const item = lookup(vault.state.data.items, field);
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
	const customer = lookup(data.customers, el("customer"));
	if (!customer) return notice("اختر العميل من الدليل أو أدخل رقمه.");
	if (customer.default_currency && customer.default_currency !== data.currency)
		return notice("عملة العميل مختلفة. أنشئ هذه الفاتورة في النظام عند الاتصال.");
	const lines = [];
	for (const line of el("lines").children) {
		const [input, quantity] = line.querySelectorAll("input");
		const item = lookup(data.items, input);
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
		await vault.commit((s) => s.queue.push({ body }), true);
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
		.filter((q) => q.body.kind && !q.invoice && !q.resolved)
		.map((q) => q.body.operation);
	const versions = state.data.versions || {};
	const data = await api("snapshot", { company: state.data.company, pending, versions });
	for (const key of ["customers", "items", "books", "recent", "collections", "payables"]) {
		if (Object.hasOwn(data, key)) continue;
		if (!versions[key] || versions[key] !== data.versions?.[key] || !Object.hasOwn(state.data, key))
			throw new Error("snapshot");
		data[key] = state.data[key];
	}
	return data;
}
let rerun = false;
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
		let interrupted = false;
		for (const q of vault.state.queue) {
			if (q.invoice || q.resolved || (q.review && q.body.operation !== recheck)) continue;
			if (dependency(q, vault.state.queue)) {
				if (q.body.operation === recheck) notice("راجع العملية الأصلية وأرسلها أولًا.");
				continue;
			}
			let ack, reason;
			try {
				ack = q.body.kind
					? await api(...request(q.body))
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
					current.review = false;
				} else {
					current.review = true;
					current.reason = reason;
				}
				setDependencies(s.queue);
				const done = s.queue.filter((r) => r.invoice && !r.body.kind).slice(-30);
				s.queue = s.queue.filter((r) => r.body.kind || !r.invoice || done.includes(r));
			});
			render();
		}
		const data = await download(vault.state);
		if (data.user !== auth.user || data.company !== vault.state.data.company) return lock();
		await vault.commit((s) => {
			updateSnapshot(s, data);
		});
		render();
		if (interrupted) throw new Error("retry");
		retry = 0;
		status("متصل");
		if (vault.state.queue.some((q) => q.review && !q.resolved))
			notice("تحتاج بعض العمليات إلى مراجعة. افتح السجل لمراجعة السبب قبل إعادة الإرسال.");
		else if (!vault.state.queue.some((q) => !q.invoice && !q.resolved)) notice();
	} catch (err) {
		if ([401, 403].includes(err.status)) {
			el("workspace").prepend(el("login"));
			el("login").hidden = false;
			notice("تعذّرت المزامنة. تأكّد من تسجيل الدخول وصلاحياتك. ما زالت العمليات محفوظة.");
		}
		if (err.name === "QuotaExceededError")
			notice("مساحة التخزين غير كافية. لا تمسح بيانات المتصفح، وحرر مساحة ثم أعد المزامنة.");
		status(err.status ? "توقفت المزامنة" : navigator.onLine ? "بانتظار الاتصال" : "دون اتصال");
		retry = Math.min(6, retry + 1);
	} finally {
		syncing = el("sync").disabled = false;
		timer = setTimeout(() => sync(), rerun ? 0 : retry ? Math.min(120000, 2000 * 2 ** retry) : 300000);
		rerun = false;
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
window.addEventListener("online", () => sync());
window.addEventListener("offline", () => status("دون اتصال"));
window.addEventListener("pageshow", (event) => {
	if (event.persisted) lock();
});
for (const event of ["pointerdown", "keydown", "input"]) document.addEventListener(event, resetTimer);
start().catch(() => notice("لم يفتح التخزين المحلي. استخدم متصفحًا يتيح حفظ البيانات."));
