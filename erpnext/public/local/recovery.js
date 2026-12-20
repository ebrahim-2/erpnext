// Recover only work in progress. Never persist a login, passphrase, file or confirmation.
// An unfinished form is neither a voucher nor a request to synchronize.
const forms = {
	sale: "مسودة بيع",
	collection: "مسودة قبض",
	posting: "ترحيل",
	inventory: "حركة مخزون",
	cashCount: "جرد الصندوق",
	masters: "إضافة للدليل",
};
const controls = (form) =>
	Array.from(form.querySelectorAll("input,select,textarea")).filter(
		(field) => !["hidden", "file", "password", "search"].includes(field.type)
	);
const key = (field) => field.name || field.id || field.getAttribute("list") || field.type;
export function capture(form) {
	return controls(form).map((field) => ({
		name: key(field),
		...(field.dataset?.pack
			? { pack: { unit: field.dataset.pack, factor: field.dataset.packFactor } }
			: {}),
		value: field.type === "checkbox" ? field.checked : field.value,
	}));
}

// Dependencies (operation type, rows, account and party, stock unit...) must be
// rebuilt in document order. If an option disappeared never accept its replacement.
export function refill(form, fields, addRow, translate = (s) => s) {
	let missing = false;
	let index = 0;
	// Older drafts predate currency selection and use the company currency.
	const legacy = !fields.some((f) => f.name === "invoiceCurrency");
	for (const saved of fields) {
		let list = controls(form);
		if (legacy && list[index]?.name === "invoiceCurrency" && saved.name === "party") index += 2;
		if (index >= list.length || key(list[index]) !== saved.name) {
			if (addRow && ["code", "account", "items"].includes(saved.name)) {
				addRow();
				list = controls(form);
			}
		}
		const field = list[index];
		if (!field || key(field) !== saved.name) {
			missing = true;
			continue;
		}
		index++;
		if (field.type === "checkbox") field.checked = saved.value;
		else {
			const value = ["party", "code", "customer", "items", "batch"].includes(saved.name)
				? translate(saved.value, saved.name)
				: saved.value;
			field.value = value;
			if (field.value !== value) missing = true;
		}
		field.dispatchEvent(new Event("input", { bubbles: true }));
		field.dispatchEvent(new Event("change"));
		if (saved.pack && field.setPack) field.setPack(saved.pack);
	}
	return !missing;
}

export function setupRecovery({
	vault,
	el,
	notice,
	tab,
	posting,
	addLine,
	inventory,
	masters,
	cashCount,
	translate,
}) {
	const formFor = (id) => el(id).querySelector("form");
	const status = el("draftStatus");
	const resume = el("resume");
	const saved = new Map();
	const pending = new Map();
	let writing = 0;
	const failures = new Set();
	function refresh() {
		resume.replaceChildren();
		for (const [id, name] of Object.entries(forms)) {
			if (!vault.state.forms?.[id] || document.querySelector('[data-tab="' + id + '"]').hidden)
				continue;
			const link = document.createElement("button");
			link.type = "button";
			link.textContent = "متابعة " + name;
			link.onclick = () => tab(id);
			resume.append(link);
			const discard = document.createElement("button");
			discard.type = "button";
			discard.textContent = "تجاهل";
			discard.setAttribute("aria-label", "تجاهل نموذج " + name);
			discard.onclick = async () => {
				if (!window.confirm("هل تريد مسح النموذج غير المكتمل؟ لن تتغيّر العمليات المحفوظة.")) return;
				try {
					await vault.commit((s) => {
						delete s.forms?.[id];
					}, true);
					saved.delete(id);
					if (id === "posting") posting.build();
					if (id === "inventory") inventory.clear();
					if (id === "cashCount") cashCount.clear();
					if (id === "masters") masters.clear();
					if (id === "sale") {
						formFor(id).reset();
						el("lines").replaceChildren();
						addLine();
					}
					if (id === "collection") {
						el("against").value = "";
						el("against").dispatchEvent(new Event("change"));
					}
					refresh();
				} catch {
					notice("تعذّر مسح النموذج. أعد المحاولة.");
				}
			};
			resume.append(discard);
		}
		el("drafts").hidden = !writing && !failures.size && !resume.childElementCount;
		status.textContent = failures.size
			? "تعذّر حفظ النموذج. تحقّق من مساحة الجهاز قبل الإغلاق."
			: writing
			? "جارٍ حفظ النموذج…"
			: "نماذج غير مكتملة محفوظة على الجهاز فقط";
	}
	function save(id, form) {
		const fields = capture(form);
		const snapshot = JSON.stringify(fields);
		if (saved.get(id) === snapshot && vault.state.forms?.[id]) return;
		saved.set(id, snapshot);
		const waiting = pending.has(id);
		pending.set(id, fields);
		if (waiting) return;
		writing++;
		el("drafts").hidden = false;
		status.textContent = "جارٍ حفظ النموذج…";
		vault
			.commit((s) => {
				s.forms ||= {};
				s.forms[id] = pending.get(id);
				pending.delete(id);
			}, true)
			.then(() => {
				failures.delete(id);
			})
			.catch(() => {
				saved.delete(id);
				failures.add(id);
			})
			.finally(() => {
				writing--;
				if (!writing) refresh();
			});
	}
	for (const id of Object.keys(forms)) {
		const fields = vault.state.forms?.[id];
		const form = formFor(id);
		if (!form || !fields || document.querySelector('[data-tab="' + id + '"]').hidden) continue;
		const add =
			id === "sale"
				? addLine
				: id === "posting"
				? () => form.querySelector("[data-add-row]")?.click()
				: null;
		if (!refill(form, fields, add, translate))
			notice("تغيّرت بعض الخيارات. راجع النموذج المستعاد قبل الحفظ.");
	}
	for (const type of ["input", "change", "click"]) {
		el("workspace").addEventListener(type, (e) => {
			const form = e.composedPath().find((node) => node.tagName === "FORM");
			const id = form?.closest("section")?.id;
			if (!Object.hasOwn(forms, id)) return;
			// Some browsers and accessibility tools synthesize the change event
			// on a native picker. Our own restoration changes never bubble.
			if (!e.isTrusted && !(type === "change" && e.target.tagName === "SELECT")) return;
			if (type === "click" && !e.target.closest("button[type=button]")) return;
			if (
				type === "click" &&
				!["posting", "sale"].includes(id) &&
				!e.target.closest("[data-inventory-pick]")
			)
				return;
			if (type === "input" && e.target.tagName === "SELECT") return;
			save(id, form);
		});
	}
	refresh();
	return refresh;
}
