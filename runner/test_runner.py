"""Linux checks with fake HTTPS responses and disposable operator executors."""

import io
import json
import os
from pathlib import Path
import ssl
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import rattleforge_runner as runner


TOKEN = "fat1_" + "t" * 32
CODE = "fat1_" + "c" * 32
CONFIRMATION = "fat1_" + "a" * 32
METADATA = dict(id=19, attempt=2, owner="dev", name="Repo.v1", branch="topic/файл", oid="a" * 40, label="linux")
JOB = dict(METADATA, env={}, secrets={})
PROTECTED = dict(JOB, env={"PATH": "fixture"}, secrets={"DEPLOY": "opaque-input"})


class Fixture:
    host = "forge.example"
    port = 443

    def __init__(self, job=None):
        self.job = job
        self.calls = []
        self.log = bytearray()

    def post(self, operation, params=None, body=b""):
        self.calls.append((operation, params, body))
        if operation == "register":
            return {"token": TOKEN, "confirmation": CONFIRMATION}
        if operation == "claim":
            return self.job
        if operation == "log":
            assert params["offset"] == len(self.log)
            assert 0 < len(body) <= runner.CHUNK
            assert b"\0" not in body
            body.decode("utf-8")
            self.log.extend(body)
            assert len(self.log) <= runner.LOG_LIMIT


class ProtocolTests(unittest.TestCase):
    def test_https_only(self):
        self.assertEqual(runner.origin("https://forge.example:9443"), ("forge.example", 9443))
        for value in ("http://forge.example", "https://u@forge.example", "https://example.com/a",
                      "https://host:0", "https://host\n", "https://example.com?x", "https://[::1]other"):
            with self.assertRaises(runner.Failure):
                runner.origin(value)

    @patch.object(runner.signal, "setitimer")
    @patch.object(runner.http.client, "HTTPSConnection")
    def test_no_redirect_or_credential_forwarding(self, connect, _alarm):
        client = runner.Client("https://forge.example")
        self.assertTrue(client.context.check_hostname)
        self.assertEqual(client.context.verify_mode, ssl.CERT_REQUIRED)
        client.token = TOKEN
        connection = connect.return_value
        connection.getresponse.return_value.status = 307
        with self.assertRaises(runner.Failure):
            client.post("claim")
        connect.assert_called_once()
        connection.request.assert_called_once()
        self.assertEqual(connection.request.call_args.args, ("POST", "/_runner/claim"))
        self.assertEqual(connection.request.call_args.kwargs["headers"]["Authorization"], "Bearer " + TOKEN)
        connection.close.assert_called_once()

    def test_registration_is_exclusive_and_bound_to_origin(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "runner.json"
            client = Fixture()
            self.assertEqual(runner.register(client, path, "build-1", CODE), CONFIRMATION)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(parse_qs(client.calls[0][2].decode()), {"code": [CODE], "name": ["build-1"]})
            self.assertNotIn(CODE, path.read_text())
            self.assertNotIn(CONFIRMATION, path.read_text())
            with self.assertRaises(runner.Failure):
                runner.register(client, path, "build-2", CODE)
            self.assertEqual(len(client.calls), 1)
            runner.authenticate(client, path)
            self.assertEqual(client.token, TOKEN)
            client.port = 4433
            with self.assertRaises(runner.Failure):
                runner.authenticate(client, path)
            client.port = 443
            path.chmod(0o644)
            with self.assertRaises(runner.Failure):
                runner.authenticate(client, path)
            path.chmod(0o600)
            alias = path.with_name("link")
            alias.symlink_to(path)
            with self.assertRaises(OSError):
                runner.authenticate(client, alias)

    def test_registration_rejects_bad_confirmation(self):
        client = Fixture()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "runner.json"
            for response in ({"token": TOKEN}, {"token": "short", "confirmation": CONFIRMATION},
                             {"token": TOKEN, "confirmation": TOKEN}, {"token": TOKEN, "confirmation": 1},
                             {"token": TOKEN, "confirmation": CONFIRMATION, "extra": "value"}):
                with patch.object(client, "post", return_value=response), self.assertRaises(runner.Failure):
                    runner.register(client, path, "build-1", CODE)
                self.assertFalse(path.exists())

    def test_confirmation_goes_only_to_the_controlling_terminal(self):
        client = Fixture()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "runner.json"
            with patch("builtins.open", side_effect=OSError), self.assertRaises(runner.Failure):
                runner.register_interactive(client, path, "worker")
            self.assertEqual(client.calls, [])
            with patch("builtins.open") as tty, patch.object(sys, "stdin") as stdin, \
                    patch.object(sys, "stdout", io.StringIO()) as out, \
                    patch.object(sys, "stderr", io.StringIO()) as err, \
                    patch.object(runner.getpass, "getpass", return_value=CODE):
                stdin.isatty.return_value = True
                tty.return_value.isatty.return_value = True
                runner.register_interactive(client, path, "worker")
                self.assertEqual(tty.call_args.args[0], "/dev/tty")
                shown = "".join(call.args[0] for call in tty.return_value.write.call_args_list)
                self.assertEqual(shown.count(CONFIRMATION), 1)
                self.assertNotIn(TOKEN, shown)
                self.assertEqual(out.getvalue() + err.getvalue(), "")

    def test_only_the_expected_job_shape_is_accepted(self):
        self.assertEqual(runner.validate_job(JOB), JOB)
        with self.assertRaises(runner.Failure):
            runner.validate_job(METADATA)
        for data in [dict(id=True), dict(attempt=0), dict(owner=".."), dict(name="../demo"),
                     dict(branch="ab\ncmd"), dict(oid="0" * 40), dict(oid="HEAD"), dict(command="ignored")]:
            with self.assertRaises(runner.Failure):
                runner.validate_job(dict(JOB, **data))
        with self.assertRaises(runner.Failure):
            runner.document(b'{"id": 5, "id": 6}')
        with self.assertRaises(runner.Failure):
            runner.document(b'{"env": {"A": "one", "A": "two"}}')

    def test_strict_input_maps_and_utf8_byte_limits(self):
        for field in ("env", "secrets"):
            for value in (None, [], {"A": None}, {"A": ""}, {"A": "я" * 512 + "a"},
                          {"A": "a\x7f"}, {"A": "a\n"}, {"A": "\ud800"}, {"A": "\0"},
                          {"a": "x"}, {"_A": "x"}, {"1A": "x"}, {"A" * 49: "x"}, {"A=B": "x"}):
                with self.assertRaises(runner.Failure):
                    runner.validate_job({**JOB, field: value})
        for bad in (dict(JOB, env={f"K{i}": "x" for i in range(17)}),
                    dict(JOB, secrets={f"K{i}": "x" for i in range(9)}),
                    dict(JOB, env={"K": "a"}, secrets={"K": "b"})):
            with self.assertRaises(runner.Failure):
                runner.validate_job(bad)

    @patch.object(runner.signal, "setitimer")
    @patch.object(runner.http.client, "HTTPSConnection")
    def test_protected_claim_and_bounded_reply(self, connect, _alarm):
        client = runner.Client("https://forge.example")
        client.token = TOKEN
        job = dict(JOB, env={f"VAR_{i}": "я" * 512 for i in range(16)}, secrets={"S" * 48: "x" * 1024})
        connection = connect.return_value
        reply = connection.getresponse.return_value
        reply.status, reply.length = 200, 0
        reply.headers.get_content_type.return_value = "application/json"
        reply.read.return_value = json.dumps(job).encode("ascii")
        self.assertEqual(runner.validate_job(client.post("claim", {"protected": 1})), job)
        self.assertEqual(connection.request.call_args.args, ("POST", "/_runner/claim?protected=1"))
        reply.read.assert_called_once_with(runner.MAX_REPLY + 1)
        reply.read.return_value = b" " * (runner.MAX_REPLY + 1)
        with self.assertRaisesRegex(runner.Failure, "too large"):
            client.post("claim")

    def test_heartbeat_and_utf8_byte_offsets(self):
        client = Fixture()
        with patch.object(runner.time, "monotonic", return_value=100) as clock:
            lease = runner.Lease(client, JOB)
            lease.heartbeat()
            clock.return_value += 19
            lease.heartbeat()
            clock.return_value += 1
            lease.heartbeat()
            self.assertEqual(len(client.calls), 2)
        text = "a" * (runner.CHUNK - 1) + "📦" * 4096
        lease.append(text)
        lease.finish(True)
        self.assertEqual(client.log.decode(), text)
        self.assertEqual(client.calls[-1], ("finish", {"id": 19, "attempt": 2, "success": 1}, b""))

    @patch.object(runner.subprocess, "Popen")
    def test_probe_never_starts_an_executor(self, popen):
        self.assertIsNone(runner.once(Fixture(), None, 0))
        self.assertFalse(runner.once(Fixture(JOB), None, 0))
        client = Fixture(dict(JOB, label="probe"))
        self.assertTrue(runner.once(client, None, 0))
        self.assertEqual(client.calls[0], ("claim", None, b""))
        self.assertEqual([call[0] for call in client.calls], ["claim", "heartbeat", "log", "finish"])
        popen.assert_not_called()

    @patch.object(runner, "execute")
    def test_explicit_opt_in_is_required_for_secrets(self, execute):
        for path, enabled in ((None, False), (None, True), (Path("/adapter"), False)):
            client = Fixture(dict(PROTECTED, label="probe"))
            with self.assertRaises(runner.Failure):
                runner.once(client, path, 1, allow_secrets=enabled)
            self.assertEqual(client.calls[0], ("claim", None, b""))
            self.assertEqual([c[0] for c in client.calls], ["claim", "heartbeat", "finish"])
            self.assertEqual(client.calls[-1][1]["success"], 0)
        execute.assert_not_called()

    def test_protected_lease_renews_and_sends_only_result(self):
        client = Fixture()
        with patch.object(runner.time, "monotonic", return_value=100) as clock:
            lease = runner.Lease(client, PROTECTED)
            lease.append("private output")
            lease.flush(force=True)
            clock.return_value += runner.HEARTBEAT
            lease.finish(False, "private diagnostic")
        self.assertFalse(lease.pending)
        self.assertEqual([c[0] for c in client.calls], ["heartbeat", "heartbeat", "finish"])
        self.assertEqual(client.calls[-1], ("finish", {"id": 19, "attempt": 2, "success": 0}, b""))

    def test_opt_in_has_no_short_form_or_probe_variant(self):
        base = ["runner", "--origin", "https://forge.example", "--token-file", "/tmp/file"]
        for args in (["probe", "--allow-secrets"], ["run", "--executor", "/adapter", "--allow"]):
            with patch.object(sys, "argv", base + args), patch.object(sys, "stderr", io.StringIO()), \
                    self.assertRaises(SystemExit) as error:
                runner.main()
            self.assertEqual(error.exception.code, 2)

    def test_lost_lease_has_no_finish_or_replayed_chunk(self):
        class Lost(Fixture):
            def post(self, *args, **kwargs):
                response = super().post(*args, **kwargs)
                if args[0] == "log":
                    raise runner.Unavailable("unknown response")
                return response

        client = Lost(dict(JOB, label="probe"))
        with self.assertRaises(runner.Unavailable):
            runner.once(client, None, 0)
        self.assertEqual([call[0] for call in client.calls], ["claim", "heartbeat", "log"])


@unittest.skipUnless(sys.platform == "linux", "The worker requires Linux")
class ExecutorTests(unittest.TestCase):
    def execute(self, source, timeout=5, job=JOB, allow_secrets=False):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "operator adapter"
            path.write_text(f"#!{Path(sys.executable).resolve()} -I\n" + source, encoding="utf-8")
            path.chmod(0o700)
            client = Fixture(job)
            result = runner.once(client, path, timeout, allow_secrets=allow_secrets)
            self.assertEqual(client.calls[0], ("claim", {"protected": 1, "multi": 1} if allow_secrets else None, b""))
            self.assertEqual(client.calls[-1][0], "finish")
            self.assertEqual(client.calls[-1][1]["success"], int(result))
            if job["secrets"]:
                self.assertTrue(all(c[0] == "heartbeat" for c in client.calls[1:-1]))
                self.assertFalse(client.log)
            return result, bytes(client.log)

    def test_job_only_on_stdin(self):
        with patch.dict(os.environ, {"RF_TEST_SECRET": "hidden"}):
            result, log = self.execute(
                "import json, os, sys\n"
                "assert len(sys.argv) == 1 and os.getcwd() == '/'\n"
                "assert 'RF_TEST_SECRET' not in os.environ and 'HOME' not in os.environ\n"
                "assert 'LD_PRELOAD' not in os.environ and os.environ['RF_INPUT_LD_PRELOAD'] == 'fixture'\n"
                "assert os.environb[b'RF_INPUT_LANG'] == 'я'.encode('utf-8')\n"
                "print('private diagnostic', file=sys.stderr)\n"
                "print(json.dumps(json.load(sys.stdin)))\n",
                job=dict(JOB, env={"LD_PRELOAD": "fixture", "LANG": "я"}),
            )
        self.assertTrue(result)
        self.assertEqual(json.loads(log), METADATA)

    def test_protected_inputs_never_reach_stdin_or_output(self):
        source = (
            "import json, os, sys\n"
            "assert len(sys.argv) == 1 and 'DEPLOY' not in os.environ\n"
            "assert os.environ['RF_INPUT_DEPLOY'] == 'opaque-input'\n"
            "assert os.environ['RF_INPUT_PATH'] == 'fixture'\n"
            f"assert json.load(sys.stdin) == {METADATA!r}\n"
            "assert all(os.path.samefile(f'/proc/self/fd/{fd}', '/dev/null') for fd in (1, 2))\n"
            "print(os.environ['RF_INPUT_DEPLOY'] * 10000)\n"
            "print(os.environ['RF_INPUT_DEPLOY'], file=sys.stderr)\n"
        )
        self.assertEqual(self.execute(source, job=PROTECTED, allow_secrets=True), (True, b""))
        for failure in ("raise SystemExit(1)", "import time\ntime.sleep(30)"):
            self.assertEqual(self.execute(failure, timeout=1, job=PROTECTED, allow_secrets=True), (False, b""))

    def test_opted_in_worker_still_logs_ordinary_jobs(self):
        self.assertEqual(self.execute("print('done')", allow_secrets=True), (True, b"done\n"))

    def test_nonzero_and_output_limits_fail_closed(self):
        result, log = self.execute("import sys\nsys.stdout.buffer.write(b'\\x00\\xff')\nsys.exit(1)\n")
        self.assertFalse(result)
        self.assertIn(b"Executor failed", log)
        with patch.object(runner, "LOG_LIMIT", 65536):
            result, log = self.execute("print('x' * 100000)\n")
        self.assertFalse(result)
        self.assertIn(b"output limit", log)
        self.assertLessEqual(len(log), runner.LOG_LIMIT)

    def test_timeout(self):
        result, log = self.execute("import time\ntime.sleep(30)\n", timeout=1)
        self.assertFalse(result)
        self.assertIn(b"timed out", log)


if __name__ == "__main__":
    unittest.main()
