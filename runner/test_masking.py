"""Cross-platform checks for the optional, literal protected log mode."""

import json
import random
import unittest
from unittest.mock import patch

from masking import Masker
import native_executor as native
import rattleforge_runner as runner
from test_native_executor import BASE, Client, JOB, SCRIPT


def redact(tokens, blocks):
    mask = Masker(tokens)
    chunks = []
    for block in blocks:
        chunks.append(mask.feed(block))
        assert len(mask.pending) <= mask.tail
    chunks.append(mask.feed("", final=True))
    return "".join(chunks)


class MaskingTests(unittest.TestCase):
    def test_overlapping_values_at_every_boundary(self):
        tokens = ["абв", "вгд", "бвг", "abcde", "abc", "0123456789"]
        data = "1 абвгд 2 abcde 3 0123456789 4"
        expected = "1 \t[masked]\t 2 \t[masked]\t 3 \t[masked]\t 4"
        self.assertEqual(redact(tokens, data), expected)
        for i in range(len(data) + 1):
            self.assertEqual(redact(tokens, [data[:i], data[i:]]), expected)

    def test_no_secret_characters_exposed_by_crossing_matches(self):
        rng = random.Random(12)
        for _ in range(100):
            tokens = [bytes(rng.choices(b"abc", k=rng.randint(1, 10))).decode() for _ in range(8)]
            data = bytes(rng.choices(b"abc", k=128)).decode()
            expected = "".join(c for i, c in enumerate(data) if not any(
                data.startswith(token, j) for token in tokens
                for j in range(max(0, i + 1 - len(token)), i + 1)))
            actual = redact(tokens, data)
            self.assertFalse(any(token in actual for token in tokens))
            self.assertEqual(actual.replace("\t[masked]\t", "").replace("\t", ""), expected)

    def test_sanitized_values_and_marker(self):
        self.assertNotIn("x y", redact(["x\u200by"], ["x\u200b", "y"]))
        self.assertNotIn("masked", redact(["masked"], ["masked"]))
        self.assertEqual(redact(["abc"], ["log", " line"]), "log line")

    def test_no_opt_in_no_output(self):
        client = Client(None)
        lease = runner.Lease(client, dict(JOB, secrets={"S": "one"}))
        lease.append("ordinary text")
        lease.finish(False, "failure")
        self.assertFalse(client.log)

    def test_long_build_keeps_draining_and_retains_output_markers(self):
        client = Client(None)
        lease = runner.Lease(client, JOB)
        with patch.object(runner, "LOG_LIMIT", 65536):
            lease.append("start\n")
            for _ in range(40):
                lease.append("💡" * 2048)
                lease.flush()
                self.assertLessEqual(len(lease.tail), 16384)
            lease.append("\nRF_OUTPUT RESULT=success\n", final=True)
            lease.finish(True)
        self.assertLessEqual(len(client.log), 65536)
        text = client.log.decode("utf-8")
        self.assertTrue(text.startswith("start\n"))
        self.assertEqual(text.count("middle omitted"), 1)
        self.assertTrue(text.endswith("\nRF_OUTPUT RESULT=success\n"))
        self.assertEqual(client.calls[-1][1]["success"], 1)

    def test_masked_tail_respects_log_limit_and_stays_redacted(self):
        client = Client(None)
        lease = runner.Lease(client, dict(JOB, secrets={"VALUE": "limit"}))
        lease.masker = Masker(["limit"])
        with patch.object(runner, "LOG_LIMIT", 4096):
            lease.append("limit" * 2500)
            lease.append("safe", final=True)
            lease.finish(False)
        self.assertLessEqual(len(client.log), 4096)
        self.assertNotIn(b"limit", client.log)
        self.assertTrue(client.log.decode().endswith("safe"))

    def test_masked_transport_and_final_tail(self):
        secrets = {"REGION": "alpha", "DEPLOY": "alpha-beta"}
        job = dict(JOB, env={}, secrets=secrets, pipeline=json.dumps(SCRIPT))
        client = Client(job)
        profile = dict(BASE, masked_logs=True)

        def simulate(_argv, _cwd, _env, lease, *args, **kwargs):
            self.assertTrue(lease.protected)
            lease.append("X" * (runner.CHUNK + 1) + "al")
            lease.flush(force=True)
            lease.append("pha-be")
            lease.flush(force=True)
            lease.append("ta ok", final=True)
        with patch.object(native, "checkout"), patch.object(native, "run", side_effect=simulate):
            self.assertTrue(runner.once(client, profile, 7200, allow_secrets=True, pipelines=True))
        self.assertEqual(client.log.decode(), "X" * (runner.CHUNK + 1) + "\t[masked]\t ok")
        for operation, params in client.calls:
            if operation == "log":
                self.assertEqual(params["masked"], 1)
            else:
                self.assertNotIn("masked", params)


if __name__ == "__main__":
    unittest.main()
