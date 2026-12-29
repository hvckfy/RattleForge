#!/usr/bin/python3 -I
"""Operator-side adapter for a single RattleForge assignment on Linux."""

import base64
import io
import json
import math
import os
from pathlib import Path
import re
import resource
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


CONFIG = Path("/etc/rattleforge-runner/executor.json")
ROOTFS = Path("/opt/rattleforge-runner/rootfs")
BWRAP = Path("/usr/bin/bwrap")
GIT = "/usr/bin/git"
WORKFLOW = ".rattleforge/workflow.sh"
MIB = 1024 * 1024
MAX_FILES = 4096
MAX_SOURCE = 32 * MIB
MAX_TREE = 2 * MIB
JOB_FIELDS = {"id", "attempt", "owner", "name", "branch", "oid", "label"}
LOGIN = re.compile(r"[a-z0-9][a-z0-9_-]{0,38}")
PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,59}")
INPUT = re.compile(r"[A-Z][A-Z0-9_]{0,47}")
OID = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?")


class Rejected(Exception):
    """Deliberately carries no untrusted fields, credentials or command output."""


def require(condition):
    if not condition:
        raise Rejected()


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def document(stream, limit):
    raw = stream.read(limit + 1)
    require(len(raw) <= limit)
    result = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(type(result) is dict)
    return result


def valid_branch(name):
    return (type(name) is str and 1 <= len(name.encode("utf-8")) <= 1024
            and name not in ("HEAD", "@") and not name.startswith("-") and not name.endswith(".")
            and ".." not in name and "@{" not in name
            and not any(ord(c) <= 32 or ord(c) == 127 or c in "~^:?*[\\" for c in name)
            and all(part and not part.startswith(".") and not part.endswith(".lock")
                    for part in name.split("/")))


def assignment(stream):
    job = document(stream, 4096)
    require(set(job) in (JOB_FIELDS, JOB_FIELDS | {"pipeline"}))
    if "pipeline" in job:
        spec = json.loads(job["pipeline"], object_pairs_hook=unique)
        fields = {"run", "historical", "tag", "cpu", "memory", "timeout", "inputs"}
        require(type(spec) is dict and set(spec) in (fields, fields | {"benchmark"}))
        if "benchmark" in spec:
            bench = spec["benchmark"]
            require(type(bench) is dict and set(bench) == {"results", "repeats"})
            require(type(bench["results"]) is str and
                    re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}\.json", bench["results"]))
            require(type(bench["repeats"]) is int and 1 <= bench["repeats"] <= 15)
        require(type(spec["historical"]) is bool and type(spec["tag"]) is bool and type(spec["run"]) is str and 0 < len(spec["run"]) <= 512)
        for key, cap in (("cpu", 180), ("memory", 512), ("timeout", 300)):
            require(type(spec[key]) is int and 1 <= spec[key] <= cap)
        require(type(spec["inputs"]) is dict and len(spec["inputs"]) <= 8)
        for key, value in spec["inputs"].items():
            require(INPUT.fullmatch(key) and type(value) is str and len(value) <= 128 and chr(0) not in value)
        job["pipeline"] = spec
    for key in ("id", "attempt"):
        require(type(job[key]) is int and 1 <= job[key] < 2**63)
    for key in JOB_FIELDS - {"id", "attempt"}:
        require(type(job[key]) is str)
    require(LOGIN.fullmatch(job["owner"]) and PROJECT.fullmatch(job["name"]))
    require(".." not in job["name"] and not job["name"].lower().endswith(".git"))
    require(valid_branch(job["branch"]) and re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", job["label"]))
    job["oid"] = job["oid"].lower()
    require(OID.fullmatch(job["oid"].encode("ascii")) and job["oid"].strip("0"))
    return job


def trusted_directory(directory):
    for path in (directory, *directory.parents):
        meta = path.lstat()
        require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0 and not meta.st_mode & 0o022)


def configuration():
    trusted_directory(CONFIG.parent)
    fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1)
        mode = stat.S_IMODE(meta.st_mode)
        require((meta.st_uid == 0 and meta.st_gid == os.getegid() and mode in (0o440, 0o640))
                or (meta.st_uid == os.geteuid() and mode in (0o400, 0o600)))
        return document(stream, 65536)


def authorize(config, job, environ):
    require(set(config) == {"origin", "projects"} and type(config["projects"]) is dict)
    origin = config["origin"]
    require(type(origin) is str and re.fullmatch(r"https://[A-Za-z0-9.-]{1,253}(?::[0-9]{1,5})?", origin))
    require(urlsplit(origin).port != 0)
    project = job["owner"] + "/" + job["name"]
    rule = config["projects"].get(project)
    require(type(rule) is dict and set(rule) == {"login", "token", "label", "inputs", "input_branches"})
    require(job["label"] == rule["label"])
    require(type(rule["login"]) is str and LOGIN.fullmatch(rule["login"]))
    require(type(rule["token"]) is str and re.fullmatch(r"fat1_[A-Za-z0-9_-]{32}", rule["token"]))
    names, branches = rule["inputs"], rule["input_branches"]
    require(type(names) is list and all(type(n) is str and INPUT.fullmatch(n) for n in names))
    require(type(branches) is list and all(valid_branch(branch) for branch in branches))
    allowed_ref = ("refs/tags/" if job.get("pipeline",{}).get("tag") else "") + job["branch"]
    inputs = {}
    for name, value in environ.items():
        if not name.startswith(b"RF_INPUT_"):
            continue
        require(name[9:].decode("ascii") in names and allowed_ref in branches)
        require(1 <= len(value) <= 1024 and all(b >= 32 and b != 127 for b in value))
        value.decode("utf-8")
        inputs[name] = value
    require(len(inputs) <= 17)
    credential = (rule["login"] + ":" + rule["token"]).encode("ascii")
    header = "Authorization: Basic " + base64.b64encode(credential).decode("ascii")
    return origin + "/" + project + ".git", header, inputs


def limit_resources():
    # Descendants inherit hard limits. The service also needs aggregate
    # memory, CPU, PID and temporary-volume limits for the whole worker.
    for kind, maximum in (
        (resource.RLIMIT_CORE, 0), (resource.RLIMIT_AS, 512 * MIB),
        (resource.RLIMIT_CPU, 180), (resource.RLIMIT_NPROC, 64),
        (resource.RLIMIT_NOFILE, 256), (resource.RLIMIT_FSIZE, 40 * MIB),
    ):
        soft, hard = resource.getrlimit(kind)
        cap = min([maximum] + [n for n in (soft, hard) if n != resource.RLIM_INFINITY])
        resource.setrlimit(kind, (cap, cap))


def git(directory, *args, data=b"", auth=None, limit=1024):
    env = {
        "PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(directory),
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "https", "GIT_TERMINAL_PROMPT": "0",
        "GIT_NO_REPLACE_OBJECTS": "1", "TMPDIR": str(directory),
    }
    if auth is not None:
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.extraHeader",
                   GIT_CONFIG_VALUE_0=auth)
    argv = [GIT, "-c", "core.hooksPath=/dev/null", "-c", "fetch.fsckObjects=true",
            "-c", "http.sslVerify=true", "-c", "http.followRedirects=false",
            "-c", "credential.helper=", "-c", "protocol.version=0", *args]
    with tempfile.TemporaryFile(dir=directory) as output:
        subprocess.run(argv, cwd=directory, env=env, input=data, stdout=output,
                       stderr=subprocess.DEVNULL, check=True, timeout=60, close_fds=True)
        output.seek(0)
        result = output.read(limit + 1)
        require(len(result) <= limit)
        return result


def tree_entries(tree, width, legacy=True):
    # Refuse symlinks, submodules and ambiguous paths. Use a fresh directory
    # and exclusive writes. Blob names never become Git options or commands.
    require(len(tree) <= MAX_TREE and tree.endswith(b"\0") and tree.count(b"\0") <= MAX_FILES)
    entries = []
    seen = set()
    for row in tree[:-1].split(b"\0"):
        meta, raw = row.split(b"\t", 1)
        mode, kind, oid = meta.split(b" ")
        require(kind == b"blob" and mode in (b"100644", b"100755"))
        require(len(oid) == width and OID.fullmatch(oid))
        require(len(raw) <= 2048 and raw.count(b"/") < 64)
        name = os.fsdecode(raw)
        require(all(p not in ("", ".", "..") and p.lower() != ".git" for p in name.split("/")))
        require(name not in seen)
        seen.add(name)
        entries.append((name, oid, mode == b"100755"))
    require(not legacy or WORKFLOW in seen)
    return entries


def materialize(src, entries, batch):
    remaining = MAX_SOURCE
    for name, oid, executable in entries:
        identity, kind, length = batch.readline(128).split(b" ")
        require(identity == oid and kind == b"blob" and length.endswith(b"\n") and length[:-1].isdigit())
        size = int(length)
        require(size <= remaining)
        remaining -= size
        blob = batch.read(size)
        require(len(blob) == size and batch.read(1) == b"\n")
        target = src / name
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with target.open("xb") as file:
            file.write(blob)
        target.chmod(0o700 if executable else 0o600)
    require(not batch.read(1))


def snapshot(directory, src, job, url, header):
    oid = job["oid"].encode("ascii")
    algorithm = "sha1" if len(oid) == 40 else "sha256"
    git(directory, "init", "--bare", "--template=", "--quiet", "--object-format=" + algorithm, ".")
    # An empty repository and a single shallow v0 want keep Git's request
    # small. The forge accepts identity encoding only. Never fetch more refs.
    target = "refs/rattleforge/snapshot"
    historical = job.get("pipeline", {}).get("historical", False)
    depth = [] if historical else ["--depth=1"]
    git(directory, "fetch", "--quiet", *depth, "--no-tags", "--no-recurse-submodules",
        "--no-auto-maintenance", "--no-write-fetch-head", url, ("refs/tags/" if job.get("pipeline", {}).get("tag") else "refs/heads/") + job["branch"] + ":" + target,
        auth=header)
    actual = git(directory, "rev-parse", "--verify", target + "^{commit}")
    if historical:
        git(directory, "merge-base", "--is-ancestor", job["oid"], target)
    else:
        require(actual == oid + b"\n")
    tree = git(directory, "ls-tree", "-rz", "--full-tree", job["oid"], limit=MAX_TREE)
    entries = tree_entries(tree, len(oid), "pipeline" not in job)
    ids = b"".join(blob + b"\n" for _, blob, _ in entries)
    blobs = git(directory, "cat-file", "--batch", data=ids, limit=MAX_SOURCE + MAX_FILES * 129)
    materialize(src, entries, io.BytesIO(blobs))


def benchmark_sample(output):
    log, sep, body = output.rpartition(b"\nRF_BENCH_FILE\n")
    require(sep and 0 < len(body) <= 4096)
    sample = document(io.BytesIO(body), 4096)
    require(1 <= len(sample) <= 16)
    for metric, value in sample.items():
        require(re.fullmatch(r"[A-Za-z0-9._-]{1,64}", metric))
        require(type(value) in (int, float) and 0 <= value <= 1e30 and math.isfinite(value))
    return log + b"\nRF_SAMPLE " + json.dumps(sample, separators=(",", ":")).encode("ascii") + b"\n"


def sandbox(src, inputs, spec=None):
    spec = spec or {}
    for kind, maximum in ((resource.RLIMIT_AS, spec.get("memory", 512) * MIB),
                          (resource.RLIMIT_CPU, spec.get("cpu", 180))):
        if spec:
            soft, hard = resource.getrlimit(kind)
            cap = min([maximum] + [v for v in (soft, hard) if v != resource.RLIM_INFINITY])
            resource.setrlimit(kind, (cap, cap))
    for key, value in spec.get("inputs", {}).items():
        inputs[b"RF_PARAM_" + key.encode("ascii")] = value.encode("utf-8")
    # No host root, procfs, Git data or credentials are bound into the job.
    # Only the trusted tool tree, read-only snapshot and fresh scratch mounts
    # are visible. Keep secrets in the child environment, outside argv.
    env = {b"PATH": b"/bin", b"HOME": b"/work", b"LC_ALL": b"C", **inputs}
    bench = spec.get("benchmark")
    shell = 'cp -R /src/. /work/ && exec /bin/sh -ec "$1"'
    if bench:
        # Never bind a host output directory. Read only through the sandbox,
        # discard stale files from the checkout and limit the report to 4 KiB.
        shell = ('cp -R /src/. /work/ && rm -f "$2" && /bin/sh -ec "$1" && '
                 'test -f "$2" && test ! -L "$2" && printf "\\nRF_BENCH_FILE\\n" && head -c 4097 "$2"')
    command = [
        str(BWRAP), "--unshare-user", "--unshare-ipc", "--unshare-pid", "--unshare-net",
        "--unshare-uts", "--unshare-cgroup-try", "--die-with-parent", "--new-session",
        "--disable-userns", "--cap-drop", "ALL",
        "--ro-bind", str(ROOTFS), "/", "--ro-bind", str(src), "/src",
        "--dev", "/dev", "--size", str(32 * MIB), "--tmpfs", "/tmp",
        "--size", str(96 * MIB), "--tmpfs", "/work", "--chdir", "/work",
        "--", "/bin/sh", "-ec", shell, "pipeline", spec.get("run", "exec /bin/sh .rattleforge/workflow.sh"),
    ]
    options = dict(env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   close_fds=True, check=True, timeout=spec.get("timeout", 300))
    if not bench:
        subprocess.run(command, **options)
        return
    command.append(bench["results"])
    # One fresh sandbox per sample. Keep the aggregate output and time limits.
    import time
    deadline = time.monotonic() + options["timeout"]
    remaining = 64000
    for _ in range(bench["repeats"]):
        options["timeout"] = deadline - time.monotonic()
        require(options["timeout"] > 0)
        with tempfile.TemporaryFile() as output:
            subprocess.run(command, stdout=output, **options)
            output.seek(0)
            result = benchmark_sample(output.read(65537))
            require(output.read(1) == b"")
            remaining -= len(result)
            require(remaining >= 0)
            sys.stdout.buffer.write(result)
            sys.stdout.buffer.flush()


def main():
    require(len(sys.argv) == 1 and os.geteuid() != 0 and sys.platform == "linux")
    os.umask(0o077)
    limit_resources()
    trusted_directory(ROOTFS / "bin")
    for path in (BWRAP, ROOTFS / "bin/busybox"):
        meta = path.lstat()
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and not meta.st_mode & 0o6022)
    job = assignment(sys.stdin.buffer)
    url, header, inputs = authorize(configuration(), job, os.environb)
    with tempfile.TemporaryDirectory(prefix="rf-job-", dir="/tmp") as work:
        source = Path(work) / "source"
        store = Path(work) / "objects.git"
        source.mkdir(mode=0o700)
        store.mkdir(mode=0o700)
        snapshot(store, source, job, url, header)
        sandbox(source, inputs, job.get("pipeline"))


if __name__ == "__main__":
    try:
        main()
    except (Rejected, ValueError, OSError, subprocess.SubprocessError, RecursionError, MemoryError):
        sys.exit("RattleForge executor failed")
