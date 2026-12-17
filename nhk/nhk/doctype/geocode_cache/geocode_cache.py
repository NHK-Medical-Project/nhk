# Copyright (c) 2026, vishnu and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class GeocodeCache(Document):
	"""One place looked up on OpenStreetMap Nominatim, found or not, so it is never looked up again.

	Written only by `nhk.api.planner` (the Technician Planner map). The name is `nhk.api.planner.cache_key`
	of the query text."""
