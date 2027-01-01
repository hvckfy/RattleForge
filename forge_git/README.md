# forge_git

The service owns a private absolute storage root. Create it before startup.
Use `repo_path(root, id)` with a positive database ID and serialize creation
for an unpublished reservation. The new directory has mode 0700. A retry can
resume an empty private directory or recognize an initialized private bare
repository with the same HEAD and no refs. Other interrupted states need
inspection. Initialization never removes existing files. Directory checks reject
observed links and assume local users cannot replace the hierarchy or edit
repository metadata concurrently.

Resolve a branch once and pass the resulting full commit ID to the other
calls. Authorization and the choice of visible commit belong to the caller.
The tree root is `""`. Names, authors and subjects must be UTF-8. Blob and
README contents are raw bytes. A symlink blob contains the target string.
The README search considers only regular files in the root.

## Package-backed reads

The root module pins `rattle_git` 0.1.0 from the Fang 0.2.1 checkout and
`rattle_process` 0.2.0. The package checks bare storage and object format,
reads symbolic HEAD, resolves branches, captures and peels tags, and reads
commit lists, trees and blobs. It also checks ancestry and generates
complete patches. A Git object ID must have the width of the repository,
including in SHA-256 repositories where a 40-character prefix could be
ambiguous. A truncated patch maps to `Error::Limit`.

`Reader` reuses a checked repository within one browser view. The README
selector uses the displayed root entries. The service still selects a
database ID, checks access and reachability, and enforces branch rules.
It also retains Git's message formatting and specialized history views,
push attribution and all writes. In particular, branch creation and
deletion, edits and merges still use their original locked ref checks.
Opening a reader performs an additional Git format check. No reader,
branch tip or grant is cached across requests.

[Code history and review](../docs/history.md) covers the user-facing views.
Call `visible_commit` before using an externally supplied full SHA with low-level
plumbing. The snapshot helpers verify reachability against branches and tags.
The browser streams ZIP and tar.gz snapshots under the [Git download limit](../forge_git_http/README.md#transfer-limits).

Pull requests compare two immutable snapshots per review. A fast-forward requires an
ancestor relationship and a changed tree. Git verifies both original branch
tips under the locks of one update-ref transaction. Reconcile a timeout or
failed database update by checking the target tip and commit ancestry.

The web branch deletion operation requires the full expected commit ID.
It rejects default and protected branches, and atomically verifies a second
surviving branch alongside the deletion under `refs/heads/`. This works even
when the repository's symbolic HEAD points to an unborn branch. It does
not delete tags or run garbage collection.

The legacy email report visits all local branches in a single traversal. A shared commit
counts once. The result has 84 UTC days ending today, filtered by the exact
author email. The traversal inspects at most 10,000 commits plus one sentinel
and 1 MiB of metadata. Larger histories return an error without partial counts.

Each child has a ten-second deadline. Captures over 1 MiB, more than 1024
branches, more than 4096 entries in one directory and history requests above
100 commits fail with `Error::Limit`. Git's own disk and memory use need
deployment-level limits.

On x86-64 Linux with glibc 2.34 or newer and Git with merge-tree --write-tree in /usr/bin or /bin, the
standalone probe checks version and inputs. The Python fixture creates local
repositories and exercises actual pushes, SHA-1 and SHA-256 fast-forwards,
stale branch checks, divergent histories and the diff byte limit.

```sh
bazel build //forge_git:git_probe
bazel-bin/forge_git/git_probe
python3 forge_git/tests/test_git.py bazel-bin/forge_git/git_probe
```

## Editing a file in the browser

Writers can add, edit, move or remove regular UTF-8 files on a populated branch. The editor accepts up to 32 KiB and 16 path components, preserves the
executable bit and the original LF or CRLF convention, and refuses mixed
line endings, other control bytes (except tab), binary data, symlinks and
submodules. Use a Git client for those files or very large directory trees
(1 MiB or 4,096 entries per directory, 2 MiB of tree listings per edit).

The commit has the signed-in account as author with a local synthetic email.
No worktree, host file path or temporary shared index is used. Only trees on
the affected paths are rebuilt; unchanged entries retain their original
object IDs. The server rechecks the session and write grant before atomically
updating the branch from the exact tip shown in the editor. If a push wins
the race, the editor shows the submitted text to copy rather than overwriting
that push. A timeout after the last Git operation can leave its result
uncertain: revisit the branch before retrying.
