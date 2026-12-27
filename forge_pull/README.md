# Pull requests

Each proposal stores its repository, both local branch names and the two
full object IDs the server resolved at creation. New branch tips require a
new proposal. Comment zero addresses the proposal. A positive comment line
indexes the unified diff of that exact pair, starting at one. The web handler
checks the selected line against the diff before calling `comment`.

The application supplies the authenticated viewer and resolves the storage
path with `forge_git::repo_path`. SQLite rechecks project visibility or write
permission on every operation. Lists and discussions return up to 32 entries
in descending order. Use zero for the first page. Pass the last proposal
number or comment ID to request older entries. Only open proposals accept
comments.

## Fast-forward recovery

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
