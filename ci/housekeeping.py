"""Reclaim expired objects. Database references disappear before file cleanup.
Only positive server-allocated numeric filenames under RF_DATA/blobs are touched.
"""
import os
import stat


def collect(db, data):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rf_files'").fetchone():
        return
    root = data / "blobs"
    if not root.is_dir() or root.is_symlink() or stat.S_IMODE(root.stat().st_mode) & 0o077:
        return
    # Small transactions. The delete trigger records an unlink intent even for
    # cascades. Replaying a previous unlink after a crash is idempotent.
    with db:
        db.execute("""DELETE FROM rf_files WHERE id IN (SELECT f.id FROM rf_files f
            WHERE f.expires<=unixepoch() AND NOT EXISTS
            (SELECT 1 FROM rf_release_files a WHERE a.file=f.id)
            ORDER BY f.expires LIMIT 64)""")
    ids = db.execute("SELECT id FROM rf_unlink ORDER BY id LIMIT 64").fetchall()
    for (number,) in ids:
        if type(number) is not int or number <= 0:
            continue
        try:
            os.unlink(root / str(number))
        except FileNotFoundError:
            pass
        except OSError:
            continue
        with db:
            db.execute("DELETE FROM rf_unlink WHERE id=?", (number,))
