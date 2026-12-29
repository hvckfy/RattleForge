"""Owner input bindings on a disposable smoke instance."""
import secrets
import sqlite3
from contextlib import closing

from smoke import check, project_target


def check_scoped(owner, member, runners, generation, root, post_runs, runner_id, expected):
    view = runners + "?tab=inputs"
    post = project_target(view, generation)
    value = secrets.token_hex(18)
    profile = {"action": "scoped-secret", "environment": "prod", "name": "SCOPED", "value": value}
    member.request(post, profile, status=403)
    owner.request(post, dict(profile, environment="a/b"), status=422)
    # A missing destination has to roll the entire selection back.
    owner.request(post, dict(profile, project="9999999"), status=403)
    check("SCOPED" not in owner.request(view), "Partial scope persisted")
    owner.request(post, profile, redirect=view)
    owner.request(post, dict(profile, environment="test"), redirect=view)
    owner.request(post, dict(profile, action="variable"), status=409)
    settings = owner.request(view)
    check(value not in settings and "SCOPED" in settings, "Scope hidden or secret exposed")
    with closing(sqlite3.connect(root / "forge.db")) as db:
        rows = db.execute("""SELECT a.id,b.environment FROM rf_action_inputs a
            JOIN rf_input_scopes b ON b.input=a.id WHERE a.repo_id=? AND b.name='SCOPED'
            AND a.plain IS NULL ORDER BY b.environment""", (generation,)).fetchall()
    check([r[1] for r in rows] == ["prod", "test"], "Incomplete scope bindings")
    for database in root.glob("forge.db*"):
        check(value.encode() not in database.read_bytes(), "Plaintext scoped secret reached SQLite")
    for binding, _ in rows:
        owner.request(post_runs, {"mode": "protected", "revision": expected + ":main",
                                  "runner": runner_id, "secret": str(binding)}, status=409)
        owner.request(post, {"action": "delete", "id": str(binding)}, redirect=view)
    check("SCOPED" not in owner.request(view), "Scope not revoked")

    # A shared scope rotates only the explicitly selected batch.
    with closing(sqlite3.connect(root / "forge.db")) as db:
        other = db.execute("SELECT id FROM rf_repos WHERE name='shared'").fetchone()[0]
        shared = dict(profile, project=str(other))
        owner.request(post, shared, redirect=view)
        sql = """SELECT a.repo_id,a.id,a.sealed FROM rf_action_inputs a
            JOIN rf_input_scopes b ON b.input=a.id WHERE b.name='SCOPED' ORDER BY a.repo_id"""
        before = db.execute(sql).fetchall()
        check(len(before)==2 and "shared" in owner.request(view), "Missing destination")
        current = next(i for r,i,_ in before if r==int(generation))
        replacement = secrets.token_hex(18)
        rotate = dict(action="rotate", id=current, value=replacement)
        member.request(post, rotate, status=403)
        owner.request(post, rotate, redirect=view)
        owner.request(post, rotate, status=409)
        after = db.execute(sql).fetchall()
        check(len(after)==2 and all(b[1]!=a[1] and b[2]!=a[2] for a,b in zip(after,before)),
              "Rotation did not replace every generation")
        check(replacement not in owner.request(view), "Rotated secret in settings")
        owner.request(post, profile, redirect=view)
        current = next(i for r,i,_ in db.execute(sql) if r==int(generation))
        owner.request(post, dict(rotate,id=current), redirect=view)
        detached = next(i for r,i,_ in db.execute(sql) if r==other)
        check(detached == next(i for r,i,_ in after if r==other), "Independent generation rotated")
        for r,i,_ in db.execute(sql).fetchall():
            target = view if r==int(generation) else "/alice/shared/runners?tab=inputs"
            owner.request(project_target(target,str(r)),dict(action="delete",id=i),redirect=target)
        check(not db.execute(sql).fetchall(), "Detached inputs remained")
