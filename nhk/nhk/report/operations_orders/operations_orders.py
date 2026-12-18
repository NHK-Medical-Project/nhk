"""Operations Orders: the Sales Orders behind one counter of the Operations workspace (V3 ticket 21).

The rows are `nhk.api.operations_desk.orders` for the stage asked, so they are exactly what the counter
counted; From Date and To Date are the counter's order dates (V3 ticket 36). The columns put Referral ID,
Doctor Name and Hospital Name next to the order, which the Sales Order list (its columns are the site's List
View Settings, shared by everyone) does not.
"""

from frappe import _

from nhk.api import operations_desk


def execute(filters=None):
	filters = filters or {}
	rows = operations_desk.orders(
		filters.get("stage") or operations_desk.STAGES[0].key,
		referrer=filters.get("referrer"),
		doctor_name=filters.get("doctor_name"),
		hospital=filters.get("hospital"),
		from_date=filters.get("from_date"),
		to_date=filters.get("to_date"),
	)
	return columns(), rows


def columns():
	return [
		{"fieldname": "name", "label": _("Sales Order"), "fieldtype": "Link", "options": "Sales Order", "width": 170},
		{"fieldname": "customer_name", "label": _("Customer Name"), "fieldtype": "Data", "width": 180},
		{"fieldname": "customer_mobile_no", "label": _("Mobile"), "fieldtype": "Data", "width": 120},
		{"fieldname": "status", "label": _("Status"), "fieldtype": "Data", "width": 140},
		{"fieldname": "order_type", "label": _("Order Type"), "fieldtype": "Data", "width": 90},
		{"fieldname": "end_date", "label": _("End Date"), "fieldtype": "Date", "width": 100},
		{"fieldname": "payment_status", "label": _("Payment Status"), "fieldtype": "Data", "width": 110},
		{"fieldname": "custom_referrer", "label": _("Referral ID"), "fieldtype": "Link", "options": "Referrer",
			"width": 110},
		{"fieldname": "custom_referrer_name", "label": _("Doctor Name"), "fieldtype": "Data", "width": 180},
		{"fieldname": "custom_referrer_hospital", "label": _("Hospital Name"), "fieldtype": "Link",
			"options": "Hospital", "width": 200},
	]
