# License: GNU General Public License v3. See license.txt
from frappe.model.document import Document


class OfflineSalesReceipt(Document):
	"""Private retry record. Keep the original ID even if someone deletes the draft."""
