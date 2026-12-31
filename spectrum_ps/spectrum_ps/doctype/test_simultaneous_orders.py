from unittest.mock import patch

import frappe
from frappe.model.naming import getseries
from frappe.tests import IntegrationTestCase

from spectrum_ps import api
from spectrum_ps.transactions import DEADLOCK_ATTEMPTS, run_one_at_a_time

SERIES = "TEST-SIMULTANEOUS-ORDERS-"


class TestSimultaneousOrders(IntegrationTestCase):
	def setUp(self):
		# Opening the second connection leaves it selected, so do that inside `primary_connection`
		with self.primary_connection(), self.secondary_connection():
			frappe.db.rollback()
		frappe.db.rollback()  # a new request has no writes yet

	def tearDown(self):
		self._rollback_connections()
		frappe.db.delete("Series", {"name": SERIES})
		frappe.db.commit()  # the series row was committed, so its removal must be too; nosemgrep

	def test_number_taken_by_another_request_after_this_one_started(self):
		with self.secondary_connection():
			getseries(SERIES, 5)
			frappe.db.commit()  # the other request finishes; nosemgrep

		with self.primary_connection():
			# The request reads something, then another one takes the next number and finishes
			frappe.db.sql("SELECT `current` FROM `tabSeries` WHERE `name` = %s", (SERIES,))
			with self.secondary_connection():
				getseries(SERIES, 5)
				frappe.db.commit()  # the other request finishes; nosemgrep

			self.assertEqual(run_one_at_a_time("Sales Order", getseries, SERIES, 5), "00003")

	def test_waits_for_the_order_before_it(self):
		with self.secondary_connection():
			frappe.db.rollback()
			run_one_at_a_time("Sales Order", lambda: None)

		try:
			with self.primary_connection():
				previous = frappe.db.sql("SELECT @@SESSION.innodb_lock_wait_timeout")[0][0]
				frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 1")
				try:
					with self.assertRaises(frappe.QueryTimeoutError):
						run_one_at_a_time("Sales Order", self.fail)
				finally:
					frappe.db.sql(f"SET SESSION innodb_lock_wait_timeout = {int(previous)}")
		finally:
			with self.secondary_connection():
				frappe.db.rollback()

		self.assertEqual(run_one_at_a_time("Sales Order", lambda: "next"), "next")

	def test_isolation_level_is_for_this_transaction_only(self):
		before = frappe.db.sql("SELECT @@SESSION.tx_isolation")[0][0]
		run_one_at_a_time("Sales Order", lambda: None)
		self.assertEqual(frappe.db.sql("SELECT @@SESSION.tx_isolation")[0][0], before)

	def test_deadlock_is_undone_and_tried_again(self):
		calls = []

		def create():
			calls.append(getseries(SERIES, 5))
			if len(calls) == 1:
				raise frappe.QueryDeadlockError
			return calls[-1]

		# The first attempt's number was rolled back, so the second one gets it again
		self.assertEqual(run_one_at_a_time("Sales Order", create), "00001")
		self.assertEqual(calls, ["00001", "00001"])

	def test_gives_up_when_deadlocks_continue(self):
		calls = []

		def create():
			calls.append(1)
			raise frappe.QueryDeadlockError

		self.assertRaises(frappe.QueryDeadlockError, run_one_at_a_time, "Sales Order", create)
		self.assertEqual(len(calls), DEADLOCK_ATTEMPTS)

	def test_keeps_what_the_caller_already_wrote(self):
		getseries(SERIES, 5)
		self.assertEqual(run_one_at_a_time("Sales Order", getseries, SERIES, 5), "00002")

	def test_create_sales_order_takes_a_turn(self):
		order = {"order_type": "Sales", "items": [{"item_code": "SRV-GENERAL-QUOTE", "qty": 1}]}
		with patch.object(api, "run_one_at_a_time", return_value={"name": "SO-1"}) as run:
			self.assertEqual(api.create_sales_order(customer="C-1", order=order), {"name": "SO-1"})

		self.assertEqual(run.call_args.args, ("Sales Order", api._create_sales_order))
		self.assertEqual(run.call_args.kwargs["customer"], "C-1")
		self.assertEqual(run.call_args.kwargs["order"], order)
