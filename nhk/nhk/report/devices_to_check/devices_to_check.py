"""Devices to Check: every device whose status disagrees with its orders and visits.

For the office to work through each day. The rows are `nhk.api.device_check.findings` for
every device, so each one shows the same problem and the same fix on its Item's Device
Check, which is where it is put right.
"""

from frappe import _

from nhk.api import device_check


def execute(filters=None):
	return columns(), device_check.devices_to_check()


def columns():
	return [
		{"fieldname": "item_code", "label": _("Device"), "fieldtype": "Link", "options": "Item", "width": 190},
		{"fieldname": "item_name", "label": _("Device Name"), "fieldtype": "Data", "width": 180},
		{"fieldname": "status", "label": _("Device Status"), "fieldtype": "Data", "width": 110},
		{"fieldname": "problem", "label": _("What is wrong"), "fieldtype": "Data", "width": 480},
		{"fieldname": "fix", "label": _("Fix in Device Check"), "fieldtype": "Data", "width": 210},
		{"fieldname": "sales_order", "label": _("Sales Order"), "fieldtype": "Link", "options": "Sales Order",
			"width": 170},
		{"fieldname": "visit", "label": _("Visit"), "fieldtype": "Link", "options": "Technician Visit Entry",
			"width": 150},
	]
