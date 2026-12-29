"""Portable archive, cache and transfer protocol tests. No network or real credentials."""
import hashlib
from io import BytesIO
import os
from pathlib import Path
import stat
import threading
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
import zipfile

import rattleforge_runner as runner
import transfers as store


def bundle(*entries):
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, body in entries:
            archive.writestr(name, body)
    stream.seek(0)
    return stream


class Transfers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.client = SimpleNamespace(host="forge.invalid", port=443, token="fixture", context=object())
        self.lease = SimpleNamespace(params={"id": 9, "attempt": 2}, client=self.client, heartbeat=Mock(),
                                     file_token=Mock(return_value="job-file-token"))
        self.job = {"secrets": {}}

    def test_job_token_only_once_per_attempt(self):
        token = "fat1_" + "q" * 32
        self.client.post = Mock(return_value={"token": token})
        job = dict(self.lease.params, secrets={})
        lease = runner.Lease(self.client, job)
        self.client.post.assert_not_called()
        self.assertEqual(lease.file_token(), token)
        self.assertEqual(lease.file_token(), token)
        self.client.post.assert_called_once_with("job-token", {"id": 9, "attempt": 2})
        next_lease = runner.Lease(self.client, dict(job, attempt=3))
        next_lease.file_token()
        self.client.post.assert_called_with("job-token", {"id": 9, "attempt": 3})
        self.assertEqual(self.client.post.call_count, 2)

    def test_job_token_protected_or_malformed(self):
        self.client.post = Mock()
        protected = runner.Lease(self.client, dict(self.lease.params, secrets={"VALUE": "fixture"}))
        with self.assertRaises(runner.Failure):
            protected.file_token()
        self.client.post.assert_not_called()
        lease = runner.Lease(self.client, dict(self.lease.params, secrets={}))
        for result in (None, {}, {"token": None}, {"token": "invalid"}, {"token": "fat1_" + "q" * 32, "extra": 1}):
            self.client.post.return_value = result
            with self.subTest(result=result), self.assertRaises(runner.Failure):
                lease.file_token()

    def test_roundtrip_file_directory_mode_and_heartbeat(self):
        folder = self.work / "bin"
        folder.mkdir()
        (folder / "empty").mkdir()
        binary = folder / "build"
        binary.write_bytes(os.urandom(store.BLOCK + 120))
        binary.chmod(0o755)
        out = BytesIO()
        store._pack(self.work, ["bin", "bin/build"], out, self.lease.heartbeat)
        beat = self.lease.heartbeat.call_count
        target = self.work / "dest"
        target.mkdir()
        store._unpack(out, target, self.lease.heartbeat)
        self.assertEqual((target / "bin/build").read_bytes(), binary.read_bytes())
        self.assertTrue((target / "bin/empty").is_dir())
        if os.name != "nt":
            self.assertTrue((target / "bin/build").stat().st_mode & 0o111)
        self.assertGreaterEqual(beat, 5)
        self.assertGreaterEqual(self.lease.heartbeat.call_count, beat + 5)

    def test_paths_and_members(self):
        # The Windows ZIP writer normalizes the separator before storing it.
        with self.assertRaises(ValueError):
            store._parts(r"bin\bad")
        for name in ("../outside", "bin/../above", "bin//path", "/absolute", "C:/file",
                     "foo:bar", "a/.Git/config", ".rf-artifacts/1/f",
                     "con", "com1.txt", "a/aux.exe", "name.", "last "):
            with self.subTest(name=name), self.assertRaises(ValueError):
                store._unpack(bundle((name, b"data")), self.work, self.lease.heartbeat)
        for kind in (stat.S_IFLNK, stat.S_IFIFO):
            info = zipfile.ZipInfo("member")
            info.external_attr = (kind | 0o644) << 16
            with self.assertRaises(ValueError):
                store._unpack(bundle((info, b"dst")), self.work, self.lease.heartbeat)
        self.assertEqual(list(self.work.iterdir()), [])
        with self.assertRaises(ValueError):
            store._unpack(bundle(("File", b"x"), ("file", b"y")), self.work, self.lease.heartbeat)

    def test_never_replace_checkout_or_write_outside_cache(self):
        (self.work / "README").write_bytes(b"old")
        with self.assertRaises(FileExistsError):
            store._unpack(bundle(("README", b"new")), self.work, self.lease.heartbeat)
        self.assertEqual((self.work / "README").read_bytes(), b"old")
        with self.assertRaises(ValueError):
            store._unpack(bundle(("target2/build", b"x")), self.work, self.lease.heartbeat, ["target"])
        self.assertFalse((self.work / "target2").exists())

    @unittest.skipIf(os.name == "nt", "Windows symlinks can require Administrator privileges")
    def test_links(self):
        real = self.work / "real"
        real.mkdir()
        (real / "existing").write_bytes(b"old")
        (self.work / "link").symlink_to(real)
        with self.assertRaises(ValueError):
            store._unpack(bundle(("link/new", b"x")), self.work, self.lease.heartbeat)
        self.assertFalse((real / "new").exists())
        os.link(real / "existing", self.work / "hardlink")
        for path in ["link", "link/existing", "hardlink"]:
            with self.assertRaises(ValueError):
                store._pack(self.work, [path], BytesIO(), self.lease.heartbeat)

    @unittest.skipIf(os.name == "nt", "Windows symlinks require additional privileges")
    def test_cache_preserves_npm_links_and_cargo_hardlinks_only_within_tree(self):
        modules = self.work / "node_modules"
        (modules / ".bin").mkdir(parents=True)
        (modules / "pkg").mkdir()
        (modules / "pkg/tool.js").write_bytes(b"js")
        (modules / ".bin/tool").symlink_to("../pkg/tool.js")
        target = self.work / "target"
        (target / "deps").mkdir(parents=True)
        (target / "binary").write_bytes(b"cargo")
        os.link(target / "binary", target / "deps/binary-123")
        stream = BytesIO()
        roots = ["node_modules", "target"]
        store._pack(self.work, roots, stream, self.lease.heartbeat, cache=True)
        restored = self.work / "restored"
        store._unpack(stream, restored, self.lease.heartbeat, roots)
        self.assertTrue((restored / "node_modules/.bin/tool").is_symlink())
        self.assertEqual((restored / "node_modules/.bin/tool").read_bytes(), b"js")
        self.assertEqual((restored / "target/deps/binary-123").read_bytes(), b"cargo")
        self.assertEqual((restored / "target/binary").stat().st_nlink, 1)
        os.link(target / "binary", self.work / "outside")
        with self.assertRaisesRegex(ValueError, "Hard link outside"):
            store._pack(self.work, roots, BytesIO(), self.lease.heartbeat, cache=True)
        with self.assertRaises(ValueError):
            store._pack(self.work, roots, BytesIO(), self.lease.heartbeat)

    def test_cache_links_confined_to_declared_tree_and_regular_targets(self):
        def link(name):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            return info
        for index, target in enumerate((b"../../src", b"/home/src", b"../missing", b"../.git/config",
                                        b"../other/../pkg", b"../dir", b"../next", b"../../target/file")):
            dest = self.work / str(index)
            data = bundle((link("modules/bin/tool"), target), ("modules/dir/", b""),
                          ("modules/pkg", b"test"), ("target/file", b"ok"), (link("modules/next"), b"pkg"))
            with self.subTest(target=target), self.assertRaises(ValueError):
                store._unpack(data, dest, self.lease.heartbeat, ["modules", "target"])
            self.assertFalse((dest / "modules/bin/tool").is_symlink())

    def test_quota(self):
        (self.work / "large").write_bytes(b"long")
        with patch.object(store, "MAX_BYTES", 3):
            with self.assertRaises(ValueError):
                store._pack(self.work, ["large"], BytesIO(), self.lease.heartbeat)
            with self.assertRaises(ValueError):
                store._unpack(bundle(("output", b"long")), self.work, self.lease.heartbeat)
            self.assertFalse((self.work / "output").exists())
        with patch.object(store, "MAX_FILES", 1), self.assertRaises(ValueError):
            store._unpack(bundle(("a", b"1"), ("b", b"2")), self.work, self.lease.heartbeat)

    def test_lockfile_order_and_invalidation(self):
        locks = ["Cargo.lock", "other.lock"]
        for name in locks:
            (self.work / name).write_text(name)
        def key(names):
            return store.cache_key(self.work, dict(key="rust", files=names), self.lease.heartbeat)
        original = key(locks)
        self.assertEqual(original, key(locks[::-1]))
        self.assertRegex(original, r"^rust-[0-9a-f]{64}$")
        (self.work / "Cargo.lock").write_text("new")
        self.assertNotEqual(original, key(locks))
        with self.assertRaises(ValueError):
            key(["missing"])
        self.assertEqual(key([]), "rust")

    def test_cache_fallback_save_and_artifact_fan_in(self):
        cfg = {"key": "rust", "paths": ["target"], "files": ["Cargo.lock"], "restore_keys": ["main", "old"]}
        spec = {"cache": cfg, "downloads": [6, 8], "artifacts": ["dist"]}
        lock = self.work / "Cargo.lock"
        lock.write_text("before")
        key = store.cache_key(self.work, cfg, self.lease.heartbeat)
        requests = []
        uploads = {}

        def transfer(lease, stream, upload, **request):
            self.assertIs(lease, self.lease)
            requests.append(request)
            if upload:
                with zipfile.ZipFile(stream) as archive:
                    uploads[request["kind"]] = {n: archive.read(n) for n in archive.namelist()}
                return True
            if request["kind"] == "cache":
                if request["key"] != "main":
                    return False
                payload = bundle(("target/item", b"ok"))
            else:
                payload = bundle(("dist", str(request["source"]).encode()))
            stream.write(payload.getvalue())
            return True

        with patch.object(store, "_transfer", side_effect=transfer):
            store.restore(self.lease, self.job, self.work, spec)
            self.assertEqual([(q["key"], q["prefix"]) for q in requests[:2]], [(key, 0), ("main", 1)])
            self.assertEqual(requests[0]["platform"], store._platform())
            self.assertEqual((self.work / "target/item").read_bytes(), b"ok")
            for rid in (6, 8):
                self.assertEqual((self.work / ".rf-artifacts" / str(rid) / "dist").read_text(), str(rid))
            lock.write_text("after")
            (self.work / "dist").write_bytes(b"release")
            store.save(self.lease, self.job, self.work, spec)
        self.assertEqual(requests[-1]["key"], key)
        self.assertEqual(uploads["cache"]["target/item"], b"ok")
        self.assertEqual(uploads["artifact"], {"dist": b"release"})

    def test_secret_job_cannot_transfer(self):
        with patch.object(store, "_transfer") as transfer:
            for fn in (store.save, store.restore):
                with self.assertRaises(ValueError):
                    fn(self.lease, {"secrets": {"EXAMPLE":"fixture"}}, self.work,
                       {"downloads": [5], "artifacts": ["dist"]})
            transfer.assert_not_called()

    @patch.object(store.http.client, "HTTPSConnection")
    def test_https_upload_download(self, connection):
        data = os.urandom(store.BLOCK + 223)
        digest = hashlib.sha256(data).hexdigest()
        conn = connection.return_value
        response = conn.getresponse.return_value
        response.status = 204
        self.assertTrue(store._transfer(self.lease, BytesIO(data), upload=True, kind="artifact"))
        headers = dict(call.args for call in conn.putheader.call_args_list)
        self.assertEqual(headers["X-RF-SHA256"], digest)
        self.assertEqual(headers["Content-Length"], str(len(data)))
        self.assertEqual(headers["Authorization"], "Bearer job-file-token")
        self.assertEqual(b"".join(call.args[0] for call in conn.send.call_args_list), data)
        self.assertEqual(conn.send.call_count, 2)
        method, uri = conn.putrequest.call_args.args
        self.assertEqual(method, "POST")
        self.assertEqual(urlsplit(uri).path, "/_runner/blob")
        self.assertEqual(parse_qs(urlsplit(uri).query), {"id":["9"], "attempt":["2"], "kind":["artifact"]})
        response.status = 200
        response.getheader.return_value = digest
        response.read.side_effect = BytesIO(data).read
        dest = BytesIO()
        self.assertTrue(store._transfer(self.lease, dest, upload=False, kind="artifact", source=8))
        self.assertEqual(dest.read(), data)
        self.assertEqual(conn.request.call_args.args[0], "GET")
        self.assertEqual(conn.request.call_args.kwargs["headers"]["Authorization"], "Bearer job-file-token")
        self.assertGreater(conn.sock.settimeout.call_args.args[0], 30)
        self.assertEqual(conn.close.call_count, 2)
        self.assertGreaterEqual(self.lease.heartbeat.call_count, 6)

    @patch.object(store, "VERIFY_POLL", 0.01)
    def test_hash_verification_keeps_lease_on_main_thread(self):
        ready = threading.Event()
        client = Mock()

        def heartbeat(operation, params):
            self.assertEqual(operation, "heartbeat")
            self.assertIs(threading.current_thread(), threading.main_thread())
            ready.set()

        def reply():
            if not ready.wait(2):
                raise TimeoutError("Missing heartbeat")
            return SimpleNamespace(status=204)

        client.post.side_effect = heartbeat
        lease = runner.Lease(client, dict(self.lease.params, secrets={}))
        conn = Mock()
        conn.getresponse.side_effect = reply
        self.assertEqual(store._upload_status(conn, lease), 204)
        client.post.assert_called_once_with("heartbeat", self.lease.params)
        conn.getresponse.assert_called_once_with()
        conn.sock.shutdown.assert_not_called()

    @patch.object(store, "VERIFY_POLL", 0.01)
    def test_lost_lease_and_timeout_interrupt_verification(self):
        for error, timeout in ((runner.Unavailable, 5), (TimeoutError, 0.1)):
            with self.subTest(error=error), patch.object(store, "VERIFY_TIMEOUT", timeout):
                interrupted = threading.Event()
                conn = Mock()
                conn.sock.shutdown.side_effect = lambda _: interrupted.set()
                conn.getresponse.side_effect = lambda: interrupted.wait(2)
                self.lease.heartbeat.side_effect = runner.Unavailable if error is runner.Unavailable else None
                with self.assertRaises(error):
                    store._upload_status(conn, self.lease)
                self.assertTrue(interrupted.is_set())
                conn.getresponse.assert_called_once_with()

    @patch.object(store.http.client, "HTTPSConnection")
    def test_https_errors(self, connection):
        conn = connection.return_value
        response = conn.getresponse.return_value
        response.status = 404
        self.assertFalse(store._transfer(self.lease, BytesIO(), upload=False, kind="cache", key="main"))
        with self.assertRaises(ValueError):
            store._transfer(self.lease, BytesIO(), upload=False, kind="artifact", source=1)
        response.status = 403
        with self.assertRaises(ValueError):
            store._transfer(self.lease, BytesIO(b"x"), upload=True, kind="artifact")
        response.status = 200
        response.getheader.return_value = "0"*64
        response.read.side_effect = BytesIO(b"corrupt").read
        with self.assertRaisesRegex(ValueError, "digest"):
            store._transfer(self.lease, BytesIO(), upload=False, kind="artifact", source=1)
        response.read.side_effect = OSError()
        with self.assertRaisesRegex(ValueError, "interrupted"):
            store._transfer(self.lease, BytesIO(), upload=False, kind="artifact", source=1)
        self.assertEqual(conn.close.call_count, 5)
