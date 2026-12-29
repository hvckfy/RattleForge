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
        try:
            info = node.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Links in artifact path")
    return node


def _cache_link(name, target, paths):
    # npm .bin links normally look like ../package/bin/cli.js. Restrict
    # every component to the declared directory, not just the end result.
    root = max((p for p in paths if name.startswith(p + "/")), key=len, default=None)
    if not root or len(target.encode("utf-8")) > 2048:
        raise ValueError("Invalid cache link")
    base = _parts(root)
    result = _parts(name)[:-1]
    descending = False
    for part in target.split("/"):
        if part == "..":
            if descending or len(result) <= len(base):
                raise ValueError("Cache link outside declared directory")
            result.pop()
        elif part != ".":
            descending = True
            result.extend(_parts(part))
    return "/".join(result)


def _pack(work, names, out, beat, *, cache=False):
    total = 0
    visited = set()
    folded = set()
    regular = set()
    groups = {}
    links = []

    def store_file(name, info):
        nonlocal total
        node = _safe(work, name)
        meta = zipfile.ZipInfo(name)
        meta.create_system = 3
        meta.external_attr = (stat.S_IFREG | (info.st_mode & 0o755)) << 16
        with node.open("rb") as src, archive.open(meta, "w", force_zip64=True) as dst:
            actual = os.fstat(src.fileno())
            if not os.path.samestat(info, actual) or actual.st_nlink != info.st_nlink:
                raise ValueError("Cache file changed while packing")
            while data := src.read(BLOCK):
                total += len(data)
                if total > MAX_BYTES:
                    raise ValueError("Archive exceeds local quota")
                beat()
                dst.write(data)

    def add(name):
        parts = _parts(name)
        if name in visited:
            return
        if len(visited) >= MAX_FILES:
            raise ValueError("Too many archive entries")
        if name.casefold() in folded:
            raise ValueError("Archive paths collide on a case-insensitive system")
        visited.add(name)
        folded.add(name.casefold())
        beat()
        parent = _safe(work, "/".join(parts[:-1])) if len(parts) > 1 else work
        node = parent / parts[-1]
        info = node.lstat()
        if cache and stat.S_ISLNK(info.st_mode):
            target = os.readlink(node)
            links.append((name, target, _cache_link(name, target, names)))
        elif stat.S_ISDIR(info.st_mode):
            _safe(work, name)
            archive.writestr(name + "/", b"")
            for child in node.iterdir():
                add(name + "/" + child.name)
        elif stat.S_ISREG(info.st_mode):
            regular.add(name)
            if info.st_nlink == 1:
                store_file(name, info)
            elif cache and info.st_ino and info.st_nlink > 1:
                groups.setdefault((info.st_dev, info.st_ino), []).append((name, info))
            else:
                raise ValueError("Unexpected hard link")
        else:
            raise ValueError("Expected regular files or directories")

    with zipfile.ZipFile(out, "w", allowZip64=True) as archive:
        for name in names:
            add(name)
        for group in groups.values():
            # Cargo links outputs to target/*/deps. Copy only if every link
            # was encountered, so no inode shared outside the cache is read.
            if any(info.st_nlink != len(group) for _, info in group):
                raise ValueError("Hard link outside cache")
            for name, info in group:
                store_file(name, info)
        for name, target, resolved in links:
            if resolved not in regular:
                raise ValueError("Expected cache link to a stored regular file")
            meta = zipfile.ZipInfo(name)
            meta.create_system = 3
            meta.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(meta, target.encode("utf-8"))
            beat()


def _unpack(src, dest, beat, paths=None):
    total = 0
    with zipfile.ZipFile(src) as archive:
        if len(archive.infolist()) > MAX_FILES:
            raise ValueError("Too many archive entries")
        seen = set()
        regular = set()
        links = []
        for item in archive.infolist():
            name = item.filename.removesuffix("/")
            mode = item.external_attr >> 16
            link = paths and stat.S_ISLNK(mode) and not item.is_dir()
            if (item.orig_filename != item.filename or name.casefold() in seen
                    or (not link and stat.S_IFMT(mode) not in (0, stat.S_IFDIR, stat.S_IFREG))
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
            if link:
                if item.file_size > 2048:
                    raise ValueError("Cache link too long")
                target = archive.read(item).decode("utf-8")
                links.append((name, target, _cache_link(name, target, paths)))
                continue
            with archive.open(item) as inp, node.open("xb") as out:
                while data := inp.read(BLOCK):
                    beat()
                    out.write(data)
            if mode & 0o111:
                node.chmod(0o755)
            regular.add(name)
        # No writes through links. Targets must come from this archive and
        # may not reference the checkout, a directory or another link.
        for name, target, resolved in links:
            if resolved not in regular or not _safe(dest, resolved).is_file():
                raise ValueError("Invalid cache link target")
            node = _safe(dest, name)
            if node.exists():
                raise ValueError("Cache link conflicts with extracted path")
            node.symlink_to(target)
            beat()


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
    if job["secrets"] or "api_scope" in spec:
        if not getattr(lease, "download_only", False) or "cache" in spec:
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
    if job["secrets"] or "api_scope" in spec:
        raise ValueError("Protected jobs cannot export files")
    if names := spec.get("artifacts"):
        with tempfile.TemporaryFile() as tmp:
            _pack(work, names, tmp, lease.heartbeat)
            _transfer(lease, tmp, upload=True, kind="artifact")
    if config := spec.get("cache"):
        with tempfile.TemporaryFile() as tmp:
            _pack(work, config["paths"], tmp, lease.heartbeat, cache=True)
            _transfer(lease, tmp, upload=True, kind="cache", platform=_platform(),
                      key=lease.cache_key)
