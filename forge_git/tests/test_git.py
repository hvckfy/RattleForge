"""Linux integration checks. Pass the built git_probe as the only argument."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile


PROBE = Path(sys.argv[1]).resolve()
ENV = {
    "PATH": "/usr/bin:/bin",
    "LC_ALL": "C",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_AUTHOR_NAME": "Test Person",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_AUTHOR_DATE": "1700000000 +0000",
    "GIT_COMMITTER_NAME": "Committer",
    "GIT_COMMITTER_EMAIL": "committer@example.invalid",
    "GIT_COMMITTER_DATE": "1700000001 +0000",
}


def git(directory, *args, data=b""):
    return subprocess.run(
        ["git", "-C", directory, *args], input=data, capture_output=True,
        check=True, env=ENV, timeout=30,
    ).stdout.strip().decode("ascii")


def probe(*args):
    # A parent process's Git context must not affect any repository operation.
    env = dict(os.environ, GIT_DIR="/missing", GIT_OBJECT_DIRECTORY="/missing")
    subprocess.run([PROBE, *args], check=True, timeout=60, env=env)


def fixture(base):
    root = base / "storage with spaces"
    root.mkdir()
    repo = root / "7.git"
    probe("init", root)
    assert repo.stat().st_mode & 0o777 == 0o700
    assert git(repo, "symbolic-ref", "HEAD") == "refs/heads/main"
    assert git(repo, "rev-parse", "--is-bare-repository") == "true"

    retry = base / "interrupted"
    (retry / "7.git").mkdir(mode=0o700, parents=True)
    probe("init", retry)
    alias = base / "alias"
    alias.symlink_to(root, target_is_directory=True)
    probe("symlink", alias)
    other = base / "other"
    other.mkdir()
    (other / "7.git").symlink_to(repo, target_is_directory=True)
    probe("symlink", other)

    work = base / "client"
    git(base, "init", "--initial-branch=main", "--template=", work)
    git(work, "commit", "--allow-empty", "-m", "First commit")
    first = git(work, "rev-parse", "HEAD")
    git(work, "branch", "feature/one")
    git(work, "tag", "tag-only")
    (work / "docs").mkdir()
    (work / "docs" / "-a b\tc\nфайл").write_bytes(b"\0\xff\x01")
    (work / "link").symlink_to("/etc/passwd")
    (work / "empty").touch()
    (work / "boundary").write_bytes(bytes(1 << 20))
    (work / "large").write_bytes(bytes((1 << 20) + 1))
    (work / "ReadMe.MD").write_bytes(b"# Version 2\n")
    (work / "README").write_bytes(b"Lower priority")
    git(work, "add", "--all")
    git(work, "commit", "-m", "Second commit", "-m", "Body on\nmore than one line")
    tip = git(work, "rev-parse", "HEAD")
    git(work, "push", repo, "main", "feature/one", "refs/tags/tag-only")
    git(repo, "replace", tip, first)
    probe("snapshot", root, first, tip)

    blob = git(repo, "hash-object", "-w", "--stdin").encode()
    prefix = b"100644 blob " + blob + b"\t"
    tree = git(repo, "mktree", "-z", data=prefix + b"\xff\0")
    probe("non-utf8", root, git(repo, "commit-tree", tree, "-m", "Non-UTF-8"))
    entries = b"".join(prefix + str(i).encode() + b"\0" for i in range(4097))
    tree = git(repo, "mktree", "-z", data=entries)
    probe("too-many-entries", root, git(repo, "commit-tree", tree, "-m", "Many entries"))
    refs = "".join(f"create refs/heads/x{i} {first}\n" for i in range(1023))
    git(repo, "update-ref", "--stdin", data=refs.encode())
    probe("too-many-branches", root)


if __name__ == "__main__":
    probe()
    with tempfile.TemporaryDirectory() as directory:
        fixture(Path(directory).resolve())
    print("System Git integration checks passed")
