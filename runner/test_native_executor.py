"""Portable policy checks and real Git/shell integration in temporary directories."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import native_executor as native
import rattleforge_runner as runner


TOKEN = "fat1_" + "q" * 32
BASE = dict(origin="https://forge.example", project="team/project", login="reader", token=TOKEN,
            refs=["refs/heads/main"], label="native", executor="shell", inputs=["REGION", "DEPLOY"],
            network=True, memory=4096, cpu=14400, cpus=4, disk=1024, timeout=14400)
JOB = dict(id=19, attempt=1, owner="team", name="project", branch="main",
           oid="e" * 40, label="native", env={"REGION": "local"}, secrets={})
SCRIPT = dict(run="echo test", tag=False, historical=False, inputs={"OS": "demo"},
              timeout=7200, memory=1024, cpu=600)


class Client:
    def __init__(self, job):
        self.job = job
        self.log = bytearray()
        self.calls = []

    def post(self, operation, params=None, body=b""):
        self.calls.append((operation, params))
        if operation == "claim":
            return self.job
        if operation == "log":
            assert params["offset"] == len(self.log)
            self.log.extend(body)


class ProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.config = dict(BASE, work_root=str(self.root))

    def test_scoped_profile(self):
        path = self.root / "slot.json"
        path.write_text(json.dumps(self.config))
        path.chmod(0o600)
        with patch.object(native.os, "geteuid", return_value=self.root.stat().st_uid, create=True):
            if os.name == "nt" or os.geteuid() != 0:
                self.assertEqual(native.read_profile(path, BASE["origin"], lambda _: None), self.config)
            with self.assertRaises(native.Rejected):
                native.read_profile(path, "https://other.example", lambda _: None)
            if os.name != "nt":
                path.chmod(0o644)
                with self.assertRaises(native.Rejected):
                    native.read_profile(path, BASE["origin"], lambda _: None)

    def test_label_project_inputs_ref_image_and_ceilings(self):
        job = dict(JOB, pipeline=json.dumps(SCRIPT))
        spec, ref = native.policy(self.config, job, 7200)
        self.assertEqual(ref, "refs/heads/main")
        self.assertEqual(spec["timeout"], 7200)
        self.assertEqual(spec["disk"], 1024)
        for diff in (dict(branch="other"), dict(name="other"), dict(owner="other"),
                     dict(label="other"), dict(env={"UNDECLARED": "x"})):
            with self.assertRaises(native.Rejected):
                native.policy(self.config, dict(job, **diff), 7200)
        for diff in (dict(historical=True), dict(tag=True), dict(timeout=7201), dict(memory=8192),
                     dict(cpu=20000), dict(cpus=8), dict(disk=2048), dict(image="example"),
                     dict(network=False), dict(privileged=True), dict(downloads=[False])):
            with self.assertRaises(native.Rejected):
                native.policy(self.config, dict(JOB, pipeline=json.dumps(dict(SCRIPT, **diff))), 7200)
        self.assertEqual(native.policy(dict(BASE, refs=["refs/tags/main"]),
                                       dict(JOB, pipeline=json.dumps(dict(SCRIPT, tag=True))), 7200)[1],
                         "refs/tags/main")

    def test_docker_policy(self):
        image = "registry.lan/team/builder:1"
        profile = dict(self.config, executor="docker", images=["debian:bookworm-slim", image], network=False)
        job = dict(JOB, pipeline=json.dumps(SCRIPT))
        self.assertEqual(native.policy(profile, job, 7200)[0]["image"], profile["images"][0])
        job = dict(JOB, pipeline=json.dumps(dict(SCRIPT, image=image)))
        spec, _ = native.policy(profile, job, 7200)
        with patch.object(native.os, "geteuid", return_value=101, create=True), \
                patch.object(native.os, "getegid", return_value=202, create=True):
            cmd = native.docker_command("docker", "slot", spec, self.root,
                                        {"RF_INPUT_REGION": "private-value"}, {})
        for expected in [image, "--pull=never", "101:202", "none", "--cap-drop=ALL",
                         "1024m", "cpu=600:600", "RF_INPUT_REGION", SCRIPT["run"]]:
            self.assertIn(expected, cmd)
        self.assertNotIn(TOKEN, str(cmd))
        self.assertNotIn("private-value", str(cmd))
        self.assertNotIn("docker.sock", str(cmd))
        for diff in (dict(image="unapproved"), dict(network=True)):
            with self.assertRaises(native.Rejected):
                native.policy(profile, dict(job, pipeline=json.dumps(dict(SCRIPT, **diff))), 7200)

    def test_volumes_and_workspace_budget(self):
        config = dict(self.config, volumes=["CARGO"])
        a = native.persistent(config, "refs/heads/main")["CARGO"]
        b = native.persistent(dict(config, project="other/repo"), "refs/heads/main")["CARGO"]
        self.assertNotEqual(a, b)
        self.assertNotEqual(a, native.persistent(config, "refs/tags/main")["CARGO"])
        self.assertEqual(native.persistent(config, "refs/heads/main")["CARGO"], a)
        (a / "test").write_bytes(b"0123456789")
        with self.assertRaisesRegex(native.Rejected, "disk"):
            native.workspace_bytes(self.root, 9)
        self.assertEqual(native.workspace_bytes(self.root, 10), 10)

    def test_multiple_protected_inputs_never_logged(self):
        job = dict(JOB, env={}, secrets={"REGION": "private1", "DEPLOY": "private2"})
        client = Client(job)
        with patch.object(native, "checkout"), patch.object(native, "run") as call:
            self.assertTrue(runner.once(client, self.config, 15, allow_secrets=True))
            self.assertEqual(call.call_args.args[2]["RF_INPUT_DEPLOY"], "private2")
        self.assertFalse(client.log)
        self.assertEqual(client.calls[0], ("claim", {"protected": 1, "multi": 1}))

    def test_stale_commit_refused_before_checkout(self):
        with patch.object(native, "run", return_value=b"0" * 40 + b"\n") as call:
            with self.assertRaisesRegex(native.Rejected, "Ref moved"):
                native.checkout(BASE, JOB, "refs/heads/main", self.root,
                                native.environment(BASE, self.root), None, 100)
            self.assertEqual(call.call_count, 3)
            for i, record in enumerate(call.call_args_list):
                self.assertEqual("GIT_CONFIG_VALUE_0" in record.args[2], i == 1)
                self.assertNotIn(TOKEN, str(record.args[0]))
                self.assertNotIn("checkout", record.args[0])

    def test_checkout_and_shell(self):
        # Substitute the test transport only, keeping the real fetch, pinned
        # commit check, checkout, process monitor, slot, and logging code.
        upstream = self.root / "source"
        upstream.mkdir()

        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Tests", "-c", "user.email=t@example.org",
                                             "-c", "commit.gpgSign=false", "-c", "core.hooksPath=" + os.devnull,
                                             *args], cwd=upstream)

        git("init", "--quiet", "--template=", "-b", "main")
        (upstream / "source.txt").write_text("current")
        git("add", "source.txt")
        git("commit", "-qm", "fixture")
        oid = git("rev-parse", "HEAD").decode().strip()
        command = ("if ($env:RF_INPUT_REGION -ne 'local') {exit 1}; Get-Content source.txt; "
                   "Write-Output $env:RF_PARAM_OS" if native.WINDOWS else
                   'test "$RF_INPUT_REGION" = local; cat source.txt; echo "$RF_PARAM_OS"')
        job = dict(JOB, oid=oid, pipeline=json.dumps(dict(SCRIPT, run=command)))
        client = Client(job)
        run = native.run

        def local(argv, cwd, env, *args, **kwargs):
            if "fetch" in argv:
                self.assertIn("GIT_CONFIG_VALUE_0", env)
                env = dict(env, GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_COUNT="0")
                argv = [*argv[:-2], upstream.as_uri(), argv[-1]]
            else:
                self.assertNotIn("GIT_CONFIG_VALUE_0", env)
            return run(argv, cwd, env, *args, **kwargs)

        with patch.object(native, "run", side_effect=local):
            self.assertTrue(runner.once(client, self.config, 7200, pipelines=True), bytes(client.log))
        self.assertIn(b"current", client.log)
        self.assertIn(b"demo", client.log)
        self.assertFalse(list(self.root.glob("rf-slot-*")))

    @unittest.skipUnless(sys.platform == "linux" and os.environ.get("RF_TEST_DOCKER") == "1",
                         "Requires an opted-in, dedicated Linux Docker worker")
    def test_linux_docker_live(self):
        image = "debian:bookworm-slim"
        config = dict(self.config, executor="docker", images=["unused.invalid/team/base:1", image],
                      network=False, volumes=["CARGO"], cpus=1)
        script = dict(SCRIPT, image=image, run='test "$RF_INPUT_REGION" = local; echo stored > "$RF_VOLUME_CARGO/result"; echo done')
        client = Client(dict(JOB, pipeline=json.dumps(script)))
        with patch.object(native, "checkout"):
            self.assertTrue(runner.once(client, config, 7200, pipelines=True), bytes(client.log))
        self.assertIn(b"done", client.log)
        volumes = native.persistent(config, "refs/heads/main")
        self.assertEqual((volumes["CARGO"] / "result").read_text(), "stored\n")

    def test_stream_and_timeout(self):
        client = Client(JOB)
        lease = runner.Lease(client, JOB)
        env = native.environment(BASE, self.root)
        native.run([sys.executable, "-c", "print('x' * 100000)"], self.root, env,
                   lease, time.monotonic() + 10, visible=True)
        lease.flush(force=True)
        self.assertEqual(bytes(client.log).count(b"x"), 100000)
        with self.assertRaisesRegex(native.Rejected, "timed out"):
            native.run([sys.executable, "-c", "import time; time.sleep(20)"], self.root,
                       env, lease, time.monotonic() + 0.3)


if __name__ == "__main__":
    unittest.main()
