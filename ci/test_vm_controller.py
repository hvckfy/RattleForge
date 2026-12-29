import sqlite3
import unittest

from vm_controller import reconcile


class FakePVE:
    def __init__(self):
        self.pid = 0
        self.actions = []
        self.ready = True

    def status(self):
        return self.pid

    def started(self, upid):
        return self.ready

    def power(self, action):
        self.actions.append(action)
        self.pid = 123 if action == "start" else 0
        return "UPID:example"


class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE rf_live_leases(runner_id);
        CREATE TABLE rf_ci_jobs(run);
        CREATE TABLE rf_run_state(id,repo_id,label,target,status);
        CREATE TABLE rf_targets(id,project,label,scope,paused);
        INSERT INTO rf_ci_jobs VALUES(9);
        INSERT INTO rf_run_state VALUES(9,1,'windows',NULL,'queued');
        INSERT INTO rf_targets VALUES(42,1,'windows',1,0);
        """)
        self.cfg = dict(runner=42, project=1, label="windows", idle_seconds=60, startup_seconds=180)
        self.api = FakePVE()
        self.state = {}

    def tick(self, now):
        reconcile(self.db, self.state, self.cfg, self.api, now)

    def test_external_vm_and_other_runners(self):
        self.api.pid = 700
        self.tick(10)
        self.api.pid = 0
        for sql in ("UPDATE rf_targets SET scope=0", "UPDATE rf_targets SET scope=1,paused=1",
                    "UPDATE rf_run_state SET target=19", "UPDATE rf_targets SET paused=0"):
            self.db.execute(sql)
            self.tick(100)
        self.assertEqual(self.api.actions, [])

    def test_shutdown_after_failure_and_restart(self):
        self.tick(0)
        self.api.ready = None
        self.tick(1)
        self.api.ready = True
        self.tick(3)
        self.db.execute("INSERT INTO rf_live_leases VALUES(42)")
        self.tick(1000)
        self.assertEqual(self.api.actions, ["start"])
        self.db.execute("UPDATE rf_run_state SET status='failed'")
        self.db.execute("DELETE FROM rf_live_leases")
        self.state = self.state.copy()
        self.tick(1020)
        self.assertEqual(self.api.actions, ["start"])
        self.tick(1060)
        self.assertEqual(self.api.actions, ["start", "shutdown"])
        self.tick(1180)
        self.assertEqual(self.state, {})

    def test_cancelled_and_external_restart(self):
        self.tick(10)
        self.tick(20)
        self.db.execute("UPDATE rf_run_state SET status='cancelled'")
        self.api.pid = 999
        self.tick(120)
        self.assertEqual(self.api.actions, ["start"])

    def test_guest_without_runner_does_not_loop_forever(self):
        self.tick(0)
        self.tick(1)
        self.tick(182)
        self.tick(300)
        self.tick(500)
        self.assertEqual(self.api.actions, ["start", "shutdown"])

    def test_new_run_while_previous_guest_shuts_down(self):
        self.tick(0)
        self.tick(1)
        self.db.execute("UPDATE rf_run_state SET status='failed'")
        self.tick(100)
        self.db.execute("INSERT INTO rf_run_state VALUES(10,1,'windows',NULL,'queued')")
        self.db.execute("INSERT INTO rf_ci_jobs VALUES(10)")
        self.tick(110)
        self.tick(120)
        self.assertEqual(self.api.actions, ["start", "shutdown", "start"])
