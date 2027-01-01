"""Run production storage SQL and cleanup against a temporary on-disk database.

No server, Git, runner credentials or network needed. HTTP handlers and the
Rattle-side comparison of the quota against used bytes belong to smoke tests.
"""
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci"))
import housekeeping

OID = "a" * 40
DIGEST = "b" * 64


def statements(path):
    source = (ROOT / path).read_text(encoding="utf-8")
    return re.findall(r'"((?:CREATE |INSERT |SELECT |UPDATE |DELETE )[^"]*)"', source)


def sql(source, *markers):
    # Match whitespace-insensitively but execute the exact literal from Rattle.
    (statement,) = [s for s in source if all(m in " ".join(s.split()) for m in markers)]
    return statement


STORAGE = statements("src/storage.rt")
RELEASE = statements("src/releases.rt")
QUEUE = statements("forge_actions/src/schema.rt")
PIPELINE = statements("forge_actions/src/pipelines.rt")
BUNDLE = sql(STORAGE, "f.kind='artifact'")
ASSET = sql(STORAGE, "JOIN rf_release_files a")
CACHE = sql(STORAGE, "f.kind='cache'", "JOIN rf_runs cur")
TOUCH = sql(STORAGE, "INSERT OR REPLACE INTO rf_cache_lru")
TRIM = sql(STORAGE, "DELETE FROM rf_files WHERE id IN (")
PROMOTE = sql(RELEASE, "INSERT INTO rf_release_files")
LINK = sql(STORAGE, "INSERT INTO rf_release_files")
USAGE = sql(STORAGE, "sum(size)")
CANCEL = sql(STORAGE, "DELETE FROM rf_files WHERE id=?")


class StorageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.blobs = self.data / "blobs"
        self.blobs.mkdir(mode=0o700)
        self.db = sqlite3.connect(self.data / "forge.db")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            PRAGMA foreign_keys = ON;
            CREATE TABLE rf_users(id INTEGER PRIMARY KEY);
            INSERT INTO rf_users VALUES (11),(22);
            CREATE TABLE rf_repos(id INTEGER PRIMARY KEY,owner_id INTEGER,ready INTEGER);
            INSERT INTO rf_repos VALUES (1,11,1),(2,22,1);
            CREATE VIEW rf_visible AS SELECT id,owner_id AS viewer_id,1 AS can_write FROM rf_repos;
            CREATE TABLE rf_runners(id INTEGER PRIMARY KEY);
            INSERT INTO rf_runners VALUES (1),(2);
            CREATE VIEW rf_targets AS SELECT id,id AS project,'linux' AS label FROM rf_runners;

            -- Pre-upgrade schema with one in-database attachment per release.
            CREATE TABLE rf_releases(
                id INTEGER PRIMARY KEY AUTOINCREMENT,repo_id INTEGER NOT NULL REFERENCES rf_repos(id) ON DELETE CASCADE,
                tag TEXT NOT NULL,oid TEXT NOT NULL,notes TEXT NOT NULL,filename TEXT NOT NULL,data BLOB NOT NULL,
                UNIQUE(repo_id,tag)) STRICT;
            INSERT INTO rf_releases VALUES (1,1,'v1','old','','old.zip',X'00FF'),(2,1,'v2-rc1','old','','',X'');
        """)
        for marker in ("CREATE TABLE rf_runs(", "CREATE VIEW rf_run_state AS", "CREATE VIEW rf_live_leases AS"):
            self.db.execute(sql(QUEUE, marker))
        for table in ("rf_ci", "rf_ci_pipes", "rf_ci_jobs", "rf_ci_downloads"):
            self.db.execute(sql(PIPELINE, f"CREATE TABLE IF NOT EXISTS {table}("))
        self.db.execute("INSERT INTO rf_ci(repo,owner,config,revision) SELECT id,owner_id,'',1 FROM rf_repos")
        self.install()
        self.db.commit()

    def install(self):
        for s in RELEASE + STORAGE:
            if s.startswith(("CREATE ", "INSERT OR IGNORE INTO rf_release_flags", "INSERT OR IGNORE INTO rf_cache_lru")):
                self.db.execute(s)
        root = self.blobs.stat()
        self.db.execute("INSERT OR REPLACE INTO rf_blob_root VALUES (1,?,?)", (str(root.st_dev), str(root.st_ino)))

    def one(self, query, *args):
        return self.db.execute(query, args).fetchone()

    def release(self, tag="v3", repo=1, oid=OID):
        return self.db.execute(sql(RELEASE, "INSERT INTO rf_releases("),
                               (repo, tag, oid, "", "", b"")).lastrowid

    def job(self, run, repo=1):
        self.db.execute("""INSERT INTO rf_runs(id,repo_id,author_id,branch,oid,label,state,
                        attempt,runner_id,lease_until)
                        VALUES (?,?,?,'main',?,'linux','running',1,?,unixepoch()+600)""",
                        (run, repo, repo * 11, OID, repo))
        self.db.execute("INSERT INTO rf_ci_pipes VALUES (?,?,1,'push','main',?,0,'','running')", (run, repo, OID))
        self.db.execute("INSERT INTO rf_ci_jobs VALUES (?,'test',?,'','running')", (run, run))

    def reserve(self, kind="asset", run=0, repo=1, size=6, key=""):
        platform = "linux-x64" if kind == "cache" else ""
        return self.db.execute(sql(STORAGE, "INSERT INTO rf_files("),
                               (repo, repo * 11, kind, run, int(run > 0), platform, key, size, 600)).lastrowid

    def finish(self, number):
        return self.db.execute(sql(STORAGE, "UPDATE rf_files SET digest="), (DIGEST, 600, number)).rowcount

    def output(self, run, kind="artifact", key=""):
        self.job(run)
        number = self.reserve(kind, run, key=key)
        self.assertEqual(self.finish(number), 1)
        self.db.execute("UPDATE rf_runs SET state='success' WHERE id=?", (run,))
        return number

    def test_upgrade_preserves_legacy_bytes_drafts_and_latest_per_repo(self):
        flags = "SELECT state FROM rf_release_flags WHERE release=?"
        self.assertEqual(self.one(flags, 1), ("published",))
        self.assertEqual(self.one(flags, 2), ("prerelease",))
        legacy = sql(RELEASE, "SELECT filename,data")
        self.assertEqual(self.one(legacy, 1, 1, 0), ("old.zip", b"\x00\xff"))
        self.assertIsNone(self.one(legacy, 2, 1, 1))
        state = sql(RELEASE, "INSERT INTO rf_release_flags(")
        other = self.release(repo=2)
        self.db.executemany(state, [(1, "draft"), (2, "latest"), (other, "latest")])
        self.install()
        self.assertIsNone(self.one(legacy, 1, 1, 0))
        self.assertEqual(self.one(legacy, 1, 1, 1), ("old.zip", b"\x00\xff"))
        self.db.execute(sql(RELEASE, "UPDATE rf_release_flags"), (1,))
        self.assertEqual(self.one(flags, 2), ("published",))
        self.assertEqual(self.one(flags, other), ("latest",))

    def test_quota_counts_reservations_once_and_only_within_project(self):
        self.assertEqual(self.one(USAGE, 1), (0,))
        big = self.reserve(size=8 << 30)
        self.reserve(repo=2, size=17)
        self.assertEqual(self.one(USAGE, 1), (8 << 30,))
        self.assertEqual(self.finish(big), 1)
        self.assertEqual(self.finish(big), 0)
        self.assertEqual(self.db.execute(CANCEL, (big,)).rowcount, 0)
        self.job(10)
        pending = self.reserve("artifact", 10)
        with self.assertRaises(sqlite3.IntegrityError):
            self.reserve("artifact", 10)
        self.assertEqual(self.one(USAGE, 1), ((8 << 30) + 6,))
        self.assertEqual(self.db.execute(CANCEL, (pending,)).rowcount, 1)
        self.assertEqual(self.one(USAGE, 1), (8 << 30,))
        self.assertEqual(self.one(USAGE, 2), (17,))

    def test_finalize_requires_same_owner_and_live_attempt(self):
        self.job(10)
        f = self.reserve("artifact", 10)
        self.db.execute("UPDATE rf_runs SET lease_until=0")
        self.assertEqual(self.finish(f), 0)
        self.db.execute("UPDATE rf_runs SET lease_until=unixepoch()+600,attempt=2")
        self.assertEqual(self.finish(f), 0)
        asset = self.reserve()
        self.db.execute("UPDATE rf_repos SET owner_id=22 WHERE id=1")
        self.assertEqual(self.finish(asset), 0)

    def test_promotion_requires_success_matching_project_owner_commit_and_attempt(self):
        self.job(10)
        f = self.reserve("artifact", 10)
        release = self.release()

        def promote(r=release, repo=1, owner=11):
            return self.db.execute(PROMOTE, ("build.zip", r, repo, 10, owner)).rowcount

        self.assertEqual(self.finish(f), 1)
        for status in ("running", "failed", "cancelled"):
            self.db.execute("UPDATE rf_runs SET state=?", (status,))
            self.assertIsNone(self.one(BUNDLE, 1, 10))
            self.assertEqual(promote(), 0)
        self.db.execute("UPDATE rf_runs SET state='success'")
        self.assertEqual(promote(self.release("other", oid="c" * 40)), 0)
        self.assertEqual(promote(self.release(repo=2), 2, 22), 0)
        self.assertEqual(promote(owner=22), 0)
        self.assertIsNone(self.one(BUNDLE, 2, 10))
        self.assertEqual(self.one(BUNDLE, 1, 10), (f, 6, DIGEST))
        self.assertEqual(promote(), 1)
        with self.assertRaises(sqlite3.IntegrityError):
            promote()
        self.db.execute("UPDATE rf_runs SET attempt=2")
        self.assertIsNone(self.one(BUNDLE, 1, 10))
        self.assertEqual(promote(self.release("next")), 0)

    def test_fan_in_requires_explicit_dependency_and_same_repo(self):
        permitted = sql(STORAGE, "SELECT 1 FROM rf_ci_downloads")
        self.output(10)
        self.job(11)
        self.job(12, repo=2)
        self.assertIsNone(self.one(permitted, 11, 10))
        self.db.executemany("INSERT INTO rf_ci_downloads VALUES (?,?)", [(11, 10), (12, 10)])
        self.assertEqual(self.one(permitted, 11, 10), (1,))
        self.assertIsNotNone(self.one(BUNDLE, 1, 10))
        self.assertIsNone(self.one(BUNDLE, 2, 10))
        self.db.execute("UPDATE rf_files SET expires=unixepoch()")
        self.assertIsNone(self.one(BUNDLE, 1, 10))
        self.assertEqual(self.db.execute(PROMOTE, ("bundle", self.release(), 1, 10, 11)).rowcount, 0)

    def test_asset_limit_rechecked_at_link_and_promotion(self):
        release = self.release()
        eligible = sql(STORAGE, "SELECT 1 FROM rf_releases r")
        self.assertIsNone(self.one(eligible, release, 2))
        self.assertEqual(self.one(eligible, release, 1), (1,))
        other = self.reserve(repo=2)
        self.assertEqual(self.finish(other), 1)
        self.assertEqual(self.db.execute(LINK, ("other", release, other)).rowcount, 0)
        for i in range(65):
            f = self.reserve()
            self.assertEqual(self.finish(f), 1)
            self.assertEqual(self.db.execute(LINK, (str(i), release, f)).rowcount, int(i < 64))
        self.assertIsNone(self.one(eligible, release, 1))
        self.output(10)
        self.assertEqual(self.db.execute(PROMOTE, ("bundle", release, 1, 10, 11)).rowcount, 0)

    def test_cache_exact_prefix_and_isolation(self):
        first = self.output(10, "cache", "cargo-1")
        second = self.output(11, "cache", "cargo-2")
        self.job(12)
        self.job(13, repo=2)

        def lookup(run=12, repo=1, owner=11, platform="linux-x64", key="cargo-1", prefix=0):
            return self.one(CACHE, run, repo, owner, platform, key, prefix, key)

        self.assertEqual(lookup(), (first, 6, DIGEST))
        self.assertIsNone(lookup(key="cargo-"))
        self.assertEqual(lookup(key="cargo-", prefix=1), (second, 6, DIGEST))
        self.assertIsNone(lookup(key="cargo%", prefix=1))
        self.assertIsNone(lookup(run=13, repo=2, owner=22))
        self.assertIsNone(lookup(run=13))  # A stale caller-supplied repo must not win.
        self.assertIsNone(lookup(owner=22))
        self.assertIsNone(lookup(platform="linux-arm64"))
        self.db.commit()
        for change in ("rf_runs SET branch='dev' WHERE id=12", "rf_runs SET label='mac' WHERE id=12",
                       "rf_ci_pipes SET event='pr' WHERE id=12", "rf_ci_pipes SET pr=2 WHERE id=12",
                       "rf_runs SET state='failed' WHERE id=10", "rf_runs SET attempt=2 WHERE id=10",
                       "rf_files SET digest=NULL", "rf_files SET expires=unixepoch()"):
            with self.subTest(change=change):
                self.db.execute("UPDATE " + change)
                self.assertIsNone(lookup())
                self.db.rollback()

    def test_lru_backfills_old_caches_and_reads_reorder_without_renewing_ttl(self):
        older = self.output(10, "cache", "old")
        younger = self.output(11, "cache", "recent")
        self.output(12)
        self.reserve("cache", 13)
        # Simulate the upgrade from the pre-LRU database.
        self.db.execute("DROP TABLE rf_cache_lru")
        self.install()
        order = "SELECT file FROM rf_cache_lru ORDER BY seq"
        self.assertEqual(self.db.execute(order).fetchall(), [(older,), (younger,)])
        self.job(14)
        hit = self.one(CACHE, 14, 1, 11, "linux-x64", "old", 0, "old")
        expiry = self.one("SELECT expires FROM rf_files WHERE id=?", older)
        self.db.execute(TOUCH, (hit[0],))
        self.install()
        self.assertEqual(self.db.execute(order).fetchall(), [(younger,), (older,)])
        self.assertEqual(self.one("SELECT expires FROM rf_files WHERE id=?", older), expiry)

    def test_cache_budget_evicts_lru_bytes_after_verified_write_and_gc_unlinks(self):
        first = self.output(10, "cache", "first")
        second = self.output(11, "cache", "second")
        self.db.execute("UPDATE rf_files SET size=10 WHERE id=?", (second,))
        self.job(12, repo=2)
        foreign = self.reserve("cache", 12, repo=2)
        self.assertEqual(self.finish(foreign), 1)
        artifact = self.output(13)
        asset = self.reserve()
        self.assertEqual(self.finish(asset), 1)
        self.db.execute(LINK, ("file", self.release(), asset))
        pending = self.reserve("cache", 14)
        for f in (first, second, foreign, first):
            self.db.execute(TOUCH, (f,))
        stale = self.blobs / str(second)
        stale.write_bytes(b"0123456789")
        self.job(15)
        incoming = self.reserve("cache", 15)
        self.db.commit()
        self.assertEqual(self.finish(incoming), 1)
        self.db.execute(TOUCH, (incoming,))
        self.db.execute(TRIM, (1, 12))
        self.assertEqual(self.db.execute("SELECT id FROM rf_unlink").fetchall(), [(second,)])
        self.db.rollback()
        self.assertIsNone(self.one("SELECT id FROM rf_unlink"))
        self.assertEqual(self.one("SELECT size FROM rf_files WHERE id=?", second), (10,))
        self.assertEqual(self.finish(incoming), 1)
        self.db.execute(TOUCH, (incoming,))
        self.db.execute(TRIM, (1, 12))
        self.db.commit()
        self.assertTrue(stale.exists())
        self.assertEqual({i for i, in self.db.execute("SELECT id FROM rf_files")},
                         {first, incoming, pending, artifact, asset, foreign})
        self.assertIsNone(self.one("SELECT seq FROM rf_cache_lru WHERE file=?", second))
        housekeeping.collect(self.db, self.data)
        self.assertFalse(stale.exists())
        self.assertIsNone(self.one("SELECT id FROM rf_unlink"))

    def test_expired_entries_are_evicted_before_live_entries(self):
        active = self.output(10, "cache", "live")
        expired = self.output(11, "cache", "old")
        incoming = self.output(12, "cache", "new")
        for f in (active, expired, incoming):
            self.db.execute(TOUCH, (f,))
        self.db.execute("UPDATE rf_files SET expires=unixepoch() WHERE id=?", (expired,))
        self.db.execute(TRIM, (1, 12))
        self.assertEqual(self.db.execute("SELECT id FROM rf_unlink").fetchall(), [(expired,)])
        self.assertEqual(self.one(USAGE, 1), (12,))

    def test_cleanup_keeps_promoted_blob_until_last_link_disappears(self):
        f = self.output(10)
        path = self.blobs / str(f)
        path.write_bytes(b"sample")
        first, second = self.release(), self.release("v4")
        for r in (first, second):
            self.assertEqual(self.db.execute(PROMOTE, ("build.zip", r, 1, 10, 11)).rowcount, 1)
        self.db.execute("UPDATE rf_files SET expires=unixepoch()")
        self.db.execute("DELETE FROM rf_releases WHERE id=?", (first,))
        housekeeping.collect(self.db, self.data)
        self.assertIsNone(self.one(BUNDLE, 1, 10))
        self.assertEqual(self.one(ASSET, 1, second, "build.zip"), (f, 6, DIGEST))
        self.assertIsNone(self.one(ASSET, 2, second, "build.zip"))
        self.assertEqual(path.read_bytes(), b"sample")
        self.assertEqual(self.one(USAGE, 1), (6,))
        self.db.execute("DELETE FROM rf_releases WHERE id=?", (second,))
        housekeeping.collect(self.db, self.data)
        self.assertFalse(path.exists())
        self.assertEqual(self.one(USAGE, 1), (0,))

    def test_rolled_back_reservation_does_not_schedule_preexisting_file_for_cleanup(self):
        path = self.blobs / "1"
        path.write_bytes(b"restored file")
        with self.assertRaises(FileExistsError), self.db:
            number = self.reserve()
            with (self.blobs / str(number)).open("xb"):
                self.fail("overwrote a restored file")
        self.assertEqual(self.one(USAGE, 1), (0,))
        self.assertIsNone(self.one("SELECT id FROM rf_unlink"))
        housekeeping.collect(self.db, self.data)
        self.assertEqual(path.read_bytes(), b"restored file")

    def test_cleanup_keeps_collision_and_only_reclaims_linked_names(self):
        lost, linked = self.reserve(), self.reserve()
        self.db.execute(sql(STORAGE, "INSERT INTO rf_blob_layout", "VALUES(?,0)"), (lost,))
        self.db.execute(sql(STORAGE, "INSERT INTO rf_blob_layout", "VALUES(?,0)"), (linked,))
        self.db.execute(sql(STORAGE, "UPDATE rf_blob_layout SET published=1"), (linked,))
        self.assertEqual(self.finish(linked), 1)
        for n in (lost, linked):
            obj = self.blobs / f"object-{n}"
            obj.write_bytes(b"sample")
            obj.chmod(0o400)
            (self.blobs / str(n)).write_text("unowned")
        self.db.execute("DELETE FROM rf_repos WHERE id=1")
        housekeeping.collect(self.db, self.data)
        self.assertEqual((self.blobs / f"object-{lost}").read_bytes(), b"sample")
        self.assertFalse((self.blobs / f"object-{linked}").exists())
        self.assertEqual((self.blobs / str(linked)).read_text(), "unowned")
        self.assertIsNone(self.one("SELECT file FROM rf_blob_layout"))
        self.assertIsNone(self.one("SELECT id FROM rf_unlink"))

    def test_cleanup_defers_during_migration_and_on_root_replacement(self):
        n = self.reserve()
        self.db.execute("UPDATE rf_files SET expires=0")
        self.db.execute("DELETE FROM rf_blob_root")
        housekeeping.collect(self.db, self.data)
        self.assertEqual(self.one(USAGE, 1), (6,))
        self.install()
        original = self.data / "old-root"
        self.blobs.rename(original)
        self.blobs.mkdir(mode=0o700)
        (self.blobs / str(n)).write_text("replacement")
        housekeeping.collect(self.db, self.data)
        self.assertEqual(self.one(USAGE, 1), (6,))
        self.assertEqual((self.blobs / str(n)).read_text(), "replacement")
        self.blobs.rename(self.data / "replacement")
        original.rename(self.blobs)
        housekeeping.collect(self.db, self.data)
        self.assertEqual(self.one(USAGE, 1), (0,))

    def test_cleanup_retries_unlink_after_repo_cascade_and_missing_files(self):
        f = self.reserve()
        path = self.blobs / str(f)
        path.write_bytes(b"sample")
        self.reserve()  # Reservation committed before file creation.
        self.db.execute("DELETE FROM rf_repos WHERE id=1")
        with patch.object(housekeeping.os, "unlink", side_effect=PermissionError):
            housekeeping.collect(self.db, self.data)
        self.assertEqual(self.one("SELECT count(*) FROM rf_unlink"), (1,))
        self.assertTrue(path.exists())
        housekeeping.collect(self.db, self.data)
        self.assertFalse(path.exists())
        self.assertIsNone(self.one("SELECT id FROM rf_unlink"))


if __name__ == "__main__":
    unittest.main()
