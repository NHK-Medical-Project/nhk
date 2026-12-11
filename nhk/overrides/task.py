"""Task, with ERPNext's Overdue marking kept off Requests and Reminders (owner, 2026-12-11; V3 tickets 10, 11).

ERPNext's daily job `erpnext.projects.doctype.task.task.set_tasks_as_overdue`
calls `update_status` on every Task that is not Completed or Cancelled, and that
sets Overdue on any whose Expected End Date has passed. On a Request (a Task with
a Request Type, `nhk.api.sales_person`) that would undo the queue: a taken
Request would lose Working, and a Pickup whose preferred date has passed would
stop being Open. On a Sales Person's private Reminder it would undo what they
set: one they had started would lose In Progress. So `update_status` does
nothing on either; on every other Task it is ERPNext's unchanged. ERPNext is not
edited and the job still runs.
"""

from erpnext.projects.doctype.task.task import Task

from nhk.api.sales_person import PRIVATE, REQUEST_TYPE_FIELD


class NHKTask(Task):
	def update_status(self):
		if self.get(REQUEST_TYPE_FIELD) or self.get(PRIVATE):
			return
		return super().update_status()
