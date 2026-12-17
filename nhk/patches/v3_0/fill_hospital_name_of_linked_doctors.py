"""Fill Hospital Name on the orders of the doctors `link_referrer_hospital` has just linked (V3 ticket 26, the
owner, 17 Dec).

Those doctors had no Hospital when ticket 21's `fill_order_hospital_name` ran, so their orders were left without a
Hospital Name (78 orders of 20 doctors on nhk-test.local: 62 submitted, 16 cancelled). This runs right after the
link patch and fills them the same way: every order, of any docstatus, with an empty Hospital Name whose Referrer
now has a Hospital gets that Hospital. It does not depend on the link patch having run in the same migrate, so a
site where the doctors are already linked is filled too.

An order that already names a Hospital keeps it. Only that column is written: no hooks run and `modified` is kept.
It prints how many orders it filled. Running it again fills nothing.
"""

from nhk.patches.v3_0.fill_order_hospital_name import fill


def execute():
	print("Hospital Name filled on %d Sales Orders" % len(fill()))
