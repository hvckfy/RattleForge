# Pull requests

Each proposal stores its repository, both local branch names and the two
opening IDs. The current view follows both live refs while the PR remains
open. A general comment uses line zero. Positive line numbers index the
unified diff starting at one. Each comment stores the reviewed IDs.
The version 2 migration pins legacy comments to their opening comparison.
Use current, comment_reviewed, merge_reviewed and close_current for the web
and MCP handlers. See [Code history and review](../docs/history.md).

The application supplies the authenticated viewer and resolves the storage
path with `forge_git::repo_path`. SQLite rechecks project visibility or write
permission on every operation. Lists and discussions return up to 32 entries
in descending order. Use zero for the first page. Pass the last proposal
number or comment ID to request older entries. Only open proposals accept
comments.

## Reviewed merges

A single `forge_git::Reader` resolves both branch tips for review. Each
resolution reads a live ref. At publication, `rattle_git` checks both
submitted tips together under Git ref locks. The source branch stays
unchanged for fast-forward, merge commit, squash and rebase. Protected branches require the target to be an ancestor
of the source and reject pending benchmark evaluations. The stored comparison
updates only when the transaction succeeds. If the process crashes after Git
publication but before SQLite commit, inspect the target history and close
the PR manually once integration is confirmed. Never repeat a squash or
rebase blindly after such an interruption.

## Legacy fast-forward recovery

`merge` reserves a SQLite write transaction, checks write access, stages the
merged state, then calls Git while the SQL change is still private. Git checks
both reviewed branch tips in its own ref transaction. SQLite commits only
after Git reports success. A slow Git operation can temporarily block other
database writers.

After an interruption the database may still show an open proposal whose
target already advanced. A writer can repeat the merge. If the original
base is an ancestor of the reviewed head and the reviewed head is already
in the target's history, the retry records the integration without updating
Git. A manual fast-forward has the same effect. A different target history
causes a conflict. An ambiguous Git failure leaves the proposal open for a
retry. A completed proposal is idempotent and subsequent pushes do not
reopen it.
