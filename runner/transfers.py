"""Portable job artifacts and ref-scoped cache. Only the runner sees its credential."""
from concurrent.futures import ThreadPoolExecutor, wait
import hashlib
import http.client
import os
import platform
import re
import socket
import stat
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import urlencode

BLOCK = 256 * 1024
VERIFY_TIMEOUT = 600
VERIFY_POLL = 5
MAX_FILES = 100000
MAX_BYTES = 16 * 1024**3
KEY = re.compile(r"[A-Za-z0-9._-]{1,64}")
RESERVED = {".git", ".rf-artifacts", "con", "aux", "nul", "prn", "conin$", "conout$"}
RESERVED.update(f"{p}{i}" for p in ("com", "lpt") for i in range(1, 10))


def _parts(name):
    parts = name.split("/")
    if len(parts) > 128 or len(name.encode("utf8")) > 2048:
        raise ValueError("Artifact path too long")
    for p in parts:
        if (not p or p.endswith((" ", ".")) or p.lower() in RESERVED
                or p.split(".")[0].lower() in RESERVED or re.search(r'[\\:<>"|?*\x00-\x1f]', p)):
            raise ValueError("Invalid archive path")
    return parts


def _safe(base, name):
    node = base
    for part in _parts(name):
        node /= part
        if node.is_symlink() or getattr(node, "is_junction", lambda: False)():
            raise ValueError("Links in artifact path")
    return node


def _pack(work, names, out, beat):
    total = 0
    visited = set()
    folded = set()

    def add(name):
        nonlocal total
        node = _safe(work, name)
        if name in visited:
            return
        if len(visited) >= MAX_FILES:
            raise ValueError("Too many archive entries")
        if name.casefold() in folded:
            raise ValueError("Archive paths collide on a case-insensitive system")
        visited.add(name)
        folded.add(name.casefold())
        beat()
        info = node.stat()
        if stat.S_ISDIR(info.st_mode):
            archive.writestr(name + "/", b"")
            for child in node.iterdir():
                add(name + "/" + child.name)
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            meta = zipfile.ZipInfo(name)
            meta.create_system = 3
            meta.external_attr = (stat.S_IFREG | (info.st_mode & 0o755)) << 16
            with node.open("rb") as src, archive.open(meta, "w", force_zip64=True) as dst:
                while data := src.read(BLOCK):
                    total += len(data)
                    if total > MAX_BYTES:
                        raise ValueError("Archive exceeds local quota")
                    beat()
                    dst.write(data)
        else:
            raise ValueError("Expected regular files or directories")

    with zipfile.ZipFile(out, "w", allowZip64=True) as archive:
        for name in names:
            add(name)


def _unpack(src, dest, beat, paths=None):
    total = 0
    with zipfile.ZipFile(src) as archive:
        if len(archive.infolist()) > MAX_FILES:
            raise ValueError("Too many archive entries")
        seen = set()
        for item in archive.infolist():
            name = item.filename.removesuffix("/")
            mode = item.external_attr >> 16
            if (item.orig_filename != item.filename or name.casefold() in seen
                    or stat.S_IFMT(mode) not in (0, stat.S_IFDIR, stat.S_IFREG)
                    or item.compress_type != zipfile.ZIP_STORED
                    or (paths and not any(name == p or name.startswith(p + "/") for p in paths))):
                raise ValueError("Unexpected archive entry")
            seen.add(name.casefold())
            node = _safe(dest, name)
            total += item.file_size
            if total > MAX_BYTES:
                raise ValueError("Archive exceeds local quota")
            beat()
            if item.is_dir():
                node.mkdir(parents=True, exist_ok=True)
                continue
            node.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as inp, node.open("xb") as out:
                while data := inp.read(BLOCK):
                    beat()
                    out.write(data)
            if mode & 0o111:
                node.chmod(0o755)


def cache_key(work, config, beat):
    key = config["key"]
    if not KEY.fullmatch(key):
        raise ValueError("Invalid cache key")
    if not config.get("files"):
        return key
    digest = hashlib.sha256()
    for name in sorted(config["files"]):
        path = _safe(work, name)
        if not path.is_file():
            raise ValueError("Expected lock file")
        with path.open("rb") as lock:
            part = hashlib.sha256()
            while data := lock.read(BLOCK):
                beat()
                part.update(data)
        digest.update(name.encode("utf8") + b"\0" + part.digest())
    return key + "-" + digest.hexdigest()


def _upload_status(conn, lease):
    # The server verifies the complete file before acknowledging it. Only
    # read the reply off-thread: heartbeat uses the main thread's SIGALRM.
    sock = conn.sock
    sock.settimeout(VERIFY_TIMEOUT)
    deadline = time.monotonic() + VERIFY_TIMEOUT
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(conn.getresponse)
        try:
            while not pending.done():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Upload verification timed out")
                if not wait([pending], timeout=min(VERIFY_POLL, remaining)).done:
                    lease.heartbeat()  # Lease throttles requests to its normal interval.
            return pending.result().status
        finally:
            # Wake the reader before joining on cancellation, lost lease or timeout.
            if not pending.done():
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


def _transfer(lease, target, *, upload, **params):
    client = lease.client
    headers = {"Authorization": "Bearer " + lease.file_token(), "Connection": "close"}
    uri = "/_runner/blob?" + urlencode({**lease.params, **params})
    conn = http.client.HTTPSConnection(client.host, client.port, context=client.context, timeout=30)
    digest = hashlib.sha256()
    try:
        if upload:
            size = target.seek(0, 2)
            target.seek(0)
            while data := target.read(BLOCK):
                lease.heartbeat()
                digest.update(data)
            target.seek(0)
            headers.update({"Content-Length": str(size), "Content-Type": "application/octet-stream",
                            "X-RF-SHA256": digest.hexdigest()})
            conn.putrequest("POST", uri)
            for name, value in headers.items():
                conn.putheader(name, value)
            conn.endheaders()
            while data := target.read(BLOCK):
                lease.heartbeat()
                conn.send(data)
            if _upload_status(conn, lease) != 204:
                raise ValueError("Upload failed")
            return True
        conn.request("GET", uri, headers=headers)
        res = conn.getresponse()
        if res.status == 404 and params["kind"] == "cache":
            return False
        if res.status != 200:
            raise ValueError("Download failed")
        size = 0
        while data := res.read(BLOCK):
            size += len(data)
            if size > MAX_BYTES + 128 * 1024**2:
                raise ValueError("Download exceeds local quota")
            lease.heartbeat()
            digest.update(data)
            target.write(data)
        if digest.hexdigest() != res.getheader("X-RF-SHA256"):
            raise ValueError("Invalid download digest")
        target.seek(0)
        return True
    except (OSError, http.client.HTTPException) as exc:
        raise ValueError("Transfer interrupted") from exc
    finally:
        conn.close()


def _platform():
    return (platform.system() + "-" + platform.machine()).lower()


def restore(lease, job, work, spec):
    if job["secrets"]:
        raise ValueError("Protected jobs cannot import files")
    if config := spec.get("cache"):
        # Resolve before running the build. A rewritten lockfile must not change the save key.
        lease.cache_key = cache_key(work, config, lease.heartbeat)
        for key in [lease.cache_key, *config.get("restore_keys", [])]:
            with tempfile.TemporaryFile() as tmp:
                if _transfer(lease, tmp, upload=False, kind="cache", platform=_platform(),
                             key=key, prefix=int(key != lease.cache_key)):
                    _unpack(tmp, work, lease.heartbeat, config["paths"])
                    break
    if spec.get("downloads"):
        root = Path(work) / ".rf-artifacts"
        root.mkdir()
        for run in spec["downloads"]:
            if type(run) is not int or run <= 0:
                raise ValueError("Invalid upstream job")
            with tempfile.TemporaryFile() as tmp:
                _transfer(lease, tmp, upload=False, kind="artifact", source=run)
                dest = root / str(run)
                dest.mkdir()
                _unpack(tmp, dest, lease.heartbeat)


def save(lease, job, work, spec):
    if job["secrets"]:
        raise ValueError("Protected jobs cannot export files")
    if names := spec.get("artifacts"):
        with tempfile.TemporaryFile() as tmp:
            _pack(work, names, tmp, lease.heartbeat)
            _transfer(lease, tmp, upload=True, kind="artifact")
    if config := spec.get("cache"):
        with tempfile.TemporaryFile() as tmp:
            _pack(work, config["paths"], tmp, lease.heartbeat)
            _transfer(lease, tmp, upload=True, kind="cache", platform=_platform(),
                      key=lease.cache_key)
