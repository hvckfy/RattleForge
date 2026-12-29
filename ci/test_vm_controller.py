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



class ManagedPowerTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.targets = Path(folder.name) / "inventory"
        self.targets.write_text("42 pve2 120\n# second registration\n21 pve2 124\n")
        self.base = dict(host="pve.test", runner=42)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE rf_live_leases(runner_id);
        CREATE TABLE rf_ci_jobs(run);
        CREATE TABLE rf_release_jobs(run,target);
        CREATE TABLE rf_deploy_guard(run,until_epoch);
        CREATE TABLE rf_standalone_runs(run);
        CREATE TABLE rf_run_state(id,repo_id,label,target,status);
        CREATE TABLE rf_targets(id,project,label,scope,paused);
        CREATE TABLE rf_runner_power(runner,node,vmid,startup,idle,revision,enabled);
        CREATE TABLE rf_authorized_runners(id);
        INSERT INTO rf_runner_power VALUES(42,'pve2',120,180,60,1,1);
        INSERT INTO rf_ci_jobs VALUES(9);
        INSERT INTO rf_run_state VALUES(9,1,'windows',NULL,'queued');
        INSERT INTO rf_targets VALUES(42,1,'windows',-17,0);
        INSERT INTO rf_authorized_runners VALUES(42);
        """)
        self.api = FakePVE()
        self.state = {}

    def tick(self, now=0):
        from vm_controller import reconcile_managed
        reconcile_managed(self.db, self.state, self.base, self.targets, now, lambda cfg: self.api)

    def test_idle_lease_and_cancel(self):
        self.tick()
        self.tick(10)
        self.db.execute("INSERT INTO rf_live_leases VALUES(42)")
        self.tick(500)
        self.db.execute("DELETE FROM rf_live_leases")
        self.db.execute("UPDATE rf_run_state SET status='cancelled'")
        self.tick(550)
        self.assertEqual(self.api.actions, ["start"])
        self.tick(560)
        self.assertEqual(self.api.actions, ["start", "shutdown"])

    def test_expired_deploy_or_release_on_another_runner(self):
        self.db.execute("INSERT INTO rf_deploy_guard VALUES(9,0)")
        self.tick()
        self.db.execute("DELETE FROM rf_deploy_guard")
        self.db.execute("INSERT INTO rf_release_jobs VALUES(9,21)")
        self.tick()
        self.assertEqual(self.api.actions, [])
        self.db.execute("UPDATE rf_release_jobs SET target=42")
        self.tick()
        self.assertEqual(self.api.actions, ["start"])

    def test_disabled_paused_global_and_manual_runs(self):
        self.db.execute("DELETE FROM rf_ci_jobs")
        self.db.execute("UPDATE rf_targets SET scope=0")
        self.tick()
        self.db.execute("INSERT INTO rf_standalone_runs VALUES(9)")
        self.db.execute("UPDATE rf_runner_power SET enabled=0")
        self.tick()
        self.db.execute("UPDATE rf_runner_power SET enabled=1")
        self.db.execute("UPDATE rf_targets SET paused=1")
        self.tick()
        self.assertEqual(self.api.actions, [])
        self.db.execute("UPDATE rf_targets SET paused=0")
        self.tick()
        self.tick(10)
        self.db.execute("UPDATE rf_runner_power SET enabled=0")
        self.tick(600)
        self.assertEqual(self.api.actions, ["start"])
        self.assertFalse(self.state)

    def test_refuse_unlisted_invalid_or_revoked(self):
        self.db.execute("UPDATE rf_runner_power SET vmid=124")
        self.tick()
        self.targets.write_text("42 pve2 124\n42 pve3 124")
        with self.assertRaises(ValueError):
            self.tick()
        self.targets.write_text("42 pve2 124")
        self.db.execute("DELETE FROM rf_authorized_runners")
        self.tick()
        self.assertEqual(self.api.actions, [])

    def test_disablement_during_start_or_shutdown(self):
        def revoke():
            self.db.execute("UPDATE rf_runner_power SET enabled=0")
            return self.api.pid

        status = self.api.status
        self.api.status = revoke
        self.tick()
        self.assertEqual(self.api.actions, [])
        self.api.status = status
        self.db.execute("UPDATE rf_runner_power SET enabled=1")
        self.tick()
        self.tick(10)
        self.api.status = revoke
        self.tick(200)
        self.assertEqual(self.api.actions, ["start"])

    def test_external_vm_and_only_operator_config_sets_endpoint(self):
        import json
        from vm_controller import config
        self.api.pid = 42
        self.tick()
        self.tick(200)
        self.assertEqual(self.api.actions, [])
        path = self.targets.parent / "config"
        cfg = dict(self.base, token_file="/etc/pve-test")
        path.write_text(json.dumps(cfg))
        path.chmod(0o600)
        self.assertEqual(config(path, True)["port"], 8006)
        path.write_text(json.dumps(dict(cfg, vmid=120)))
        with self.assertRaises(ValueError):
            config(path, True)
