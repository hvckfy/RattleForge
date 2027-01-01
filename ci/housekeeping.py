"""Reclaim expired objects after metadata removal and untangle legacy names."""
import os
import stat


def collect(db, data):
    # An upgraded scheduler can start before the server migrates the database.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rf_blob_root'").fetchone():
        return
    try:
        root = os.open(data / "blobs", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        info = os.fstat(root)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            return
        _collect(db, root, (str(info.st_dev), str(info.st_ino)))
    finally:
        os.close(root)


def _collect(db, root, identity):
    # Serialize selection with startup migration. A missing stamp means the
    # service has not yet finished checking the directory for this database.
    with db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM rf_blob_root WHERE device=? AND inode=?", identity).fetchone():
            return
        db.execute("""DELETE FROM rf_files WHERE id IN (SELECT f.id FROM rf_files f
            WHERE f.expires<=unixepoch() AND NOT EXISTS
            (SELECT 1 FROM rf_release_files a WHERE a.file=f.id)
            ORDER BY f.expires LIMIT 64)""")
        # Layout records outlive the file row. An interrupted or colliding
        # anonymous draft never authorizes removing a named object.
        ids = db.execute("""SELECT u.id,b.published FROM rf_unlink u
            LEFT JOIN rf_blob_layout b ON b.file=u.id
            WHERE NOT EXISTS (SELECT 1 FROM rf_files f WHERE f.id=u.id)
            ORDER BY u.id LIMIT 64""").fetchall()
    for number, published in ids:
        if type(number) is not int or number <= 0:
            continue
        if published != 0:
            name = str(number) if published is None else f"object-{number}"
            try:
                entry = os.stat(name, dir_fd=root, follow_symlinks=False)
                if (not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.geteuid() or entry.st_nlink != 1
                        or (published == 1 and stat.S_IMODE(entry.st_mode) != 0o400)):
                    continue
                os.unlink(name, dir_fd=root)
            except FileNotFoundError:
                pass  # Replay after process exit between unlink and commit.
            except OSError:
                continue
        with db:
            db.execute("DELETE FROM rf_unlink WHERE id=?", (number,))
            db.execute("DELETE FROM rf_blob_layout WHERE file=?", (number,))
