"""Portable policy checks and real Git/shell integration in temporary directories."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import uuid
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
                     dict(network="yes"), dict(privileged=True), dict(pull_policy="never"), dict(downloads=[False])):
            with self.assertRaises(native.Rejected):
                native.policy(self.config, dict(JOB, pipeline=json.dumps(dict(SCRIPT, **diff))), 7200)
        self.assertEqual(native.policy(dict(BASE, refs=["refs/tags/main"]),
                                       dict(JOB, pipeline=json.dumps(dict(SCRIPT, tag=True))), 7200)[1],
                         "refs/tags/main")

    def test_windows_module_search_and_home_are_scoped_to_the_worker(self):
        with patch.object(native, "WINDOWS", True), patch.dict(os.environ, {
            "SystemRoot": str(self.root / "Windows"), "APPDATA": "private",
            "PSModulePath": "private", "LOCALAPPDATA": "private", "RF_INTERNAL": "private"
        }):
            env = native.environment(BASE, self.root)
            self.assertEqual(env["APPDATA"], str(self.root))
            self.assertEqual(env["LOCALAPPDATA"], str(self.root))
            self.assertEqual(Path(env["PSModulePath"]), self.root / "Windows/System32/WindowsPowerShell/v1.0/Modules")
            self.assertNotIn("RF_INTERNAL", env)

    def test_linux_offline_and_aggregate_limits(self):
        job = dict(JOB, pipeline=json.dumps(dict(SCRIPT, network=False, cpus=2)))
        with patch.object(native.sys, "platform", "linux"), patch.object(native, "WINDOWS", False), \
                patch.object(native.os, "sched_getaffinity", create=True, return_value={1, 3, 5}):
            spec, _ = native.policy(self.config, job, 7200)
            command = native.shell_command(spec, True)
            self.assertEqual(command[0], "/usr/bin/systemd-run")
            for arg in ("--property=MemoryMax=1024M", "--property=MemorySwapMax=0",
                        "--property=CPUQuota=200%", "--property=RuntimeMaxSec=7200s",
                        "/usr/bin/unshare", "--map-current-user", "--net", "1,3"):
                self.assertIn(arg, command)
            self.assertLess(command.index("--net"), command.index("/bin/sh"))
            with self.assertRaises(native.Rejected):
                native.policy(dict(self.config, network=False),
                              dict(JOB, pipeline=json.dumps(dict(SCRIPT, network=True))), 7200)
        with patch.object(native.sys, "platform", "darwin"), self.assertRaises(native.Rejected):
            native.policy(self.config, job, 7200)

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

    def test_remote_builder_uses_only_operator_tls_from_host(self):
        builder = {"address": "tcp://builder.example:1234", "context": "image"}
        for k in ("key", "ca", "cert"):
            path = self.root / k
            path.write_bytes(b"fixture")
            path.chmod(0o600)
            builder[k] = str(path)
        native.validate_builder(builder, lambda _: None)
        for diff in (dict(address="unix:///run/docker.sock"), dict(address="tcp://builder:0"),
                     dict(context="../state"), dict(key="relative"), dict(key=str(self.root))):
            with self.assertRaises(native.Rejected):
                native.validate_builder(dict(builder, **diff), lambda _: None)
        profile = dict(self.config, executor="docker", images=["registry.lan/builder:1"],
                       docker_config=str(self.root), buildkit=builder)
        job = dict(JOB, pipeline=json.dumps(SCRIPT))
        for denied in (dict(job, secrets={"DEPLOY": "fixture"}),
                       dict(job, pipeline=json.dumps(dict(SCRIPT, network=False)))):
            with self.assertRaises(native.Rejected):
                native.policy(profile, denied, 7200)

        def simulate(argv, cwd, env, lease, deadline, **kwargs):
            if argv[1] == "pull":
                return
            if argv[1] == "run":
                self.assertNotIn(builder["key"], str(argv))
                self.assertNotIn(builder["address"], str(argv))
                self.assertNotIn("docker.sock", str(argv))
                context = cwd / "work" / "image"
                context.mkdir()
                (context / "Dockerfile").write_text("FROM scratch")
                return
            self.assertEqual(argv[1:9], ["--addr", builder["address"], "--tlscacert", builder["ca"],
                                         "--tlscert", builder["cert"], "--tlskey", builder["key"]])
            self.assertEqual(argv[-1], f"type=oci,dest={cwd / 'rf-image.tar'}")
            self.assertNotIn("DOCKER_CONFIG", env)
            self.assertNotIn("RF_INPUT_REGION", env)
            (cwd / "rf-image.tar").write_bytes(b"test OCI")

        def save(lease, job, work, spec):
            self.assertEqual((work / "rf-image.tar").read_bytes(), b"test OCI")

        job = dict(JOB, pipeline=json.dumps(dict(SCRIPT, artifacts=["rf-image.tar"])))
        with patch.object(native, "checkout"), patch.object(native, "run", side_effect=simulate) as call, \
                patch.object(native.os, "geteuid", return_value=101, create=True), \
                patch.object(native.os, "getegid", return_value=202, create=True), \
                patch.object(native.shutil, "which", side_effect=lambda name, path: str(self.root / name)), \
                patch.object(native.subprocess, "run"), patch("transfers.save", side_effect=save) as upload:
            client = Client(job)
            self.assertTrue(runner.once(client, profile, 7200, pipelines=True), client.log)
        self.assertEqual(call.call_count, 3)
        upload.assert_called_once()

    @unittest.skipIf(os.name == "nt", "Windows symlinks require additional privileges")
    def test_build_context_rejects_nonregular_inputs(self):
        context = self.root / "image"
        context.mkdir()
        (context / "Dockerfile").write_text("FROM scratch")
        (context / "linked").symlink_to(self.root)
        env = native.environment(self.config, self.root)
        lease = runner.Lease(Client(None), JOB)
        with patch.object(native.shutil, "which", return_value=str(self.root / "buildctl")), \
                patch.object(native, "run") as call, self.assertRaises(native.Rejected):
            native.build_image({"context": "image"}, self.root, self.root, env, lease,
                               time.monotonic() + 10, SCRIPT)
        call.assert_not_called()

    def test_build_context_rejects_external_hard_links(self):
        context = self.root / "image"
        context.mkdir()
        original = self.root / "outside"
        original.write_text("FROM scratch")
        os.link(original, context / "Dockerfile")
        env = native.environment(self.config, self.root)
        lease = runner.Lease(Client(None), JOB)
        with patch.object(native.shutil, "which", return_value=str(self.root / "buildctl")), \
                patch.object(native, "run") as call, self.assertRaises(native.Rejected):
            native.build_image({"context": "image"}, self.root, self.root, env, lease,
                               time.monotonic() + 10, SCRIPT)
        call.assert_not_called()

    def test_release_capability_requires_docker_approved_tag_and_import_opt_in(self):
        profile = dict(self.config, executor="docker", images=["registry.lan/builder:1"],
                       refs=["refs/tags/main", "refs/heads/main"], api_scopes=["release"])
        script = dict(SCRIPT, api_scope="release", tag=True)
        job = dict(JOB, pipeline=json.dumps(script))
        self.assertEqual(native.policy(profile, job, 7200)[1], "refs/tags/main")
        for diff in (dict(api_scopes=[]), dict(executor="shell"), dict(network=False)):
            with self.assertRaises(native.Rejected):
                native.policy(dict(profile, **diff), job, 7200)
        for diff in (dict(tag=False), dict(api_scope="other"), dict(downloads=[1]), dict(cache={}),
                     dict(artifacts=["dist"])):
            with self.assertRaises(native.Rejected):
                native.policy(profile, dict(job, pipeline=json.dumps(dict(script, **diff))), 7200)
        with self.assertRaises(native.Rejected):
            native.policy(profile, dict(job, secrets={"DEPLOY": "fixture"}), 7200)
        secret_job = dict(JOB, secrets={"DEPLOY": "fixture"}, pipeline=json.dumps(dict(SCRIPT, tag=True, downloads=[2])))
        shell = dict(self.config, refs=["refs/tags/main"])
        with self.assertRaises(native.Rejected):
            native.policy(shell, secret_job, 7200)
        self.assertEqual(native.policy(dict(shell, allow_protected_downloads=True),
                                       secret_job, 7200)[0]["downloads"], [2])

    def test_release_policy_failure_never_attempts_to_post_logs(self):
        profile = dict(self.config, executor="docker", images=["registry.lan/builder:1"],
                       refs=["refs/tags/other"], api_scopes=["release"])
        job = dict(JOB, pipeline=json.dumps(dict(SCRIPT, api_scope="release", tag=True)))
        client = Client(job)
        self.assertFalse(runner.once(client, profile, 7200, pipelines=True))
        self.assertEqual([op for op, _ in client.calls], ["claim", "heartbeat", "finish"])
        self.assertEqual(client.calls[-1][1]["success"], 0)

    def test_docker_release_only_exposes_short_lived_grant(self):
        profile = dict(self.config, executor="docker", images=["registry.lan/builder:1"],
                       refs=["refs/tags/main"], api_scopes=["release"], allow_protected_downloads=True,
                       volumes=["CARGO"])
        job = dict(JOB, pipeline=json.dumps(dict(SCRIPT, api_scope="release", tag=True, downloads=[3])))
        api_token = "fat1_" + "r" * 32
        file_token = "fat1_" + "s" * 32

        class Approved(Client):
            def post(self, operation, params=None, body=b""):
                result = super().post(operation, params, body)
                if operation in ("api-token", "job-token"):
                    return {"token": api_token if operation == "api-token" else file_token}
                return result

        def restore(lease, job, work, spec):
            self.assertTrue(lease.download_only)
            self.assertEqual(lease.file_token(), file_token)
            self.assertFalse(lease.logs_enabled)

        client = Approved(job)
        with patch.object(native, "checkout"), patch.object(native, "run") as call, \
                patch.object(native.os, "geteuid", return_value=101, create=True), \
                patch.object(native.os, "getegid", return_value=202, create=True), \
                patch.object(native.shutil, "which", return_value=str(self.root / "docker")), \
                patch.object(native.subprocess, "run"), patch("transfers.restore", side_effect=restore):
            self.assertTrue(runner.once(client, profile, 7200, pipelines=True))
        self.assertFalse(client.log)
        self.assertEqual(client.calls[0], ("claim", {"pipeline": 1, "api": 1}))
        self.assertIn(("job-token", {"id": 19, "attempt": 1, "readonly": 1}), client.calls)
        self.assertIn(("api-token", {"id": 19, "attempt": 1, "scope": "release"}), client.calls)
        pull, launch = call.call_args_list
        self.assertNotIn(api_token, str(pull.args))
        self.assertNotIn(api_token, str(launch.args[0]))
        self.assertNotIn(file_token, str(launch.args))
        env = launch.args[2]
        self.assertEqual(env["RF_JOB_TOKEN"], api_token)
        self.assertEqual(env["RF_COMMIT"], JOB["oid"])
        self.assertEqual(env["RF_TAG"], JOB["branch"])
        self.assertEqual(env["RF_API_URL"], BASE["origin"] + "/api/v1")
        self.assertNotIn("RF_VOLUME_CARGO", env)
        self.assertNotIn(TOKEN, str(env))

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
        # No registry or external daemon. Supply a minimal image made from
        # the worker's system shell and its loader and shared libraries.
        image = "rf-native-smoke:" + uuid.uuid4().hex
        archive = self.root / "shell.tar"
        libraries = subprocess.check_output(["ldd", "/bin/sh"], text=True, timeout=10)
        with tarfile.open(archive, "w", dereference=True) as tar:
            for path in ["/bin/sh", *sorted(set(re.findall(r"/[^\s]+", libraries)))]:
                tar.add(path, arcname=path.lstrip("/"), recursive=False)
        subprocess.run(["docker", "image", "import", str(archive), image], check=True, timeout=60)
        self.addCleanup(subprocess.run, ["docker", "image", "rm", image], check=True, timeout=30)
        config = dict(self.config, executor="docker", images=["unused.invalid/team/base:1", image],
                      network=False, volumes=["CARGO"], cpus=1, pull_policy="never")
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
