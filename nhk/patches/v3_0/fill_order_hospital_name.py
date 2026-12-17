"""Fill Hospital Name on the Sales Orders that have none, from their Referrer (V3 ticket 21, the client's item 7).

Hospital Name (`custom_referrer_hospital`) is fetched from the order's Referrer's linked Hospital whenever a draft
is saved, but orders made before the Referrer had a Hospital, or submitted without that save, were left empty
(8,915 of 27,421 orders on nhk-test.local). This copies the Referrer's Hospital onto each of them.

An order that already names a Hospital keeps it: it is what the doctor's Hospital was when the order was made
(1,827 orders on nhk-test.local name another Hospital than their Referrer does today). `modified` is not changed.
Run once by `bench migrate`; running it again changes nothing.
"""

import frappe

#: A Sales Order `so` joined to its Referrer `r`.
ORDERS_AND_REFERRERS = "`tabSales Order` so join `tabReferrer` r on r.name = so.custom_referrer"
#: The order has no Hospital Name and its Referrer has a Hospital.
EMPTY_BUT_REFERRER_HAS_ONE = "ifnull(so.custom_referrer_hospital, '') = '' and ifnull(r.hospital, '') != ''"


def fill():
	"""Copy the Referrer's Hospital onto every order, of any docstatus, that has no Hospital Name while its Referrer
	has a Hospital. Only that column is written: no hooks run and `modified` is kept. Returns the orders filled."""
	names = frappe.db.sql_list(
		"select so.name from %s where %s" % (ORDERS_AND_REFERRERS, EMPTY_BUT_REFERRER_HAS_ONE)
	)
	if names:
		frappe.db.sql(
			"update %s set so.custom_referrer_hospital = r.hospital where %s"
			% (ORDERS_AND_REFERRERS, EMPTY_BUT_REFERRER_HAS_ONE)
		)
	return names


def execute():
	fill()
