"""Tick the Urgent check on the seeded "Urgent call" Request Type (V3 ticket 15; owner decision on ticket 13).

Urgency is the type's Urgent check, not its name: the Operations queue's
marking, the Office home's urgent count and the urgent alert all read it.

Run once: by `bench migrate` on a site that already has the app, and by
`after_install` on a new one, after the seed (a fresh install marks every patch
done without running it). Afterwards the desk owns the check: an admin who
unticks it, or ticks it on another type, keeps that, since a migrate never runs
this patch again. Idempotent all the same, and it touches no other type. A site
whose admins deleted or renamed "Urgent call" is left alone.
"""

import frappe

URGENT_CALL = "Urgent call"


def execute(name=URGENT_CALL):
	if frappe.db.exists("Request Type", name):
		frappe.db.set_value("Request Type", name, "urgent", 1)
