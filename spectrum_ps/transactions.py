"""Run a request's database work so that several of them at the same moment do not fail each other.

Frappe requests run at REPEATABLE READ: they see the database as it was at their first read. Since
MariaDB 11.6.2 (`innodb_snapshot_isolation`), locking a row that another request changed after that
moment fails with error 1020, "Record has changed since last read". Every new numbered document locks
its row in `tabSeries`, so of several requests creating one at the same moment, only the first succeeds.
"""

from collections.abc import Callable

import frappe

from spectrum_ps.logger import get_logger

DEADLOCK_ATTEMPTS = 3

logger = get_logger()


def run_one_at_a_time(doctype: str, func: Callable, *args, **kwargs):
	"""Call `func` in a new transaction, after other calls for the same `doctype` have finished.

	The turn lasts until the request commits or rolls back, so `func` sees everything that earlier calls
	created. If the database still picks this transaction to end a deadlock with an unrelated request, all
	of it is undone and `func` is called again. `func` must not commit, and must be safe to call again
	after a rollback (background jobs need `enqueue_after_commit`).

	Must come before the request writes anything. If the caller has already written something, its
	transaction can not be replaced: `func` then simply runs inside it, without a turn or a retry.
	"""
	if frappe.db.transaction_writes:
		return func(*args, **kwargs)

	messages_before = len(frappe.local.message_log)
	for attempt in range(1, DEADLOCK_ATTEMPTS + 1):
		try:
			_begin_read_committed()
			# Any row that always exists will do as the lock; nothing else locks this one in normal use
			frappe.db.get_value("DocType", doctype, "name", for_update=True)
			return func(*args, **kwargs)
		except frappe.QueryDeadlockError:
			if attempt == DEADLOCK_ATTEMPTS:
				raise
			logger.warning("Deadlock in attempt %s of `%s`; trying again", attempt, func.__name__)
			del frappe.local.message_log[messages_before:]


def _begin_read_committed():
	"""Replace the current transaction, which has no writes, by a new one at READ COMMITTED.

	There, each query sees what other requests have committed so far. Only this one transaction is
	affected: the session's own level applies again from the next one.
	"""
	if frappe.db.db_type != "mariadb":
		frappe.db.rollback()
		return

	previous = frappe.db.sql("SELECT @@SESSION.tx_isolation")[0][0].replace("-", " ")
	frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
	try:
		frappe.db.rollback()  # also begins the next transaction
	finally:
		frappe.db.sql(f"SET SESSION TRANSACTION ISOLATION LEVEL {previous}")  # nosemgrep
