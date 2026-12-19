// Use a native, user-initiated capture. The image never enters the form,
// network, service worker, drafts or backups.
export function attachScanner(field) {
	if (
		!globalThis.isSecureContext ||
		typeof globalThis.BarcodeDetector !== "function" ||
		typeof globalThis.createImageBitmap !== "function"
	)
		return;
	let detector;
	try {
		detector = new globalThis.BarcodeDetector();
	} catch {
		return;
	}
	const picker = document.createElement("input");
	picker.type = "file";
	picker.accept = "image/*";
	picker.setAttribute("capture", "environment");
	const scan = document.createElement("button");
	scan.type = "button";
	scan.textContent = "مسح الباركود بالكاميرا";
	const status = document.createElement("small");
	status.setAttribute("role", "status");
	field.parentElement.after(scan, status);
	scan.onclick = () => {
		status.textContent = "";
		picker.value = "";
		picker.click();
	};
	field.addEventListener("input", () => (status.textContent = ""));
	picker.onchange = async () => {
		const file = picker.files[0];
		if (!file) return;
		const previous = field.value;
		scan.disabled = true;
		let image;
		try {
			if (!file.type.startsWith("image/") || file.size > 20 * 1024 * 1024) throw new RangeError();
			image = await createImageBitmap(file);
			const codes = await detector.detect(image);
			const value = codes[0]?.rawValue;
			if (
				codes.length !== 1 ||
				typeof value !== "string" ||
				!value.trim() ||
				value.length > field.maxLength ||
				/[\x00-\x1f\x7f]/.test(value)
			)
				throw new RangeError();
			if (
				!field.isConnected ||
				field.disabled ||
				field.value !== previous ||
				!field.getClientRects().length
			)
				return;
			field.value = value.trim();
			field.dispatchEvent(new Event("input", { bubbles: true }));
			field.dispatchEvent(new Event("change", { bubbles: true }));
		} catch {
			status.textContent = "تعذّرت قراءة الباركود. صوّر رمزًا واحدًا بوضوح أو أدخله يدويًا.";
		} finally {
			image?.close();
			picker.value = "";
			scan.disabled = false;
		}
	};
}
