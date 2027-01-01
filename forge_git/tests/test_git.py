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


def pull_fixture(base, algorithm):
    root = base / algorithm
    root.mkdir()
    repo = root / "7.git"
    git(root, "init", "--bare", "--template=", "--initial-branch=main",
        f"--object-format={algorithm}", repo)

    def commit(branch, contents, parent=None):
        blob = git(repo, "hash-object", "-w", "--stdin", data=contents)
        tree = git(repo, "mktree", "-z", data=f"100644 blob {blob}\tfile\0".encode())
        ancestry = ["-p", parent] if parent else []
        oid = git(repo, "commit-tree", tree, "-m", branch, *ancestry)
        git(repo, "update-ref", "refs/heads/" + branch, oid)
        return oid

    first = commit("main", b"one\n")
    head = commit("feature/saved", b"two\n", first)
    commit("next", b"three\n", head)
    commit("other", b"other\n", first)
    commit("empty", b"one\n", first)
    commit("large", b"x" * (1 << 20), first)
    orphan = git(repo, "commit-tree", first + "^{tree}", "-m", "Unpublished")
    # The source changes an independent file so that rebase must actually
    # replay one commit and keep the original author and message.
    original_tree = git(repo, "ls-tree", first)
    independent = git(repo, "hash-object", "-w", "--stdin", data=b"reviewed")
    tree = git(repo, "mktree", data=(original_tree + "\n100644 blob " + independent + "\tnote\n").encode())
    source = git(repo, "commit-tree", tree, "-p", first, "-m", "Independent", "-m", "Original body")
    git(repo, "update-ref", "refs/heads/independent", source)
    probe("pull", root, orphan)
    replayed = git(repo, "rev-parse", "refs/heads/replayed")
    assert git(repo, "rev-parse", replayed + "^") == head
    assert git(repo, "rev-parse", "refs/heads/independent") == source
    for fmt in ("%an <%ae> %aI", "%B"):
        assert git(repo, "show", "-s", "--format=" + fmt, source) == git(repo, "show", "-s", "--format=" + fmt, replayed)
    assert git(repo, "show", replayed + ":note") == "reviewed"
    assert git(repo, "show", replayed + ":file") == "two"
    assert git(repo, "rev-parse", "refs/heads/main") == head
    assert git(repo, "rev-parse", "refs/heads/feature/saved") == head


def refs_fixture(base):
    root = base / "guarded"
    root.mkdir()
    repo = root / "7.git"
    git(root, "init", "--bare", "--template=", "--initial-branch=unborn", repo)
    tree = git(repo, "mktree")
    live = git(repo, "commit-tree", tree, "-m", "Live")
    git(repo, "update-ref", "refs/heads/live", live)
    archive = git(repo, "commit-tree", tree, "-m", "Only on an annotated tag")
    git(repo, "tag", "-a", "archive", "-m", "Keep for review", archive)
    probe("refs", root, archive)
    assert git(repo, "symbolic-ref", "HEAD") == "refs/heads/unborn"
    assert git(repo, "for-each-ref", "--format=%(refname)") == "refs/heads/live"
    assert git(repo, "rev-parse", "refs/heads/live") == live


def activity_fixture(base):
    root = base / "activity"
    root.mkdir()
    repo = root / "7.git"
    probe("init", root)
    email = "dev+work@example.invalid"
    today = 20000 * 86400

    def record(ref, i, timestamp, address=email):
        message = str(i)
        return (f"commit {ref}\n"
                f"author Developer <{address}> {timestamp} -0800\n"
                f"committer Other <other@example.invalid> {1000000000 + i} +0000\n"
                f"data {len(message)}\n{message}\n\n")

    first = today - 83 * 86400
    data = "".join(record("refs/heads/main", i, timestamp)
                   for i, timestamp in enumerate([first - 1, first, today - 1, today, today + 86400]))
    data += record("refs/heads/main", 5, today, email.upper())
    data += record("refs/heads/other", 6, today + 86399)
    data += record("refs/tags/archive", 7, today)
    git(repo, "fast-import", "--quiet", data=data.encode())
    git(repo, "update-ref", "refs/heads/shared", "refs/heads/main")
    probe("activity", root)
    data = "".join(record("refs/heads/long", i, today) for i in range(10001))
    git(repo, "fast-import", "--quiet", data=data.encode())
    probe("too-many-commits", root)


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
    git(work, "tag", "-a", "main", "-m", "Annotated tag", first)
    git(work, "tag", "blob-tag", "HEAD:README")
    git(work, "push", repo, "refs/heads/main", "feature/one", "refs/tags/*:refs/tags/*")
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
        base = Path(directory).resolve()
        fixture(base)
        refs_fixture(base)
        activity_fixture(base)
        pull_fixture(base, "sha1")
        pull_fixture(base, "sha256")
    print("System Git integration checks passed")
