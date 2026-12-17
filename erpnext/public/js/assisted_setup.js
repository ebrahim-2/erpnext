// Setup is handled by the financial adviser before the client starts work.
frappe.provide("frappe.ui");
frappe.ui.assisted_setup = function (wrapper, start) {
	const screen = $(
		'<div class="setup-intro flex flex-col items-center justify-center text-center" lang="ar" dir="rtl"></div>'
	).appendTo(wrapper);

	$('<h2 class="text-ink-gray-9"></h2>').text(__("بانتظار إعداد المنشأة")).appendTo(screen);
	$('<p class="mt-2 mb-0 text-p-lg text-ink-gray-6"></p>')
		.text(__("سيتولى المستشار المالي إعداد حسابات منشأتك ويشرح لك طريقة العمل."))
		.appendTo(screen);

	if (!frappe.user.has_role("System Manager")) return;
	frappe.ui
		.button({
			label: __("إعداد المنشأة للمسؤول المالي"),
			variant: "solid",
			size: "lg",
			css_class: "mt-6",
			onclick: () => {
				screen.remove();
				start();
			},
		})
		.appendTo(screen);
};
