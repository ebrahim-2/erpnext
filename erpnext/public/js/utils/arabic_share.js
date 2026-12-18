// License: GNU General Public License v3. See license.txt
// Keep files in memory. The print endpoint applies the same checks as Desk.
const labels = {
	"Sales Invoice": "فاتورة بيع",
	"POS Invoice": "فاتورة نقطة بيع",
	"Purchase Invoice": "فاتورة شراء",
	Quotation: "عرض سعر",
	"Payment Entry": "سند قبض",
};

function printable(frm) {
	const doc = frm.doc;
	return (
		doc &&
		Object.hasOwn(labels, doc.doctype) &&
		!frm.is_new() &&
		[0, 1].includes(doc.docstatus) &&
		(doc.doctype !== "Payment Entry" || doc.payment_type === "Receive") &&
		frappe.model.can_print_doc(frm)
	);
}

$(document).on("form-refresh.erpnextArabicShare", (_event, frm) => {
	if (frappe.boot.lang === "ar" && printable(frm)) {
		frm.page.add_menu_item("مشاركة المستند", () => openShare(frm));
	}
});

function openShare(frm) {
	if (!printable(frm) || frm.is_dirty()) {
		frappe.msgprint("احفظ تغييراتك وتأكّد من صلاحية الطباعة قبل المشاركة.");
		return;
	}
	const { doctype, name, docstatus, modified, letter_head } = frm.doc;
	const label = (docstatus === 0 ? "مسودة · " : "") + labels[doctype];
	const title = label + " · " + name;
	const request = new AbortController();
	let file;
	const dialog = new frappe.ui.Dialog({
		title: "مشاركة المستند",
		fields: [
			{
				fieldtype: "Small Text",
				fieldname: "message",
				label: "رسالة واتساب",
				default: "السلام عليكم، إليكم " + label + " رقم " + name + ".",
			},
			{ fieldtype: "HTML", fieldname: "actions" },
		],
		onhide() {
			request.abort();
			file = null;
		},
	});
	const root = dialog.fields_dict.actions.$wrapper;
	$("<p>").text(title).appendTo(root);
	$('<p class="text-muted">')
		.text(
			"راجع المستند والمستلم قبل الإرسال. يفتح واتساب النص فقط. لإرفاق الملف نزّله وأضفه يدويًا أو استخدم مشاركة الملف إذا توفرت."
		)
		.appendTo(root);
	const status = $('<p role="status">').appendTo(root);
	const actions = $('<div class="d-flex flex-wrap">').appendTo(root);

	function action(text, run, variant = "btn-default") {
		return $('<button type="button" class="btn mb-2 ml-2">')
			.addClass(variant)
			.text(text)
			.on("click", () => {
				if (request.signal.aborted) return;
				if (
					!printable(frm) ||
					frm.is_dirty() ||
					frm.doc.name !== name ||
					frm.doc.modified !== modified ||
					frm.doc.docstatus !== docstatus
				) {
					dialog.hide();
					frappe.msgprint("تغيّر المستند. راجعه ثم افتح المشاركة مجددًا.");
					return;
				}
				run();
			})
			.appendTo(actions);
	}

	const prepare = action(
		"تجهيز ملف الطباعة",
		async () => {
			prepare.prop("disabled", true);
			status.text("جارٍ تجهيز الملف…");
			try {
				const params = new URLSearchParams({
					doctype,
					name,
					_lang: "ar",
					print_format: frappe.meta.get_print_formats(doctype)[0],
				});
				if (letter_head) params.set("letterhead", letter_head);
				const response = await fetch(
					"/api/method/frappe.utils.print_format_generator.download_pdf?" + params,
					{
						cache: "no-store",
						redirect: "error",
						signal: request.signal,
					}
				);
				if (!response.ok || !response.headers.get("Content-Type")?.startsWith("application/pdf"))
					throw new Error();
				const blob = await response.blob();
				if ((await blob.slice(0, 5).text()) !== "%PDF-") throw new Error();
				if (request.signal.aborted) return;
				file = new File([blob], title.replace(/[^\p{L}\p{N} _.-]/gu, "-") + ".pdf", {
					type: "application/pdf",
				});
				prepare.hide();
				download.show();
				status.text("الملف جاهز. اختر طريقة المشاركة.");
				if (navigator.share && navigator.canShare?.({ files: [file] })) share.show();
			} catch {
				if (request.signal.aborted) return;
				prepare.prop("disabled", false);
				status.text("تعذّر تجهيز الملف. تحقّق من الاتصال وصلاحية الطباعة ثم أعد المحاولة.");
			}
		},
		"btn-primary"
	);

	// File sharing requires fresh user activation after the asynchronous PDF fetch.
	const share = action(
		"مشاركة الملف",
		async () => {
			try {
				await navigator.share({ files: [file], title });
			} catch (error) {
				if (error.name !== "AbortError")
					status.text("تعذّرت المشاركة المباشرة. نزّل الملف وأرفقه يدويًا.");
			}
		},
		"btn-primary"
	).hide();
	const download = action("تنزيل الملف", () => {
		const url = URL.createObjectURL(file);
		const link = document.createElement("a");
		link.href = url;
		link.download = file.name;
		link.click();
		setTimeout(() => URL.revokeObjectURL(url), 60000);
	}).hide();
	action("فتح واتساب بالنص فقط", () => {
		const message = dialog.get_value("message")?.trim();
		if (!message) return status.text("أدخل الرسالة قبل فتح واتساب.");
		window.open("https://wa.me/?text=" + encodeURIComponent(message), "_blank", "noopener,noreferrer");
	});
	dialog.show();
}
