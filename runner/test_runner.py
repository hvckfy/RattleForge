"""Linux checks with fake HTTPS responses and disposable operator executors."""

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
JOB = dict(id=19, attempt=2, owner="dev", name="Repo.v1", branch="topic/файл", oid="a" * 40, label="linux")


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
            return {"token": TOKEN}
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
            runner.register(client, path, "build-1", CODE)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(parse_qs(client.calls[0][2].decode()), {"code": [CODE], "name": ["build-1"]})
            self.assertNotIn(CODE, path.read_text())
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

    def test_only_the_expected_job_shape_is_accepted(self):
        self.assertEqual(runner.validate_job(JOB), JOB)
        for data in [dict(id=True), dict(attempt=0), dict(owner=".."), dict(name="../demo"),
                     dict(branch="ab\ncmd"), dict(oid="0" * 40), dict(oid="HEAD"), dict(command="ignored")]:
            with self.assertRaises(runner.Failure):
                runner.validate_job(dict(JOB, **data))
        with self.assertRaises(runner.Failure):
            runner.document(b'{"id": 5, "id": 6}')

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
        self.assertEqual([call[0] for call in client.calls], ["claim", "heartbeat", "log", "finish"])
        popen.assert_not_called()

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
    def execute(self, source, timeout=5):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "operator adapter"
            path.write_text(f"#!{Path(sys.executable).resolve()} -I\n" + source, encoding="utf-8")
            path.chmod(0o700)
            client = Fixture(JOB)
            result = runner.once(client, path, timeout)
            self.assertEqual(client.calls[-1][0], "finish")
            self.assertEqual(client.calls[-1][1]["success"], int(result))
            return result, bytes(client.log)

    def test_job_only_on_stdin(self):
        with patch.dict(os.environ, {"RF_TEST_SECRET": "hidden"}):
            result, log = self.execute(
                "import json, os, sys\n"
                "assert len(sys.argv) == 1 and os.getcwd() == '/'\n"
                "assert 'RF_TEST_SECRET' not in os.environ and 'HOME' not in os.environ\n"
                "print('private diagnostic', file=sys.stderr)\n"
                "print(json.dumps(json.load(sys.stdin)))\n"
            )
        self.assertTrue(result)
        self.assertEqual(json.loads(log), JOB)

    def test_nonzero_and_output_limits_fail_closed(self):
        result, log = self.execute("import sys\nsys.stdout.buffer.write(b'\\x00\\xff')\nsys.exit(1)\n")
        self.assertFalse(result)
        self.assertIn(b"Executor failed", log)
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
