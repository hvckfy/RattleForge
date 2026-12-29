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
