"""Loopback-only Git/MCP, Actions and diagnostic sink measurements on Linux."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing, contextmanager
from functools import partial
from hashlib import sha256
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
import math
import os
from pathlib import Path
import platform
import resource
import secrets
import socket
import sqlite3
import ssl
import statistics
import subprocess
import sys
import tempfile
from threading import Barrier, Event
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
import smoke
from https import certificates
from smoke import ADDRESS, ORIGIN, PRIVATE, Browser, Controls, check, git, project_generation, project_target
from smoke import readonly_value, runner_post

CLOCK = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")
FILE_TEXT = 'line 1\nКод "worker" \\ end\n' * 100


def snapshot(pid):
    proc = Path("/proc") / str(pid)
    stat = (proc / "stat").read_text().rsplit(")", 1)[-1].split()
    io = dict(line.split(": ") for line in (proc / "io").read_text().splitlines())
    # utime, stime, cutime, cstime. Children are counted only once reaped.
    return (sum(map(int, stat[11:13])) / CLOCK, sum(map(int, stat[13:15])) / CLOCK,
            int(io["write_bytes"]), int(io["syscw"]))


def rss(pid):
    return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * PAGE


@contextmanager
def serve(binary, root, tls):
    with socket.socket() as test:
        test.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        test.bind(ADDRESS)
    (root / "repos").mkdir(mode=0o700)
    env = {"HOME": str(root), "PATH": "/usr/bin:/bin", "RF_DATA": str(root), "RF_ORIGIN": ORIGIN}
    for key in ("SESSION", "INVITE", "GIT", "RUNNER", "SECRETS", "MCP"):
        env["RF_" + key + "_KEY"] = secrets.token_hex(32)
    factory = HTTPConnection
    if tls:
        certificates(root)
        context = ssl.create_default_context(cafile=str(root / "ca.pem"))
        factory = partial(HTTPSConnection, context=context)
        env.update(RF_TLS_CERT=str(root / "server.pem"), RF_TLS_KEY=str(root / "server.key"),
                   RF_TLS_LISTEN="%s:%d" % ADDRESS)
    password = secrets.token_hex(18)
    subprocess.run([binary, "bootstrap", "alice"], cwd=root, env=dict(env, RF_BOOTSTRAP_PASSWORD=password),
                   timeout=30, check=True, capture_output=True)
    with patch.object(smoke, "HTTPConnection", factory), (root / "stderr").open("wb") as target:
        server = subprocess.Popen([binary, "serve-tls" if tls else "serve"], cwd=root, env=env,
                                  stdout=subprocess.DEVNULL, stderr=target)
        try:
            deadline = time.monotonic() + 20
            while True:
                check(server.poll() is None, "Disposable server failed to start")
                try:
                    page = Browser().request("/login")
                    check("RattleForge" in page and server.poll() is None, "Unexpected listener")
                    break
                except ConnectionRefusedError:
                    check(time.monotonic() < deadline, "Startup timeout")
                    time.sleep(.05)
            yield server.pid, password, factory
            check(server.poll() is None, "Disposable server exited during measurements")
        finally:
            if server.poll() is None:
                server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
                raise RuntimeError("Server did not stop in 5s") from None


def prepare(root, password):
    owner = Browser()
    owner.request("/login", {"name": "alice", "password": password}, redirect="/")
    owner.request("/new", {"name": "Demo.v1", "visibility": "private"}, redirect=PRIVATE)
    client = root / "client"
    client.mkdir()
    git(root, "init", "--initial-branch=main", "--template=")
    (client / "fixture.txt").write_text(FILE_TEXT)
    git(root, "add", "fixture.txt")
    git(root, "commit", "-m", "worker-probe")
    store, = (root / "repos").glob("*.git")
    git(root, "push", str(store), "main")
    generation = project_generation(owner)
    mcp = readonly_value(owner.request("/mcp-token", {"operation": "issue", "generation": "0"}))
    runners = PRIVATE + "/runners"
    url = project_target(runners, generation)
    code = readonly_value(owner.request(url, {"action": "invite", "label": "linux", "slots": "1"}))
    pair = runner_post("register", 200, body={"code": code, "name": "worker-1"})
    runner = Controls(owner.request(runners)).value("id")
    owner.request(url, {"action": "approve", "id": runner, "confirmation": pair["confirmation"]},
                  redirect=runners)
    runs = PRIVATE + "/actions"
    owner.request(project_target(runs, generation), {"branch": "main", "label": "linux"}, redirect=runs + "/1")
    start = time.perf_counter_ns()
    job = runner_post("claim", 200, pair["token"])
    claim_ms = (time.perf_counter_ns() - start) / 1e6
    check((job["id"], job["attempt"]) == (1, 1), "Unexpected lease")
    return owner.cookie, mcp, pair["token"], claim_ms


def paths(cookie, mcp, runner):
    call = {"jsonrpc": "2.0", "id": 29, "method": "tools/call",
            "params": {"name": "file", "arguments": {"owner": "alice", "repo": "Demo.v1",
                                                      "branch": "main", "path": "fixture.txt"}}}
    return {
        "fast": ("GET", "/login", None, {}, 200),
        "heartbeat": ("POST", "/_runner/heartbeat?id=1&attempt=1", b"",
                      {"Authorization": "Bearer " + runner}, 204),
        "git": ("GET", PRIVATE + "/commits", None, {"Cookie": cookie}, 200),
        "mcp": ("POST", "/mcp", json.dumps(call).encode(),
                {"Authorization": "Bearer " + mcp, "Content-Type": "application/json"}, 200),
    }


def once(factory, name, request):
    method, path, body, headers, expected = request
    connection = factory(*ADDRESS, timeout=10)
    try:
        connection.request(method, path, body=body, headers={"Host": "forge.example",
                           "Connection": "close", **headers})
        response = connection.getresponse()
        data = response.read()
        if response.status != expected:
            return str(response.status)
        if name == "mcp":
            result = json.loads(data)["result"]
            if result["isError"] or json.loads(result["content"][0]["text"])["text"] != FILE_TEXT:
                return "bad-mcp"
        elif name == "git" and b"worker-probe" not in data:
            return "bad-commit"
        elif name == "fast" and b"RattleForge" not in data:
            return "bad-login"
        elif name == "heartbeat" and data:
            return "bad-heartbeat"
        return "ok"
    except (OSError, HTTPException, ValueError, KeyError, TypeError, IndexError) as error:
        return type(error).__name__
    finally:
        connection.close()


def check_burst(factory, requests):
    """Match the highest concurrency in the Forgejo comparison."""
    count = 32
    gate = Barrier(count, timeout=10)

    def history(_):
        gate.wait()
        return once(factory, "git", requests["git"])

    with ThreadPoolExecutor(max_workers=count) as pool:
        results = Counter(pool.map(history, range(count)))
    print(json.dumps({"history_burst": dict(results)}), flush=True)
    check(results["ok"] == count, "History queue rejected concurrent reads")
    check(once(factory, "heartbeat", requests["heartbeat"]) == "ok", "Heartbeat after history burst")


def check_issue_writes(root, factory, cookie):
    """Keep the writer busy until the queue has refused the excess POSTs."""
    owner = Browser()
    owner.cookie = cookie
    generation = project_generation(owner)
    issues = PRIVATE + "/issues"
    item = issues + "/1"
    owner.request(project_target(issues, generation), {"title": "Writer probe"}, redirect=item)
    path = project_target(item, generation)
    headers = {"Cookie": cookie, "Origin": ORIGIN, "Content-Type": "application/x-www-form-urlencoded"}
    capacity = 8
    count = 2 * capacity
    gate = Barrier(count, timeout=10)

    def comment(marker):
        gate.wait()
        return once(factory, "comment", ("POST", path, ("body=" + marker).encode(), headers, 303))

    with closing(sqlite3.connect(root / "forge.db", isolation_level=None)) as db:
        with ThreadPoolExecutor(max_workers=count) as pool:
            db.execute("BEGIN IMMEDIATE")
            try:
                jobs = {pool.submit(comment, f"comment-{i}"): f"comment-{i}" for i in range(count)}
                for refused, job in enumerate(as_completed(jobs, timeout=10), 1):
                    check(job.result() == "503", "Unexpected reply while SQLite writer is held")
                    if refused == count - capacity:
                        break
                Browser().request("/login")
            finally:
                db.rollback()
        results = Counter(job.result() for job in jobs)
        print(json.dumps({"issue_writes": dict(results)}), flush=True)
        check(results["ok"] > 0 and set(results) == {"ok", "503"}, "Unexpected write admission")
        expected = Counter(marker for job, marker in jobs.items() if job.result() == "ok")
        saved = Counter(row[0] for row in db.execute("SELECT body FROM rf_issue_comments"))
        check(saved == expected, "Missing, duplicate or refused comment stored")
    owner.request(path, {"body": "Recovered"}, redirect=item)


def summarize(samples, errors, elapsed):
    values = sorted(samples)
    check(values, "At least one request category made no progress")
    return {"ok": len(values), "errors": dict(errors), "rps": round(len(values) / elapsed, 2),
            **{f"p{q}_ms": round(values[math.ceil(q / 100 * len(values)) - 1] / 1e6, 4)
               for q in (50, 95, 99, 100)}}


def measure(pid, factory, requests, seconds, pairs):
    names = ["fast", "heartbeat"] + ["git", "mcp"] * pairs
    gate = Barrier(len(names) + 1, timeout=10)
    end = Event()

    def drive(name):
        latencies, errors = [], Counter()
        gate.wait()
        while not end.is_set():
            start = time.perf_counter_ns()
            status = once(factory, name, requests[name])
            if status == "ok":
                latencies.append(time.perf_counter_ns() - start)
            else:
                errors[status] += 1
            if name == "heartbeat":
                end.wait(.02)
        return name, latencies, errors

    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        workers = [pool.submit(drive, name) for name in names]
        initial = peak = rss(pid)
        before = snapshot(pid)
        start = time.monotonic()
        gate.wait()
        try:
            while time.monotonic() - start < seconds:
                peak = max(peak, rss(pid))
                time.sleep(.02)
        finally:
            end.set()
        results = [worker.result() for worker in workers]
        elapsed = time.monotonic() - start
        after = snapshot(pid)
    cpu, child_cpu, write_bytes, writes = [b - a for a, b in zip(before, after)]
    by_kind = {}
    for kind in sorted(set(names)):
        samples, failures = [], Counter()
        for name, latencies, errors in results:
            if name == kind:
                samples.extend(latencies)
                failures.update(errors)
        by_kind[kind] = summarize(samples, failures, elapsed)
    total = sum(row["ok"] for row in by_kind.values())
    return {"requests": by_kind, "load_pairs": pairs, "elapsed_s": round(elapsed, 4),
            "rss_start_mib": round(initial / 2**20, 3), "rss_peak_mib": round(peak / 2**20, 3),
            "server_cpu_s": round(cpu, 4), "children_cpu_s": round(child_cpu, 4),
            "cpu_us_per_success_including_children": round(1e6 * (cpu + child_cpu) / total, 2),
            "write_bytes": write_bytes, "write_syscalls": writes}


def log_probe(binary):
    # Fail before touching a DB. The invalid path is also a synthetic redaction marker.
    marker = secrets.token_hex(32)
    samples = []
    with tempfile.TemporaryDirectory() as root:
        path = Path(root) / "record"
        with path.open("wb") as target, open("/dev/full", "wb", buffering=0) as broken:
            for i in range(6):
                before = resource.getrusage(resource.RUSAGE_CHILDREN)
                result = subprocess.run([binary, "serve"], env={"RF_DATA": marker, "RF_SESSION_KEY": marker},
                                        cwd=root, stdout=target if i < 5 else broken, stderr=subprocess.PIPE,
                                        timeout=5)
                after = resource.getrusage(resource.RUSAGE_CHILDREN)
                check(result.returncode > 0 and marker.encode() not in result.stderr,
                      "Unexpected failure exit or private stderr")
                samples.append((after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime) * 1e6)
        payload = path.read_bytes()
        check(marker.encode() not in payload, "Private marker in failed-start diagnostics")
        rows = [json.loads(line) for line in payload.splitlines()]
        check(len(rows) == 5 and all(row.get("level") == "ERROR" and row.get("code") == "forge.service.failed"
              and row.get("causes") == [] and isinstance(row.get("timestamp_ms"), int)
              and set(row) == {"code", "timestamp_ms", "level", "causes"} for row in rows),
              "Unexpected failure records")
        return {"starts": 5, "stdout_bytes": len(payload), "failed_start_median_cpu_us":
                round(statistics.median(samples[:5]), 2), "full_sink_failed_closed": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--seconds", type=int, default=10, choices=range(1, 301), metavar="N")
    parser.add_argument("--rounds", type=int, default=3, choices=range(1, 21), metavar="N")
    parser.add_argument("--pairs", type=int, default=2, choices=range(1, 33), metavar="N")
    parser.add_argument("--tls", action="store_true")
    parser.add_argument("--check-burst", action="store_true", help="Check 32 simultaneous history reads after timing")
    parser.add_argument("--check-writes", action="store_true", help="Check bounded issue writes on the candidate")
    args = parser.parse_args()
    binaries = {"candidate": args.binary.resolve(strict=True)}
    if args.baseline:
        binaries["baseline"] = args.baseline.resolve(strict=True)
    info = {"platform": platform.platform(), "cpus": sorted(os.sched_getaffinity(0)), "tls": args.tls,
            "seconds": args.seconds, "pairs": args.pairs, "rounds": args.rounds,
            "sha256": {label: sha256(binary.read_bytes()).hexdigest() for label, binary in binaries.items()},
            "log": log_probe(binaries["candidate"])}
    print(json.dumps(info), flush=True)
    failed = False
    for repeat in range(args.rounds):
        order = list(binaries.items())
        for label, binary in (order if repeat % 2 == 0 else reversed(order)):
            with tempfile.TemporaryDirectory(prefix="forge-workers-") as directory:
                root = Path(directory).resolve()
                with serve(binary, root, args.tls) as (pid, password, factory):
                    cookie, mcp, runner, claim = prepare(root, password)
                    requests = paths(cookie, mcp, runner)
                    for name, request in requests.items():
                        check(once(factory, name, request) == "ok", f"Warmup failed for {name}")
                    for pairs in (0, args.pairs):
                        result = measure(pid, factory, requests, args.seconds, pairs)
                        print(json.dumps({"repeat": repeat + 1, "binary": label, "claim_ms": round(claim, 4),
                                          **result}), flush=True)
                        failed |= any(row["errors"] for row in result["requests"].values())
                    if args.check_burst:
                        check_burst(factory, requests)
                    runner_post("finish?id=1&attempt=1&success=1", 204, runner)
                    if args.check_writes and label == "candidate":
                        check_issue_writes(root, factory, cookie)
    if failed:
        raise SystemExit("One or more requests failed, inspect the error counts")


if __name__ == "__main__":
    main()
