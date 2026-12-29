# Code history and review

## Browse a commit

Select a message in **Commits**, the repository header, the commit graph or
a file's **History**. The page shows the commit message, author, date, parents,
a collapsible patch per file and any related issues, reviews, releases or
Actions runs. For merges the default comparison uses the first parent.
The initial commit is compared with the empty tree.

**Compare with** takes a full commit ID, branch or tag. Changes run from the
chosen base to the displayed commit. Use **Swap** for the opposite direction.

**Files** opens the complete tree at that commit. The folder icon on each
history row goes there directly. Breadcrumbs, file search, Markdown and
archives keep the selected commit. Editing is disabled in this view.
A writer can use the branch or tag tool to start at this commit.
The plus signs create the selected ref without overwriting an existing name.

**Clone** shows SSH and HTTPS remotes. Set the server's RF_SSH_HOST to the
SSH hostname when it differs from the HTTPS domain. The SSH remote uses the
git account. ZIP and tar.gz links download the selected snapshot, including
a directory prefix with the short SHA. Git archive attributes apply.

## Find a change

* **History** follows file renames and lists up to 100 commits.
* **Blame** (Авторы строк) associates each line with the last commit that
  changed it. Click that commit to see the patch. A line number opens its
  history.
* In the source viewer, click a line number or Shift-click another number
  to share a range. **Copy link** uses the full commit ID. A single selected
  line also offers **Line history**. This helper requires JavaScript and
  line numbers, shown for files with up to 20,000 lines.

A snapshot URL accepts only a full commit SHA reachable from a branch or tag.
A force-push or branch deletion may make an old comparison unavailable.
The service caps Git metadata, blame output and patches at 1 MiB per command.
Use a local Git client for larger output, non-UTF-8 patches and source archives
over 8 MiB. File previews for PNG, GIF, JPEG and WebP use the 1 MiB blob limit.

## Review a moving branch

Open pull requests show the current branch tips on refresh. Line comments
keep the reviewed IDs and diff row. Outdated comments link back to their
original comparison. A changed tip invalidates a pending merge or comment
submission. Refresh and review the new changes before submitting again.

| Method | Result on the target branch |
| --- | --- |
| Fast-forward | Advance to the reviewed head if it descends from the base. |
| Merge commit | Combine the trees in a new commit with two parents. |
| Squash | Combine the changes in a single commit with one parent. |
| Rebase | Advance directly when possible or replay up to 32 linear commits, retaining authors and messages. |

Merge and squash use git merge-tree --write-tree. Replaying a diverged
series also requires git merge-tree --merge-base. The server refuses
conflicts and never force-updates the source branch. On protected branches,
bring the base into the source first. A merge requires passing Actions results
for the reviewed head, including any required benchmark verdicts.

**Close without merging** preserves the conversation and leaves both branch
tips alone. Closing or merging ends the review. See
[the pull-request library](../forge_pull/README.md) for transaction boundaries
and recovery after interrupted commands.
