#!/usr/bin/env python3
"""One RattleForge Actions slot. Run this client on a separately managed runner host."""

import argparse
import codecs
import getpass
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import platform
import selectors
import signal
import ssl
import stat
import subprocess
import sys
import threading
import time
import warnings
from urllib.parse import urlencode, urlsplit


TOKEN = re.compile(r"fat1_[A-Za-z0-9_-]{32}")
NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")
INPUT_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,47}")
METADATA = ("id", "attempt", "owner", "name", "branch", "oid", "label")
INPUT_LIMITS = {"env": 16, "secrets": 8}
FIELDS = set(METADATA) | set(INPUT_LIMITS)
CHUNK = 8192
LOG_LIMIT = 64 * 1024 * 1024
# Allow JSON escaping for all input values and the encoded pipeline.
MAX_REPLY = 256 * 1024
HEARTBEAT = 20
HTTP_TIMEOUT = 8


class Failure(Exception):
    """Only fixed diagnostics and status codes may reach the service log."""


class Unavailable(Failure):
    """The result of the last request may be unknown. Never replay it."""


def origin(value):
    if not value.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise Failure("Expected an HTTPS origin")
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:
        raise Failure("Invalid server address") from None
    if (url.scheme != "https" or not host or url.path not in ("", "/")
            or any(c in value for c in "@?#\\%") or url.netloc.endswith(":")
            or not re.fullmatch(r"[a-z0-9:.-]+", host) or port == 0):
        raise Failure("Expected an HTTPS origin without credentials or a path")
    authority = f"[{host}]" if ":" in host else host
    if url.netloc.lower() != authority + (f":{port}" if port else ""):
        raise Failure("Invalid HTTPS authority")
    return host, port or 443


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Failure("Duplicate JSON field")
        result[key] = value
    return result


def document(raw):
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise Failure("Invalid JSON document") from None
    if type(data) is not dict:
        raise Failure("Expected a JSON object")
    return data


def validate_job(job):
    if type(job) is not dict or set(job) not in (FIELDS, FIELDS | {"pipeline"}) or ("pipeline" in job and type(job["pipeline"]) is not str):
        raise Failure("Invalid job fields")
    if "pipeline" in job and len(job["pipeline"].encode("utf-8")) > 8192:
        raise Failure("Pipeline too large")
    for field in ("id", "attempt"):
        if type(job[field]) is not int or not 1 <= job[field] <= 2**63 - 1:
            raise Failure("Invalid job identifier")
    for field in METADATA[2:]:
        if type(job[field]) is not str:
            raise Failure("Invalid job metadata")
    branch = job["branch"]
    try:
        size = len(branch.encode("utf-8"))
    except UnicodeError:
        raise Failure("Invalid branch encoding") from None
    if (not 1 <= size <= 1024 or branch in ("HEAD", "@") or branch.startswith("-")
            or branch.endswith(".") or ".." in branch or "@{" in branch
            or any(ord(c) <= 32 or ord(c) == 127 or c in "~^:?*[\\" for c in branch)
            or any(not p or p.startswith(".") or p.endswith(".lock") for p in branch.split("/"))):
        raise Failure("Invalid job branch")
    if (not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,38}", job["owner"])
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,59}", job["name"])
            or ".." in job["name"] or job["name"].lower().endswith(".git")
            or not NAME.fullmatch(job["label"])
            or not re.fullmatch(r"[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?", job["oid"])
            or not job["oid"].strip("0")):
        raise Failure("Invalid job metadata")
    for field, limit in INPUT_LIMITS.items():
        inputs = job[field]
        if type(inputs) is not dict or len(inputs) > limit:
            raise Failure("Invalid job input map")
        for key, value in inputs.items():
            if (type(key) is not str or not INPUT_NAME.fullmatch(key) or type(value) is not str
                    or not value or any(ord(c) < 32 or ord(c) == 127 for c in value)):
                raise Failure("Invalid job input")
            try:
                if len(value.encode("utf-8")) > 1024:
                    raise Failure("Job input too large")
            except UnicodeError:
                raise Failure("Invalid job input encoding") from None
    if job["env"].keys() & job["secrets"].keys():
        raise Failure("Duplicate job input")
    return job


def alarm(_signum, _frame):
    raise TimeoutError


class Client:
    def __init__(self, address, ca_file=None):
        self.host, self.port = origin(address)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        if ca_file:
            self.context.load_verify_locations(cafile=ca_file)
        else:
            self.context.load_default_certs()
        self.token = None

    def post(self, operation, params=None, body=b""):
        if operation not in {"register", "claim", "heartbeat", "log", "finish", "job-token", "api-token"}:
            raise Failure("Unknown runner operation")
        path = "/_runner/" + operation
        if params:
            path += "?" + urlencode(params)
        headers = {"Accept": "application/json", "Connection": "close"}
        if operation == "register":
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            if not self.token:
                raise Failure("Missing runner credential")
            headers["Authorization"] = "Bearer " + self.token
            if operation == "log":
                headers["Content-Type"] = "text/plain; charset=utf-8"
        # Direct HTTPS only. http.client never follows redirects or reads
        # proxy credentials from the environment. Bound the whole exchange
        # as well as each individual blocking socket operation.
        conn = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=HTTP_TIMEOUT)
        try:
            if hasattr(signal, "setitimer"):
                signal.setitimer(signal.ITIMER_REAL, HTTP_TIMEOUT)
            conn.request("POST", path, body=body, headers=headers)
            res = conn.getresponse()
            if res.status == 204 and operation != "register":
                return None
            if res.status == 200 and operation in ("register", "claim", "job-token", "api-token"):
                if res.headers.get_content_type() != "application/json":
                    raise Failure("Expected a JSON response")
                raw = res.read(MAX_REPLY + 1)
                if len(raw) > MAX_REPLY:
                    raise Failure("Runner response too large")
                if res.length not in (0, None):
                    raise Unavailable("Incomplete runner response")
                return document(raw)
            if res.status == 429 or res.status >= 500 or (
                    operation in ("heartbeat", "log", "finish") and res.status in (404, 409, 410)):
                raise Unavailable(f"{operation} returned HTTP {res.status}")
            raise Failure(f"{operation} returned HTTP {res.status}")
        except ssl.SSLCertVerificationError:
            raise Failure("Server certificate verification failed") from None
        except (OSError, http.client.HTTPException):
            raise Unavailable(f"{operation} connection failed") from None
        finally:
            if hasattr(signal, "setitimer"):
                signal.setitimer(signal.ITIMER_REAL, 0)
            conn.close()


def private_windows_path(path):
    # A Windows mode bit cannot tell us whether another account can read a
    # file. Check the owner and every allowed ACE including inherited entries.
    script = """
    $ErrorActionPreference = 'Stop'
    $p = Get-Item -Force -LiteralPath $env:RF_PRIVATE
    if ($p.Attributes -band [IO.FileAttributes]::ReparsePoint) {exit 1}
    $acl = Get-Acl -LiteralPath $p.FullName
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $me) {exit 1}
    $allowed = @($me, 'S-1-5-18', 'S-1-5-32-544')
    foreach ($a in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
      if ($a.AccessControlType -eq 'Allow' -and $a.IdentityReference.Value -notin $allowed) {exit 1}
    }
    """
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
                            env={**os.environ, "RF_PRIVATE": str(path)}, timeout=10,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise Failure("Use a private worker directory with a restricted ACL")


def credential_path(path):
    if not path.is_absolute() or path.parent.resolve(strict=True) != path.parent:
        raise Failure("Use an absolute token path without symlinks")
    if os.name == "nt":
        return private_windows_path(path.parent)
    info = path.parent.stat()
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise Failure("Token directory must be owned by this user with mode 0700")


def register(client, path, name, code):
    if not NAME.fullmatch(name) or not TOKEN.fullmatch(code):
        raise Failure("Invalid runner name or registration code")
    credential_path(path)
    # Reserve the destination before consuming a single-use code. Never
    # replace a registration, including one created by a simultaneous client.
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError:
        raise Failure("Token file already exists") from None
    try:
        with os.fdopen(fd, "wb") as target:
            if os.name == "nt":
                private_windows_path(path)
            else:
                os.fchmod(fd, 0o600)
            body = urlencode({"code": code, "name": name}).encode("ascii")
            result = client.post("register", body=body)
            if (type(result) is not dict or set(result) != {"token", "confirmation"}
                    or any(type(v) is not str or not TOKEN.fullmatch(v) for v in result.values())
                    or result["token"] == result["confirmation"]):
                raise Failure("Invalid registration response")
            record = {"host": client.host, "port": client.port, "token": result["token"]}
            target.write(json.dumps(record).encode("ascii") + b"\n")
            target.flush()
            os.fsync(fd)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return result["confirmation"]


def register_interactive(client, path, name):
    # Check the controlling terminal before consuming a one-time code. The
    # approval code must never go to redirected stdout or a service log.
    try:
        terminal = open("CONOUT$" if os.name == "nt" else "/dev/tty", "w", encoding="ascii")
    except OSError:
        raise Failure("Registration requires a private interactive terminal") from None
    with terminal:
        if not terminal.isatty():
            raise Failure("Registration requires a private interactive terminal")
        if sys.stdin.isatty():
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                try:
                    code = getpass.getpass("One-time registration code: ", stream=terminal)
                except getpass.GetPassWarning:
                    raise Failure("Cannot disable terminal echo") from None
        else:
            code = sys.stdin.buffer.readline(128).decode("ascii").rstrip("\r\n")
        confirmation = register(client, path, name, code)
        print("Awaiting approval. Give this one-time code privately to the project owner:",
              confirmation, file=terminal, flush=True)


def authenticate(client, path):
    credential_path(path)
    if os.name == "nt":
        private_windows_path(path)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 1 <= info.st_size <= 1024
                or (os.name != "nt" and (info.st_uid != os.geteuid()
                                         or stat.S_IMODE(info.st_mode) != 0o600))):
            raise Failure("Expected an owned, private regular token file with mode 0600")
        raw = source.read(1025)
        if len(raw) != info.st_size:
            raise Failure("Invalid token file size")
    record = document(raw)
    if (set(record) != {"host", "port", "token"} or record["host"] != client.host
            or record["port"] != client.port or not isinstance(record["token"], str)
            or not TOKEN.fullmatch(record["token"])):
        raise Failure("Invalid token file or different server")
    client.token = record["token"]


class JobFailure(Exception):
    """Fixed public diagnostics for an executor failure."""


class Lease:
    def __init__(self, client, job):
        self.client = client
        self.params = {"id": job["id"], "attempt": job["attempt"]}
        self.protected = bool(job["secrets"])
        self.next_beat = 0.0
        self.next_flush = time.monotonic() + 1
        self.offset = 0
        self.pending = bytearray()
        self.tail = bytearray()
        self.truncated = False
        self.masker = None
        self._file_token = None
        self.download_only = False
        self.api_claim = False

    def _credential(self, operation, **options):
        result = self.client.post(operation, dict(self.params, **options))
        if (type(result) is not dict or set(result) != {"token"}
                or not isinstance(result["token"], str) or not TOKEN.fullmatch(result["token"])):
            raise Failure("Invalid job credential")
        return result["token"]

    def file_token(self):
        if self.protected and not self.download_only:
            raise Failure("Protected jobs cannot use file transfers")
        if self._file_token is None:
            self._file_token = self._credential("job-token", **({"readonly": 1} if self.protected else {}))
        return self._file_token

    def release_token(self):
        if not self.api_claim or not self.protected:
            raise Failure("Release credential not authorized")
        return self._credential("api-token", scope="release")

    @property
    def logs_enabled(self):
        return not self.protected or self.masker is not None

    def heartbeat(self):
        now = time.monotonic()
        if now >= self.next_beat:
            self.client.post("heartbeat", self.params)
            self.next_beat = now + HEARTBEAT

    def flush(self, force=False):
        self.heartbeat()
        if not self.logs_enabled:
            return
        while self.pending and (force or len(self.pending) >= CHUNK or time.monotonic() >= self.next_flush):
            self.heartbeat()
            end = min(len(self.pending), CHUNK)
            while end < len(self.pending) and self.pending[end] & 0xC0 == 0x80:
                end -= 1
            params = dict(self.params, offset=self.offset)
            if self.masker is not None:
                params["masked"] = 1
            self.client.post("log", params, bytes(self.pending[:end]))
            self.offset += end
            del self.pending[:end]
            self.next_flush = time.monotonic() + 1

    def append(self, text, *, final=False):
        if not self.logs_enabled:
            return
        if self.masker is not None:
            data = self.masker.feed(text, final=final).encode("utf-8")
        else:
            data = "".join(c if c in "\n\t" or c.isprintable() else " " for c in text).encode("utf-8")
        # Stream the head and keep a bounded tail for final diagnostics and
        # output markers. A noisy process must keep running and draining its pipe.
        reserve = min(65536, LOG_LIMIT // 4)
        free = max(0, LOG_LIMIT - reserve - 192 - self.offset - len(self.pending))
        if not self.tail and len(data) <= free:
            self.pending.extend(data)
            return
        if not self.tail:
            cut = free
            while cut and data[cut] & 0xC0 == 0x80:
                cut -= 1
            self.pending.extend(data[:cut])
            data = data[cut:]
        self.tail.extend(data)
        if len(self.tail) > reserve:
            self.truncated = True
            del self.tail[:-reserve]

    def finish(self, success, reason=""):
        if self.truncated:
            # Tabs prevent a broken line from becoming a valid output directive.
            # Do not synthesize arbitrary text on the masked channel.
            self.pending.extend(b"\t\n\t" if self.protected else b"\t[log output limit reached, middle omitted]\n\t")
            self.pending.extend(self.tail.decode("utf-8", "ignore").encode("utf-8"))
        else:
            self.pending.extend(self.tail)
        self.tail.clear()
        if reason and not self.protected:
            self.pending.extend(("\n" + reason + "\n").encode("ascii")[:128])
        self.flush(force=True)
        self.heartbeat()
        self.client.post("finish", dict(self.params, success=int(success)))


def executor_path(path):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise Failure("Executor must be an absolute path without symlinks")
    meta = path.stat()
    if (not stat.S_ISREG(meta.st_mode) or not os.access(path, os.X_OK)
            or meta.st_uid not in (0, os.geteuid()) or meta.st_mode & 0o022):
        raise Failure("Executor must be trusted, executable and not writable by other users")


def kill_group(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def execute(path, job, lease, timeout):
    # This operator-owned adapter is the entire command line. The adapter,
    # not this client, provisions and removes the isolated workload.
    validate_job(job)
    if lease.protected != bool(job["secrets"]):
        raise Failure("Inconsistent job protection")
    if "pipeline" in job and "api_scope" in json.loads(job["pipeline"]):
        # The server refuses *all* log writes for a release job. Even an
        # operator policy mismatch must be reported by finish alone.
        lease.protected = True
        if not lease.api_claim:
            raise JobFailure("Release API requires explicit pipeline opt-in")
    if isinstance(path, dict):
        import native_executor
        try:
            return native_executor.execute(path, job, lease, timeout)
        except (native_executor.Rejected, subprocess.SubprocessError) as error:
            raise JobFailure(str(error) if isinstance(error, native_executor.Rejected)
                             else "Executor process failed") from None
    metadata = {field: job[field] for field in METADATA}
    if "pipeline" in job:
        metadata["pipeline"] = job["pipeline"]
    payload = (json.dumps(metadata, ensure_ascii=False) + "\n").encode("utf-8")
    if len(payload) > 4096:
        raise JobFailure("Job description too large")
    executor_path(path)
    # Pass exact UTF-8 bytes even under a non-UTF-8 locale. Prefixes prevent
    # job inputs from setting loader, interpreter or credential variables.
    inputs = {
        b"RF_INPUT_" + key.encode("ascii"): value.encode("utf-8")
        for field in INPUT_LIMITS for key, value in job[field].items()
    }
    proc = subprocess.Popen(
        [str(path)], shell=False, env=inputs, cwd="/", close_fds=True, start_new_session=True,
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL if lease.protected else subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0, umask=0o077,
    )
    # This independent timer also fires while HTTPS is blocked. Do not reap
    # the group leader until the timer has stopped and the group is closed.
    timer = threading.Timer(timeout, kill_group, (proc.pid,))
    end = time.monotonic() + timeout
    try:
        timer.start()
        with proc.stdin:
            if proc.stdin.write(payload) != len(payload):
                raise JobFailure("Incomplete executor input")
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        with selectors.DefaultSelector() as selector:
            eof = proc.stdout is None
            if not eof:
                selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                if time.monotonic() >= end:
                    raise JobFailure("Executor timed out")
                lease.flush()
                if eof:
                    status = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                    if status is not None:
                        if status.si_code != os.CLD_EXITED or status.si_status != 0:
                            raise JobFailure("Executor failed")
                        return
                    time.sleep(0.25)
                    continue
                if selector.select(0.25):
                    data = os.read(proc.stdout.fileno(), CHUNK)
                    lease.append(decoder.decode(data, final=not data))
                    if not data:
                        selector.unregister(proc.stdout)
                        eof = True
    finally:
        timer.cancel()
        if timer.ident is not None:
            timer.join()
        kill_group(proc.pid)
        proc.stdin.close()
        if proc.stdout is not None:
            proc.stdout.close()
        proc.wait()


def benchmark_context(job):
    """Only public hardware characteristics. Never include a host name or token."""
    spec = json.loads(job["pipeline"])
    model = "unknown"
    try:
        with open("/proc/cpuinfo", encoding="ascii", errors="replace") as info:
            for line in info:
                key, _, value = line.partition(":")
                if key.strip() == "model name":
                    model = " ".join(value.split())[:96]
                    break
    except OSError:
        pass
    system = platform.uname()
    affinity = sorted(os.sched_getaffinity(0)) if hasattr(os,"sched_getaffinity") else []
    limits = []
    for key in ("cpu.max", "memory.max"):
        try:
            limits.append((Path("/sys/fs/cgroup") / key).read_text(encoding="ascii").strip()[:48])
        except OSError:
            limits.append("unknown")
    # Hash ordinary parameters and placement for equality without displaying their values.
    parameters = [job["label"], spec["inputs"], job["env"], affinity, limits]
    stamp = hashlib.sha256(json.dumps(parameters, sort_keys=True).encode()).hexdigest()
    return {"arch": system.machine, "kernel": system.release[:64], "model": model, "cpus": len(affinity),
            "memory": spec["memory"], "cpu": spec["cpu"], "match": stamp}


def once(client, path, timeout, *, allow_secrets=False, pipelines=False):
    protected_claim = path is not None and allow_secrets
    flags = {"protected": 1, "multi": 1} if protected_claim else {}
    if pipelines and path is not None:
        flags["pipeline"] = 1
        if isinstance(path, dict) and path["executor"] == "docker" and path.get("api_scopes") == ["release"]:
            flags["api"] = 1
    job = client.post("claim", flags or None)
    if job is None:
        return None
    validate_job(job)
    lease = Lease(client, job)
    lease.api_claim = bool(flags.get("api"))
    if lease.protected and not protected_claim:
        # A server violating the opt-in must not cause repeated failed claims.
        try:
            lease.finish(False)
        except Unavailable:
            raise Failure("Unrequested protected job. Failed to confirm rejection") from None
        raise Failure("Received a protected job without explicit opt-in")
    lease.heartbeat()
    try:
        if path is None:
            if job["label"] != "probe":
                raise JobFailure("Probe mode requires the probe label")
            lease.append("Runner channel check passed. No workload executed.\n")
        else:
            execute(path, job, lease, timeout)
            if not lease.protected and "pipeline" in job and "benchmark" in json.loads(job["pipeline"]):
                lease.append("\nRF_CONTEXT " + json.dumps(benchmark_context(job)) + "\n")
    except (ValueError, KeyError, TypeError, RecursionError):
        lease.finish(False, "Invalid pipeline report")
        return False
    except JobFailure as error:
        lease.finish(False, str(error))
        return False
    except OSError:
        lease.finish(False, "Executor I/O failed")
        return False
    # Protocol errors propagate without a second write. An ambiguous log
    # append or stale lease must never turn into a reported success.
    lease.finish(True)
    return True


def work(client, path, timeout, single, *, allow_secrets=False, pipelines=False):
    if path is not None and not isinstance(path, dict):
        executor_path(path)
    while True:
        try:
            result = once(client, path, timeout, allow_secrets=allow_secrets, pipelines=pipelines)
        except Unavailable as error:
            if single:
                raise
            print(f"{error}. Waiting before the next claim.", file=sys.stderr, flush=True)
            time.sleep(10)
            continue
        if single:
            print("No job available" if result is None else "Job succeeded" if result else "Job failed")
            return 1 if result is False else 0
        if result is None:
            time.sleep(5)


def stop(_signum, _frame):
    raise KeyboardInterrupt


def native_module():
    # Python -I omits the trusted installation path. Never import from
    # the working directory or a project checkout.
    if sys.flags.isolated and not getattr(sys, "frozen", False):
        sys.path.append(str(Path(__file__).resolve().parent))
    import native_executor
    return native_executor


def main():
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        # The bootloader's private DLL directory also affects subprocesses.
        # Git and PowerShell must load their own system libraries.
        import ctypes
        if not ctypes.windll.kernel32.SetDllDirectoryW(None):
            raise Failure("Could not restore the system DLL search path")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", help="trusted server, e.g. https://forge.example")
    parser.add_argument("--token-file", type=Path, help="absolute credential path")
    parser.add_argument("--ca-file", help="trusted private CA bundle instead of system roots")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("register", help="read a one-time code from the terminal or stdin")
    setup.add_argument("--name", required=True)
    commands.add_parser("probe", help="claim one probe-labelled job and test the channel")
    commands.add_parser("self-test", help="check the local native shell, Git and bundled modules offline")
    run = commands.add_parser("run", help="serve one executor slot", allow_abbrev=False)
    mode = run.add_mutually_exclusive_group(required=True)
    mode.add_argument("--executor", type=Path, help="absolute trusted Linux adapter path")
    mode.add_argument("--profile", type=Path, help="private operator profile for Docker or native shell")
    run.add_argument("--timeout", type=int, default=600, help="executor deadline in seconds (1..86400)")
    run.add_argument("--once", action="store_true", help="claim at most one assignment")
    run.add_argument("--pipelines", action="store_true", help="accept named pipeline jobs with a compatible executor")
    run.add_argument("--allow-secrets", action="store_true",
                     help="accept protected jobs and pass their inputs to the trusted executor")
    args = parser.parse_args()
    if hasattr(signal, "SIGALRM"):
        signal.signal(signal.SIGALRM, alarm)
    signal.signal(signal.SIGTERM, stop)
    if args.command == "self-test":
        native = native_module()
        try:
            native.self_test()
        except native.Rejected as error:
            raise Failure(str(error)) from None
        print("Native shell, Git and runner modules ready")
        return 0
    if not args.origin or not args.token_file:
        parser.error("--origin and --token-file are required for server commands")
    client = Client(args.origin, args.ca_file)
    if args.command == "register":
        register_interactive(client, args.token_file, args.name)
        return 0
    authenticate(client, args.token_file)
    if args.command == "probe":
        return work(client, None, 0, True)
    if not 1 <= args.timeout <= 86400:
        raise Failure("Executor timeout must be between 1 and 86400 seconds")
    target = args.executor
    if args.profile:
        native_executor = native_module()
        try:
            target = native_executor.read_profile(args.profile, args.origin, private_windows_path)
        except native_executor.Rejected as error:
            raise Failure(str(error)) from None
    elif sys.platform != "linux":
        raise Failure("Use --profile for a native worker outside Linux")
    return work(client, target, args.timeout, args.once, allow_secrets=args.allow_secrets, pipelines=args.pipelines)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Failure as error:
        print(error, file=sys.stderr)
        sys.exit(1)
    except (OSError, EOFError, UnicodeError):
        print("Runner configuration or local I/O error", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
