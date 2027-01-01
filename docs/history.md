# Code history and review

## Browse a commit

Open **Commits** in the repository sidebar to see up to 100 recent commits.
Pick a branch there, or use **History** beside the branch picker in **Code**
to keep the selected branch. The **Graph** icon beside **Find file** opens
up to 150 commits across branches and tags. Each graph row links to a commit.

Select a message or short SHA in the list, or the latest commit above the
file tree, to open **Changes**. The page shows the commit message, author,
date, parents and a collapsible patch per file. **Browse file** opens the
changed version. **Before deletion** opens the old version of a removed
file. Merge commits default to the first parent. The initial commit is
compared with the empty tree.

Related issues, pull requests, releases and Actions runs appear when linked
to that commit. If a **?** appears, hover over it or select it to see why
an automatic run was skipped. The owner can enable this under
**Settings → Actions**. When available, a [benchmark report](actions.md#compare-performance)
appears on the commit and on pull requests with that head SHA.

**Compare with** takes a full commit ID, branch or tag. Changes run from the
chosen base to the displayed commit. A branch takes precedence over a tag
of the same name. Choose **Swap** to reverse the comparison, or **Reset**
to restore the default patch.

## Browse or download a snapshot

**Files** opens the complete tree at that commit. The folder icon on each
history row goes there directly. Breadcrumbs, file search, Markdown and
archives keep the selected commit. Editing is disabled in this view.
A writer can use the branch or tag tool to start at this commit.
The plus signs create the selected ref without overwriting an existing name.

Choose **ZIP** or **tar.gz** beside the snapshot tabs to download the
selected revision under `source-<short SHA>/`. Git archive attributes apply.
[Snapshot downloads](git-transport.md) stream from the selected commit and
share the Git HTTP transfer pool. If a browser reports an interrupted
download, retry the same commit once capacity is available.

For a working copy with Git history, open **Clone** using the download arrow
beside the repository name. It shows the repository remotes even while
viewing an older commit. After cloning, use `git switch --detach <full-SHA>`
to inspect the same commit locally. The copy icon next to a short SHA
copies its full value.

- **SSH** uses the `git` account. Register an Ed25519 public key under
  account **Settings → SSH keys**. If SSH uses a different hostname from
  HTTPS, the server operator can set `RF_SSH_HOST`.
- **HTTPS** uses your account name and Git token. **Manage access** in the
  clone menu opens **Settings → HTTPS tokens**.

## Find a change

* Open a file and select **History** in the file toolbar. The list follows
  renames and shows up to 100 commits that changed the file.
* For a text file, **Blame** (Авторы строк) shows the author and commit
  that last changed each line. Select the commit to see the patch or the
  line number to see up to 100 changes to that line.
* In the source viewer, click a line number or Shift-click another number
  to share a range. **Copy link** uses the full commit ID. A single selected
  line also offers **Line history**. This helper requires JavaScript and
  line numbers, shown for files with up to 20,000 lines.

A snapshot URL accepts only a full commit SHA reachable from a branch or tag.
A force-push or branch deletion may make an old comparison unavailable.
The service caps Git metadata, blame output and patches at 1 MiB per command.
Use a local Git client for larger output and non-UTF-8 patches. See
[streamed snapshot limits](../forge_git_http/README.md#transfer-limits). File previews for PNG, GIF, JPEG and WebP use the 1 MiB blob limit.

## Review a moving branch

Select **Pull requests** in the repository sidebar and open a review. The
source and target links at the top open the two commits being compared.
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

Merge and squash use `git merge-tree --write-tree`. Replaying a diverged
series also requires `git merge-tree --merge-base`. The server refuses
conflicts and never force-updates the source branch.

For a protected target, bring the latest target commit into the source
branch before merging. Checks apply to the exact source branch and SHA.

- If the policy names required jobs, each must pass in the latest matching
  pull request pipeline for the current policy and this PR. A cancelled
  pipeline cannot qualify.
- Otherwise the latest Actions run for that branch and SHA must succeed.

Pending benchmark verdicts block the corresponding checks. See
[Actions and benchmarks](actions.md) for policy configuration.

**Close without merging** preserves the conversation and leaves both branch
tips alone. Closing or merging ends the review. See
[the pull-request library](../forge_pull/README.md) for transaction boundaries
and recovery after interrupted commands.
