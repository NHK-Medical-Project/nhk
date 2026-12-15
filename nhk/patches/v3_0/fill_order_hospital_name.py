"""Fill Hospital Name on the Sales Orders that have none, from their Referrer (V3 ticket 21, the client's item 7).

Hospital Name (`custom_referrer_hospital`) is fetched from the order's Referrer's linked Hospital whenever a draft
is saved, but orders made before the Referrer had a Hospital, or submitted without that save, were left empty
(8,915 of 27,421 orders on nhk-test.local). This copies the Referrer's Hospital onto each of them.

An order that already names a Hospital keeps it: it is what the doctor's Hospital was when the order was made
(1,827 orders on nhk-test.local name another Hospital than their Referrer does today). `modified` is not changed.
Run once by `bench migrate`; running it again changes nothing.
"""

import frappe


def execute():
	frappe.db.sql(
		"""update `tabSales Order` so join `tabReferrer` r on r.name = so.custom_referrer
		set so.custom_referrer_hospital = r.hospital
		where ifnull(so.custom_referrer_hospital, '') = '' and ifnull(r.hospital, '') != ''"""
	)
