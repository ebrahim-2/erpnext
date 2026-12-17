// Respect a site or another app that already provides its own install experience.
if (!document.querySelector('link[rel~="manifest"]')) {
	const manifest = document.createElement("link");
	manifest.rel = "manifest";
	manifest.href = "/assets/erpnext/erpnext.webmanifest";
	document.head.appendChild(manifest);

	if (!document.querySelector('link[rel~="apple-touch-icon"]')) {
		const icon = document.createElement("link");
		icon.rel = "apple-touch-icon";
		icon.href = "/assets/erpnext/images/erpnext-logo-192.png";
		document.head.appendChild(icon);
	}
}
