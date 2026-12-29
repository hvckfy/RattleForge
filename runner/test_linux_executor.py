import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import linux_executor as worker


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.job = dict(id=1, attempt=1, branch="main", owner="alice", name="demo",
                        label="linux", oid="a" * 40)
        rule = dict(login="reader", token="fat1_" + "a" * 32, label="linux",
                    inputs=["REGION"], input_branches=["main"])
        self.config = dict(origin="https://forge.example", projects={"alice/demo": rule})

    def test_assignment_and_scope(self):
        task = worker.assignment(io.BytesIO(json.dumps(self.job).encode()))
        env = {b"RF_INPUT_REGION": b"lab", b"HOME": b"/private"}
        url, _, inputs = worker.authorize(self.config, task, env)
        self.assertEqual(url, "https://forge.example/alice/demo.git")
        self.assertEqual(inputs, {b"RF_INPUT_REGION": b"lab"})
        for change in (dict(owner="bob"), dict(label="other"), dict(branch="dev")):
            with self.assertRaises(worker.Rejected):
                worker.authorize(self.config, dict(task, **change), env)
        with self.assertRaises(worker.Rejected):
            worker.authorize(self.config, task, {b"RF_INPUT_OTHER": b"data"})
        with self.assertRaises(worker.Rejected):
            worker.assignment(io.BytesIO(json.dumps(dict(task, branch="-f")).encode()))

    def test_snapshot(self):
        oid = self.job["oid"].encode()
        record = b"100644 blob " + oid + b"\t"
        workflow = record + worker.WORKFLOW.encode() + b"\x00"
        for other in (record + b"../escape\x00", record + b".git/config\x00", workflow,
                      record.replace(b"100644", b"120000") + b"link\x00"):
            with self.assertRaises(worker.Rejected):
                worker.tree_entries(workflow + other, 40)
        entries = worker.tree_entries(workflow, 40)
        with tempfile.TemporaryDirectory() as root:
            worker.materialize(Path(root), entries, io.BytesIO(oid + b" blob 4\ntrue\n"))
            self.assertEqual((Path(root) / worker.WORKFLOW).read_bytes(), b"true")

    @patch("linux_executor.subprocess.run")
    def test_secret_only_in_environment(self, run):
        worker.sandbox(Path("/snapshot"), {b"RF_INPUT_KEY": b"private-test-value"})
        command = run.call_args.args[0]
        self.assertIn("--unshare-user", command)
        self.assertIn("--unshare-net", command)
        self.assertNotIn("private-test-value", str(command))
        self.assertEqual(run.call_args.kwargs["env"][b"RF_INPUT_KEY"], b"private-test-value")
        self.assertTrue(run.call_args.kwargs["check"])

    def test_pipeline_assignment(self):
        spec=dict(historical=False, tag=True, run="sh ci/test.sh", timeout=30, cpu=12,
                  memory=128, inputs={"REGION":"eu"})
        def task():
            return worker.assignment(io.BytesIO(json.dumps(dict(self.job,pipeline=json.dumps(spec))).encode()))
        self.assertEqual(task()["pipeline"],spec)
        with self.assertRaises(worker.Rejected):
            worker.authorize(self.config,task(),{b"RF_INPUT_REGION":b"lab"})
        spec["memory"]=513
        with self.assertRaises(worker.Rejected):
            task()

    def test_benchmark(self):
        prefix=b"run ok\nRF_BENCH_FILE\n"
        self.assertEqual(worker.benchmark_sample(prefix+b'{"rps": 12.5}\n'),
                         b'run ok\nRF_SAMPLE {"rps":12.5}\n')
        for bad in (b'{}',b'{"rps":true}',b'{"x":1,"x":2}',b'{"x":-1}',b'{"x":NaN}',b'{"x":"1"}',b' '*4097):
            with self.assertRaises(worker.Rejected):
                worker.benchmark_sample(prefix+bad)
        spec=dict(historical=False,tag=False,run="sh bench.sh",timeout=120,cpu=12,memory=128,inputs={})
        for filename,count in [("../a.json",1),("a.json",16),(".config",1),("a.json",True),("a/b.json",1)]:
            spec["benchmark"]={"results":filename,"repeats":count}
            with self.assertRaises(worker.Rejected):
                worker.assignment(io.BytesIO(json.dumps(dict(self.job,pipeline=json.dumps(spec))).encode()))
