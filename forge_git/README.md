# forge_git

The service owns a private absolute storage root. Create it before startup.
Use `repo_path(root, id)` with a positive database ID and serialize creation
for an unpublished reservation. The new directory has mode 0700. A retry can
resume an empty private directory or recognize an initialized private bare
repository with the same HEAD and no refs. Other interrupted states need
inspection. The library never removes existing files. Directory checks reject
observed links and assume local users cannot replace the hierarchy or edit
repository metadata concurrently.

Resolve a branch once and pass the resulting full commit ID to the other
calls. Authorization and the choice of visible commit belong to the caller.
The tree root is `""`. Names, authors and subjects must be UTF-8. Blob and
README contents are raw bytes. A symlink blob contains the target string.
The README search considers only regular files in the root.

Pull requests compare two immutable snapshots. A fast-forward requires an
ancestor relationship and a changed tree. Git verifies both original branch
tips under the locks of one update-ref transaction. Reconcile a timeout or
failed database update by checking the target tip and commit ancestry.

Activity visits all local branches in a single traversal. A shared commit
counts once. The result has 84 UTC days ending today, filtered by the exact
author email. The traversal inspects at most 10,000 commits plus one sentinel
and 1 MiB of metadata. Larger histories return an error without partial counts.

Each child has a ten-second deadline. Captures over 1 MiB, more than 1024
branches, more than 4096 entries in one directory and history requests above
100 commits fail with `Error::Limit`. Git's own disk and memory use need
deployment-level limits.

On x86-64 Linux with glibc 2.34 or newer and Git 2.29+ in /usr/bin or /bin, the
standalone probe checks version and inputs. The Python fixture creates local
repositories and exercises actual pushes, SHA-1 and SHA-256 fast-forwards,
stale branch checks, divergent histories and the diff byte limit.

```sh
bazel build //forge_git:git_probe
bazel-bin/forge_git/git_probe
python3 forge_git/tests/test_git.py bazel-bin/forge_git/git_probe
```
