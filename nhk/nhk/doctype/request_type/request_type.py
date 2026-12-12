# Copyright (c) 2026, NHK and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class RequestType(Document):
	"""A kind of Request a Sales Person raises for Operations (V3 ticket 09).

	A Task with a Request Type is a Request (`nhk.api.sales_person.raise_request`).
	`needs_sales_order`: refused without one of the raiser's own Sales Orders.
	`needs_date`: refused without the patient's preferred date, which becomes the
	Task's expected end date (Pickup).
	"""
