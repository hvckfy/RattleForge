"""Exercise the Git SSH helper locally, with no network service or login shell."""

import argparse
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import tempfile


HOST = "git@forge.invalid"
URL = HOST + ":alice/Demo.git"
ENV = {
    "PATH": "/usr/bin:/bin",
    "LC_ALL": "C",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Fixture",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_ALLOW_PROTOCOL": "ssh",
    "GIT_SSH_VARIANT": "ssh",
}

# Git starts this fixture as its SSH client. OpenSSH's signature check is
# outside the test. The invoked command is the exact argv returned by lookup.
CLIENT = """#!/usr/bin/env python3
import os
import sys

if len(sys.argv) < 3 or sys.argv[-2] != "git@forge.invalid":
    raise SystemExit(2)
args = os.environ["FIXTURE_FORCE"].split(" ")
env = {"SSH_ORIGINAL_COMMAND": sys.argv[-1], "GIT_PROTOCOL": os.environ.get("GIT_PROTOCOL", "")}
os.execve(args[0], args, env)
"""


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def lookup(helper, data, body, key_id):
    result = subprocess.run(
        [helper, "keys", data, "git", "ssh-ed25519", body],
        capture_output=True, check=True, timeout=10, env=ENV, text=True,
    )
    if key_id is None:
        check(result.stdout == "", "Revoked key still accepted")
        return None
    expected = f"{helper} serve {data} {key_id} {body}"
    check(result.stdout == f'restrict,command="{expected}" ssh-ed25519 {body}\n',
          "Unexpected authorized_keys line")
    return result.stdout.split('"')[1]


def git(root, command, *args, refused=False):
    env = dict(ENV, GIT_SSH=str(root / "client"), FIXTURE_FORCE=command)
    result = subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, timeout=60)
    check((result.returncode != 0) == refused, f"Unexpected Git result for {args[0]}")
    return result.stdout.strip()


def setup(helper, root, db):
    def key(symbol):
        return "AAAAC3NzaC1lZDI1NTE5AAAAI" + symbol * 43

    alice, bob = key("B"), key("C")
    with db:
        db.execute("""INSERT INTO rf_users(name,password_hash,admin)
                      SELECT 'bob',password_hash,0 FROM rf_users WHERE name='alice'""")
        db.execute("INSERT INTO rf_repos(owner_id,name,private,ready) VALUES(1,'Demo',1,1)")
        db.execute("INSERT INTO rf_ssh_keys(user_id,body) VALUES(1,?),(2,?)", (alice, bob))
    owner = lookup(helper, root, alice, 1)
    reader = lookup(helper, root, bob, 2)
    return owner, reader, bob


def exercise(helper, root, db):
    git(root, "", "init", "--bare", "--template=", "--initial-branch=main", "repos/1.git")
    owner, reader, body = setup(helper, root, db)
    git(root, owner, "init", "--template=", "--initial-branch=main", "work")
    payload = secrets.token_bytes(9 * 1024 * 1024 + 127)
    (root / "work" / "data.bin").write_bytes(payload)
    git(root, owner, "-C", "work", "add", "data.bin")
    git(root, owner, "-C", "work", "commit", "-m", "Binary transfer")
    git(root, owner, "-C", "work", "push", URL, "HEAD:main")
    git(root, reader, "ls-remote", URL, refused=True)

    with db:
        db.execute("INSERT INTO rf_members(repo_id,user_id,can_write) VALUES(1,2,0)")
    git(root, reader, "-c", "protocol.version=2", "clone", "--template=", URL, "copy")
    check((root / "copy" / "data.bin").read_bytes() == payload, "Binary clone mismatch")
    git(root, reader, "-C", "copy", "commit", "--allow-empty", "-m", "Next")
    git(root, reader, "-C", "copy", "push", "origin", "HEAD:main", refused=True)
    with db:
        db.execute("UPDATE rf_members SET can_write=1 WHERE repo_id=1 AND user_id=2")
    git(root, reader, "-C", "copy", "push", "origin", "HEAD:main")
    git(root, reader, "-C", "copy", "push", "origin", "HEAD:second")
    check(db.execute("SELECT user_id,key_id,count(*) FROM rf_push_commits GROUP BY user_id,key_id ORDER BY user_id").fetchall()
          == [(1, 1, 1), (2, 2, 1)], "SSH push attribution or branch deduplication failed")
    head = git(root, reader, "-C", "copy", "rev-parse", "HEAD")
    check(git(root, owner, "ls-remote", URL, "refs/heads/main").split()[0] == head,
          "Push from a newly granted writer did not reach main")

    git(root, "", "-C", "repos/1.git", "config", "--add", "receive.hideRefs", "refs/heads/main")
    git(root, reader, "-C", "copy", "commit", "--allow-empty", "-m", "Protected")
    git(root, reader, "-C", "copy", "push", "origin", "HEAD:main", refused=True)
    check(git(root, owner, "ls-remote", URL, "refs/heads/main").split()[0] == head,
          "Protected branch moved through SSH")
    with db:
        db.execute("DELETE FROM rf_ssh_keys WHERE id=2")
    lookup(helper, root, body, None)
    git(root, reader, "ls-remote", URL, refused=True)
    with db:
        db.execute("INSERT INTO rf_ssh_keys(user_id,body) VALUES(2,?)", (body,))
    fresh = lookup(helper, root, body, 3)
    git(root, reader, "ls-remote", URL, refused=True)
    git(root, fresh, "-c", "protocol.version=0", "ls-remote", URL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("helper", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="rf-transport-", dir="/tmp") as directory:
        root = Path(directory).resolve()
        (root / "repos").mkdir(mode=0o700)
        helper = root / "rattleforge_ssh"
        helper.symlink_to(args.helper.resolve(strict=True))
        client = root / "client"
        client.write_text(CLIENT, encoding="utf-8")
        client.chmod(0o700)
        env = dict(ENV, RF_DATA=str(root), RF_SESSION_KEY=secrets.token_hex(32),
                   RF_INVITE_KEY=secrets.token_hex(32), RF_GIT_KEY=secrets.token_hex(32),
                   RF_BOOTSTRAP_PASSWORD=secrets.token_hex(16))
        subprocess.run([args.server.resolve(strict=True), "bootstrap", "alice"],
                       env=env, cwd=root, check=True, timeout=30)
        db = sqlite3.connect(root / "forge.db")
        try:
            exercise(helper, root, db)
        finally:
            db.close()
    print("Local Git SSH transport checks passed")


if __name__ == "__main__":
    main()
