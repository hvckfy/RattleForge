"""Opt-in operator policy for trusted Shell and Linux Docker workers.

The server supplies a pinned job, never a choice of host executable, mount,
credential, registry policy or container privilege.
"""

import base64
import codecs
import hashlib
import json
import os
from pathlib import Path
import platform
import queue
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid


MIB = 1024 * 1024
LIMITS = {"cpu": 604800, "cpus": 1024, "memory": 1048576, "disk": 16777216, "timeout": 86400}
INPUT = re.compile(r"[A-Z][A-Z0-9_]{0,47}")
IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9./_:@-]{0,511}")
REQUIRED = {"origin", "project", "label", "refs", "login", "token", "inputs", "executor",
            "network", *LIMITS}
OPTIONAL = {"images", "docker_config", "volumes", "work_root", "path", "masked_logs",
            "api_scopes", "allow_protected_downloads", "systemd_scope", "buildkit", "pull_policy"}
FIELDS = {"run", "historical", "tag", "cpu", "memory", "timeout", "inputs"}
EXTRA = {"image", "network", "cpus", "disk", "downloads", "cache", "artifacts", "api_scope"}
WINDOWS = sys.platform == "win32"


class Rejected(Exception):
    """Only fixed messages, never job parameters or process output."""


def require(condition, reason="Native executor policy rejected the job"):
    if not condition:
        raise Rejected(reason)


def unique(pairs):
    data = {}
    for key, value in pairs:
        require(key not in data, "Duplicate field")
        data[key] = value
    return data


def absolute(value):
    return isinstance(value, str) and Path(value).is_absolute() and "," not in value


def private(path, windows_acl, directory):
    require(path.is_absolute() and path.resolve(strict=True) == path, "Expected a canonical absolute path")
    meta = path.lstat()
    require(stat.S_ISDIR(meta.st_mode) if directory else stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1)
    if WINDOWS:
        windows_acl(path)
    else:
        require(meta.st_uid == os.geteuid() and meta.st_mode & 0o077 == 0,
                "Expected a private worker-owned file or directory")


def validate_builder(builder, windows_acl):
    require(type(builder) is dict and set(builder) == {"address", "context", "ca", "cert", "key"},
            "Invalid BuildKit profile")
    address = builder["address"]
    require(type(address) is str and re.fullmatch(r"tcp://[A-Za-z0-9][A-Za-z0-9.-]{0,252}:[0-9]{1,5}", address)
            and 0 < int(address.rsplit(":", 1)[1]) <= 65535, "Expected a remote BuildKit host and port")
    context = builder["context"]
    require(type(context) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", context),
            "BuildKit context must be a named subdirectory")
    for field in ("ca", "cert", "key"):
        require(absolute(builder[field]))
        private(Path(builder[field]), windows_acl, False)


def read_profile(path, origin, windows_acl):
    private(path.parent, windows_acl, True)
    private(path, windows_acl, False)
    with path.open("rb") as source:
        raw = source.read(65537)
    require(len(raw) <= 65536, "Profile too large")
    try:
        config = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise Rejected("Invalid profile JSON") from None
    require(type(config) is dict and REQUIRED <= config.keys() <= REQUIRED | OPTIONAL,
            "Missing or unknown profile fields")
    require(config["origin"] == origin.rstrip("/"), "Worker origin mismatch")
    kind = config["executor"]
    require(kind in ("shell", "docker") and type(config["network"]) is bool)
    require(all(type(config[k]) is str and config[k] for k in ("project", "label", "login", "token")))
    require(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,38}", config["login"]))
    require(re.fullmatch(r"fat1_[A-Za-z0-9_-]{32}", config["token"]))
    refs = config["refs"]
    require(type(refs) is list and refs and all(type(r) is str and
            r.startswith(("refs/heads/", "refs/tags/")) and "*" not in r for r in refs))
    for key in ("inputs", "volumes"):
        items = config.get(key, [])
        require(type(items) is list and len(items) <= 32 and
                all(type(s) is str and INPUT.fullmatch(s) for s in items))
        require(len(items) == len(set(items)))
    for key, cap in LIMITS.items():
        require(type(config[key]) is int and 1 <= config[key] <= cap)
    if "path" in config:
        require(type(config["path"]) is str and all(absolute(p) for p in config["path"].split(os.pathsep)))
    if "work_root" in config:
        require(absolute(config["work_root"]))
        private(Path(config["work_root"]), windows_acl, True)
    require(not config.get("volumes") or "work_root" in config)
    require(WINDOWS or os.geteuid() != 0, "Use a dedicated non-root worker")
    if "systemd_scope" in config:
        require(sys.platform == "linux" and kind == "shell" and type(config["systemd_scope"]) is bool,
                "systemd scopes require Linux Shell")
    if "buildkit" in config:
        require(kind == "docker" and config["network"] and "api_scopes" not in config,
                "BuildKit requires a dedicated online Docker profile")
        validate_builder(config["buildkit"], windows_acl)
    if "api_scopes" in config:
        require(kind == "docker" and config["api_scopes"] == ["release"], "Invalid API scope")
    require(type(config.get("allow_protected_downloads", False)) is bool)
    if "masked_logs" in config:
        require(kind == "shell" and type(config["masked_logs"]) is bool,
                "Masked logs require a trusted Shell worker")
    if "pull_policy" in config:
        require(kind == "docker" and config["pull_policy"] in ("always", "never"), "Invalid image pull policy")
    if kind == "docker":
        images = config.get("images")
        require(sys.platform == "linux" and type(images) is list and images and
                all(type(image) is str and IMAGE.fullmatch(image) for image in images))
        if "docker_config" in config:
            require(absolute(config["docker_config"]))
            private(Path(config["docker_config"]), windows_acl, True)
    else:
        require("images" not in config and "docker_config" not in config)
        require(config["network"] or sys.platform == "linux", "Offline Shell requires Linux")
    return config


def policy(config, job, timeout):
    require(job["owner"] + "/" + job["name"] == config["project"] and job["label"] == config["label"])
    require((job["env"].keys() | job["secrets"].keys()) <= set(config["inputs"]))
    if "pipeline" in job:
        spec = json.loads(job["pipeline"], object_pairs_hook=unique)
        require(type(spec) is dict and FIELDS <= spec.keys() <= FIELDS | EXTRA, "Unsupported pipeline options")
    else:
        spec = {k: config[k] for k in LIMITS}
        spec.update(tag=False, historical=False, inputs={}, timeout=min(timeout, config["timeout"]),
                    run="& ./.rattleforge/workflow.ps1" if WINDOWS else "exec /bin/sh .rattleforge/workflow.sh")
    require(type(spec["tag"]) is bool and spec["historical"] is False, "Trusted slots require a current tip")
    ref = ("refs/tags/" if spec["tag"] else "refs/heads/") + job["branch"]
    require(ref in config["refs"], "Ref not authorized for this worker")
    require(type(spec["run"]) is str and 0 < len(spec["run"].encode()) <= 512 and "\0" not in spec["run"])
    params = spec["inputs"]
    require(type(params) is dict and len(params) <= 8)
    for key, value in params.items():
        require(INPUT.fullmatch(key) and type(value) is str and len(value.encode()) <= 128 and "\0" not in value)
    for key in LIMITS:
        value = spec.setdefault(key, config[key])
        require(type(value) is int and 1 <= value <= config[key], "Requested resources exceed worker policy")
    require(spec["timeout"] <= timeout, "Job timeout exceeds --timeout")
    network = spec.setdefault("network", config["network"])
    require(type(network) is bool and (not network or config["network"]), "Network disabled by worker")
    if config["executor"] == "docker":
        require(spec.setdefault("image", config["images"][0]) in config["images"], "Image not approved")
    else:
        require("image" not in spec and (network or sys.platform == "linux"), "Offline Shell requires Linux")
        if sys.platform != "linux" and not WINDOWS:
            require(spec["cpus"] == config["cpus"], "Set CPU count on the macOS worker host")
    if "buildkit" in config:
        require(config["executor"] == "docker" and network and not job["secrets"] and "api_scope" not in spec,
                "BuildKit cannot run on offline or protected jobs")
    if "api_scope" in spec:
        require(spec["api_scope"] == "release" and config["executor"] == "docker"
                and config.get("api_scopes") == ["release"] and spec["tag"] and network
                and not job["secrets"], "Release API requires an approved Docker tag job")
    if job["secrets"] or "api_scope" in spec:
        require(not {"cache", "artifacts"} & spec.keys(), "Protected jobs cannot export files or use caches")
        if "downloads" in spec:
            require(spec["tag"] and config.get("allow_protected_downloads") is True
                    and not (config["executor"] == "docker" and job["secrets"]),
                    "Protected downloads not authorized")
    if "downloads" in spec:
        require(type(spec["downloads"]) is list and all(type(i) is int and i > 0 for i in spec["downloads"]))
    return spec, ref


def environment(config, directory):
    home = str(directory)
    env = {"HOME": home, "TMPDIR": home, "TMP": home, "TEMP": home,
           "PATH": config.get("path", os.environ.get("PATH", os.defpath))}
    if WINDOWS:
        system = Path(os.environ["SystemRoot"])
        # Keep the PowerShell profile and module cache local to the job.
        # Only pass machine installation paths, never the operator's profile.
        env.update(SystemRoot=str(system), WINDIR=str(system), USERPROFILE=home,
                   APPDATA=home, LOCALAPPDATA=home,
                   PSModulePath=str(system / "System32/WindowsPowerShell/v1.0/Modules"),
                   ComSpec=str(system / "System32/cmd.exe"))
        for key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "SystemDrive", "PATHEXT"):
            if key in os.environ:
                env[key] = os.environ[key]
    return env


def workspace_bytes(directory, cap, lease=None):
    # The periodic guard is a soft limit. Deploy a quota-backed volume for
    # a hard bound and to account for files outside the work tree.
    total = 0
    scanned = 0
    pending = [directory]
    while pending:
        try:
            listing = os.scandir(pending.pop())
        except (FileNotFoundError, NotADirectoryError):
            continue
        with listing as entries:
            for entry in entries:
                scanned += 1
                if lease and scanned % 1024 == 0:
                    lease.heartbeat()
                try:
                    meta = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                if stat.S_ISDIR(meta.st_mode):
                    pending.append(entry.path)
                elif stat.S_ISREG(meta.st_mode):
                    total += meta.st_size
                    require(total <= cap, "Workspace disk budget exceeded")
    return total


def run(argv, cwd, env, lease, deadline, *, visible=False, capture=False, limits=None, directory=None):
    """Bound the output queue. Continue heartbeats while Git or a job is silent."""
    lease.flush()
    require(time.monotonic() < deadline, "Executor timed out")
    control = None
    if WINDOWS:
        from windows_job import Job
        control = Job(limits)
    try:
        proc = subprocess.Popen(
            argv, cwd=cwd, env=env, close_fds=True, start_new_session=not WINDOWS, bufsize=0,
            stdin=subprocess.PIPE if WINDOWS and limits else subprocess.DEVNULL,
            stdout=subprocess.PIPE if capture or (visible and lease.logs_enabled) else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if visible else subprocess.DEVNULL,
        )
    except BaseException:
        if control:
            control.close()
        raise
    chunks = queue.Queue(maxsize=8)
    done = threading.Event()

    def reader():
        try:
            while not done.is_set():
                block = proc.stdout.read(8192)
                while not done.is_set():
                    try:
                        chunks.put(block, timeout=0.25)
                        break
                    except queue.Full:
                        continue
                if not block:
                    break
        except OSError:
            done.set()

    pipe = threading.Thread(target=reader, daemon=True) if proc.stdout else None
    output = bytearray()
    watcher = None
    try:
        # Keep the group leader unreaped until cleanup so its process ID
        # cannot be reused. Older macOS Python has kqueue but no waitid.
        if sys.platform == "darwin" and not hasattr(os, "waitid"):
            watcher = select.kqueue()
            exited = False
            event = select.kevent(proc.pid, filter=select.KQ_FILTER_PROC,
                                 flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT, fflags=select.KQ_NOTE_EXIT)
            try:
                watcher.control([event], 0, 0)
            except ProcessLookupError:
                exited = True
        if control:
            control.assign(proc)
            if limits:
                # The PowerShell prelude waits until the job object owns it.
                proc.stdin.write(b"start\n")
                proc.stdin.close()
        if pipe:
            pipe.start()
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        eof = pipe is None
        next_check = time.monotonic() + 3
        while True:
            lease.flush()
            now = time.monotonic()
            require(now < deadline, "Executor timed out")
            require(not done.is_set(), "Failed to read executor output")
            if directory and now >= next_check:
                workspace_bytes(directory, limits["disk"] * MIB, lease)
                next_check = time.monotonic() + 5
            if eof:
                if WINDOWS:
                    if proc.poll() is not None:
                        break
                elif watcher is not None:
                    if exited or watcher.control([], 1, 0.1):
                        break
                    continue
                elif os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                    break
                time.sleep(0.1)
                continue
            try:
                block = chunks.get(timeout=0.1)
            except queue.Empty:
                continue
            eof = not block
            if capture:
                output.extend(block)
                require(len(output) <= 128, "Unexpected Git response")
            else:
                lease.append(decoder.decode(block, final=eof), final=eof)
    finally:
        done.set()
        if watcher is not None:
            watcher.close()
        if control:
            control.close()
            if proc.poll() is None:
                proc.kill()
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                # macOS returns EPERM for an already exited group leader.
                # A live process must still be terminated on cancellation.
                if sys.platform != "darwin" or proc.poll() is None:
                    proc.kill()
                    proc.wait()
                    raise
        proc.wait()
        if pipe and pipe.ident:
            pipe.join(timeout=1)
        if proc.stdout:
            proc.stdout.close()
        if proc.stdin:
            proc.stdin.close()
    require(proc.returncode == 0, f"Command failed (exit {proc.returncode})")
    return bytes(output)


def checkout(config, job, ref, work, env, lease, deadline):
    git = shutil.which("git", path=env["PATH"])
    require(git and Path(git).is_absolute(), "Git unavailable")
    base = [git, "-c", "core.hooksPath=" + os.devnull, "-c", "fetch.fsckObjects=true",
            "-c", "http.sslVerify=true", "-c", "http.followRedirects=false", "-c", "credential.helper="]
    clean = dict(env, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="https",
                 GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    oid = job["oid"].lower()
    algorithm = "sha1" if len(oid) == 40 else "sha256"
    run(base + ["init", "--template=", "--quiet", "--object-format=" + algorithm, "."],
        work, clean, lease, deadline)
    pair = (config["login"] + ":" + config["token"]).encode("ascii")
    auth = dict(clean, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.extraHeader",
                GIT_CONFIG_VALUE_0="Authorization: Basic " + base64.b64encode(pair).decode("ascii"))
    url = config["origin"] + "/" + config["project"] + ".git"
    target = "refs/rattleforge/snapshot"
    run(base + ["fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "--no-auto-maintenance",
                "--depth=1", "--no-write-fetch-head", url, ref + ":" + target], work, auth, lease, deadline)
    actual = run(base + ["rev-parse", "--verify", target + "^{commit}"], work, clean, lease, deadline, capture=True)
    require(actual.strip() == oid.encode("ascii"), "Ref moved since scheduling")
    run(base + ["checkout", "--quiet", "--detach", oid], work, clean, lease, deadline)


def persistent(config, ref):
    # One namespace per project, label, executor, OS and architecture.
    keys = [config["origin"], config["project"], ref, config["label"], config["executor"],
            sys.platform, platform.machine()]
    scope = hashlib.sha256(json.dumps(keys).encode()).hexdigest()
    result = {}
    for name in config.get("volumes", []):
        directory = Path(config["work_root"]) / (scope + "-" + name)
        directory.mkdir(mode=0o700, exist_ok=True)
        require(directory.resolve(strict=True) == directory and directory.is_dir())
        result[name] = directory
    return result


def docker_command(binary, name, spec, work, inputs, volumes):
    args = [binary, "run", "--rm", "--name", name, "--pull=never", "--init",
            "--security-opt=no-new-privileges", "--cap-drop=ALL", "--pids-limit=1024",
            "--user", f"{os.geteuid()}:{os.getegid()}", "--network", "bridge" if spec["network"] else "none",
            "--cpus", str(spec["cpus"]), "--ulimit", f"cpu={spec['cpu']}:{spec['cpu']}",
            "--memory", f"{spec['memory']}m", "--memory-swap", f"{spec['memory']}m",
            "--mount", f"type=bind,src={work},dst=/work", "--workdir", "/work", "--env", "HOME=/work"]
    for key, directory in volumes.items():
        args.extend(["--mount", f"type=bind,src={directory},dst=/rf-cache/{key}"])
    for key in inputs:
        args.extend(["--env", key])
    return args + ["--entrypoint", "/bin/sh", spec["image"], "-ec", spec["run"]]


def build_image(builder, root, work, env, lease, deadline, spec):
    # The Docker job has stopped. Only the trusted host-side client talks
    # to the operator's remote daemon, using its own mutual TLS identity.
    binary = shutil.which("buildctl", path=env["PATH"])
    require(binary and Path(binary).is_absolute(), "BuildKit client unavailable")
    context = work / builder["context"]
    result = work / "rf-image.tar"
    require(context.resolve(strict=True) == context and context.is_dir()
            and (context / "Dockerfile").is_file(), "Missing BuildKit context or Dockerfile")
    require(not result.is_symlink() and not result.exists(), "Reserved BuildKit output already exists")
    directories = [context]
    while directories:
        lease.heartbeat()
        with os.scandir(directories.pop()) as entries:
            for index, entry in enumerate(entries):
                if index % 1024 == 0:
                    lease.heartbeat()
                    require(time.monotonic() < deadline, "Executor timed out")
                # Windows DirEntry.stat() reports zero links even for regular
                # files. Fetch the actual link count without traversing links.
                info = os.lstat(entry.path)
                require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                        "Unsupported BuildKit input")
                require(entry.name.lower() not in (".git", ".rf-artifacts"), "Unexpected BuildKit context")
                if stat.S_ISDIR(info.st_mode):
                    directories.append(entry.path)
                else:
                    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Unsupported BuildKit input")
    out = root / "rf-image.tar"
    command = [binary, "--addr", builder["address"], "--tlscacert", builder["ca"],
               "--tlscert", builder["cert"], "--tlskey", builder["key"], "build",
               "--frontend", "dockerfile.v0", "--local", f"context={context}",
               "--local", f"dockerfile={context}", "--output", f"type=oci,dest={out}"]
    clean = {k: v for k, v in env.items() if k != "DOCKER_CONFIG"}
    run(command, root, clean, lease, deadline, visible=True, limits=spec, directory=root)
    require(out.is_file() and not out.is_symlink() and out.stat().st_size > 0, "Missing BuildKit output")
    out.rename(result)


def shell_command(spec, scoped=False):
    if WINDOWS:
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = ("$ErrorActionPreference='Stop'\n"
                  "if ([Console]::In.ReadLine() -ne 'start') { exit 1 }\n"
                  "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)\n"
                  + spec["run"] + "\nif ($LASTEXITCODE) {exit $LASTEXITCODE}")
        return [str(shell), "-NoProfile", "-NonInteractive", "-Command", script]
    # The script stays a positional argument until the resource limits apply.
    setup = 'ulimit -c 0; ulimit -t "$1"; '
    command = []
    if sys.platform == "linux":
        setup += 'ulimit -v "$2"; '
        if scoped:
            command.extend(["/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect",
                            f"--property=MemoryMax={spec['memory']}M", "--property=MemorySwapMax=0",
                            f"--property=CPUQuota={spec['cpus'] * 100}%",
                            f"--property=RuntimeMaxSec={spec['timeout']}s",
                            "--", "/usr/bin/env", "-u", "XDG_RUNTIME_DIR"])
        if not spec["network"]:
            # Fail if the host forbids namespaces. Never retry with networking.
            command.extend(["/usr/bin/unshare", "--user", "--map-current-user", "--net", "--"])
        available = sorted(os.sched_getaffinity(0))
        if spec["cpus"] < len(available):
            command.extend(["/usr/bin/taskset", "-c", ",".join(map(str, available[:spec["cpus"]]))])
    setup += 'exec /bin/sh -ec "$3"'
    return command + ["/bin/sh", "-ec", setup, "runner", str(spec["cpu"]),
                      str(spec["memory"] * 1024), spec["run"]]


def self_test():
    """Offline check of the actual slot subprocess paths without a server or credentials."""
    import transfers
    from masking import Masker

    class Offline:
        # Use the same input handshake, stderr redirection and log reader as
        # an ordinary shell task. No user job or runner credentials are used.
        logs_enabled = True
        output = ""

        def flush(self):
            pass

        def append(self, text, final=False):
            self.output = (self.output + text)[-1024:]

    require(transfers.BLOCK > 0 and "test" not in Masker(["test"]).feed("test", final=True))
    with tempfile.TemporaryDirectory(prefix="rf-check-") as tmp:
        root = Path(tmp).resolve()
        env = environment({}, root)
        git = shutil.which("git", path=env["PATH"])
        require(git and Path(git).is_absolute(), "Git unavailable")
        # A cold Windows PowerShell process can spend tens of seconds
        # initializing built-in modules on a hosted runner.
        deadline = time.monotonic() + (90 if WINDOWS else 45)
        try:
            version = run([git, "--version"], root, env, Offline(), deadline, capture=True)
        except Rejected as exc:
            raise Rejected(f"Git self-test: {exc}") from None
        require(version.startswith(b"git version "), "Unexpected Git response")
        spec = dict(cpu=60 if WINDOWS else 15, cpus=1, memory=1024, network=True,
                    run="Write-Output 'rf-ready'" if WINDOWS else "printf rf-ready")
        lease = Offline()
        try:
            run(shell_command(spec), root, env, lease, deadline, visible=True, limits=spec)
        except Rejected as exc:
            raise Rejected(f"Shell self-test: {exc}") from None
        require(lease.output.strip() == "rf-ready", "Unexpected shell output")


def execute(config, job, lease, timeout):
    spec, ref = policy(config, job, timeout)
    deadline = time.monotonic() + spec["timeout"]
    if "api_scope" in spec:
        require(lease.api_claim and lease.protected, "Release API requires explicit pipeline opt-in")
    lease.download_only = lease.protected and "downloads" in spec
    volumes = {} if lease.protected else persistent(config, ref)
    docker = config["executor"] == "docker"
    with tempfile.TemporaryDirectory(prefix="rf-slot-", dir=config.get("work_root")) as tmp:
        root = Path(tmp).resolve()
        work = root / "work"
        work.mkdir(mode=0o700)
        env = environment(config, root)
        checkout(config, job, ref, work, env, lease, deadline)
        if "downloads" in spec or "cache" in spec:
            import transfers
            transfers.restore(lease, job, work, spec)
        workspace_bytes(root, spec["disk"] * MIB, lease)
        inputs = {"RF_INPUT_" + k: v for field in ("env", "secrets") for k, v in job[field].items()}
        inputs.update({"RF_PARAM_" + k: v for k, v in spec["inputs"].items()})
        inputs.update({"RF_VOLUME_" + k: ("/rf-cache/" + k if docker else str(v)) for k, v in volumes.items()})
        if docker:
            binary = shutil.which("docker", path=env["PATH"])
            require(binary and Path(binary).is_absolute() and "," not in str(work), "Docker unavailable")
            if "docker_config" in config:
                env["DOCKER_CONFIG"] = config["docker_config"]
            if config.get("pull_policy", "always") == "always":
                run([binary, "pull", spec["image"]], root, env, lease, deadline)
            if "api_scope" in spec:
                # The runner and read-only download credentials never enter the
                # container. Request only the live attempt's tagged release grant.
                inputs.update(RF_JOB_TOKEN=lease.release_token(), RF_API_URL=config["origin"] + "/api/v1",
                              RF_JOB_ID=str(job["id"]), RF_COMMIT=job["oid"], RF_TAG=job["branch"])
            name = "rf-" + uuid.uuid4().hex
            command = docker_command(binary, name, spec, work, inputs, volumes)
            try:
                run(command, root, {**env, **inputs}, lease, deadline,
                    visible=True, limits=spec, directory=root)
            finally:
                # A dead Docker client can leave its job in the daemon.
                subprocess.run([binary, "rm", "-f", name], env=env, cwd=root, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            if "buildkit" in config:
                build_image(config["buildkit"], root, work, env, lease, deadline, spec)
        else:
            if lease.protected and config.get("masked_logs") is True:
                from masking import Masker
                lease.masker = Masker(job["secrets"].values())
            scoped = config.get("systemd_scope", False)
            if scoped:
                env["XDG_RUNTIME_DIR"] = f"/run/user/{os.geteuid()}"
            run(shell_command(spec, scoped), work, {**env, **inputs}, lease, deadline,
                visible=True, limits=spec, directory=root)
        workspace_bytes(root, spec["disk"] * MIB, lease)
        if "artifacts" in spec or "cache" in spec:
            import transfers
            transfers.save(lease, job, work, spec)
