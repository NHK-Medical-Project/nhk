# Copyright (c) 2026, NHK and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class RequestType(Document):
	"""A kind of Request a Sales Person raises for Operations (V3 ticket 09).

	A Task with a Request Type is a Request (`nhk.api.sales_person.raise_request`).
	`needs_sales_order`: refused without one of the raiser's own Sales Orders.
	`needs_date`: refused without the patient's preferred date, which becomes the
	Task's expected end date (Pickup).
	`urgent`: marked urgent in the Operations queue and the Office home's count, and
	every NHK Admin with the app who is not a Sales Person is alerted when one is raised (`nhk.api.notify`,
	V3 ticket 15). Seeded on Urgent call (`nhk.patches.v3_0.mark_urgent_call_urgent`).
	"""
