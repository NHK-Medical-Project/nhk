"""Link each doctor's Hospital from the hospital they typed, where it names exactly one Hospital (V3 ticket 26, the
owner, 17 Dec).

A doctor (Referrer) has a linked `hospital` and an older free-text `hospital_name`. Only the linked one is used now,
and the free text is hidden in the desk. For every doctor with no linked Hospital and some free text, this links the
Hospital whose name equals that text once both are normalised (`normalise`): case, spaces and trailing punctuation
aside, nothing else. No fuzzy guessing: when no Hospital matches, or more than one does, the doctor is left
without one. The free text itself is kept. `modified` is not changed.

It writes no Sales Order itself. The next patch, `fill_hospital_name_of_linked_doctors`, fills Hospital Name on
every order left empty whose doctor has a Hospital: those of the doctors it links, and any other.

It prints the counts (matched, ambiguous, unmatched) and writes every doctor left without a Hospital, with the
reason and, when ambiguous, the Hospitals it could be, to the site's private folder (`unmatched_csv_path`), for
the owner. Run once by `bench migrate`; running it again links nothing more and rewrites the list.
"""

import csv
import os
import string

import frappe
from frappe.utils import cstr

CSV_COLUMNS = ("doctor", "doctor_name", "typed_hospital", "reason", "candidates")
#: Stripped from the end of a name, with spaces: "Apollo." and "Apollo ," read as "Apollo".
TRAILING = string.punctuation + string.whitespace


def normalise(text):
	"""`text` lower-cased, trimmed, its runs of spaces made one, and its trailing punctuation dropped."""
	return " ".join(cstr(text).split()).casefold().rstrip(TRAILING)


def unmatched_csv_path():
	return os.path.abspath(frappe.get_site_path("private", "unmatched-referrer-hospitals.csv"))


def link_hospitals(csv_path):
	"""Link what can be linked and write the rest to `csv_path`. Returns {"matched", "ambiguous", "unmatched"}:
	Referrer names. Typed text that is only punctuation matches nothing, so it counts as unmatched."""
	hospitals = {}
	for name in frappe.get_all("Hospital", pluck="name"):
		hospitals.setdefault(normalise(name), []).append(name)

	result = {"matched": [], "ambiguous": [], "unmatched": []}
	rows = []
	for doctor in frappe.db.sql(
		"""select name, doctor_name, hospital_name from `tabReferrer`
		where ifnull(hospital, '') = '' and ifnull(hospital_name, '') != '' order by name""",
		as_dict=True,
	):
		key = normalise(doctor.hospital_name)
		candidates = sorted(hospitals.get(key, [])) if key else []
		if len(candidates) == 1:
			frappe.db.set_value("Referrer", doctor.name, "hospital", candidates[0], update_modified=False)
			result["matched"].append(doctor.name)
			continue
		bucket, reason = ("ambiguous", "more than one match") if candidates else ("unmatched", "no match")
		result[bucket].append(doctor.name)
		rows.append({"doctor": doctor.name, "doctor_name": doctor.doctor_name,
			"typed_hospital": doctor.hospital_name, "reason": reason, "candidates": " | ".join(candidates)})

	with open(csv_path, "w", newline="") as f:
		writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
		writer.writeheader()
		writer.writerows(rows)
	return result


def execute():
	path = unmatched_csv_path()
	result = link_hospitals(path)
	print(
		"Referrer hospitals: %d matched, %d ambiguous, %d unmatched; the unmatched list is in %s"
		% (len(result["matched"]), len(result["ambiguous"]), len(result["unmatched"]), path)
	)
