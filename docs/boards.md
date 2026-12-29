# Issues and boards

Open **Issues** and use **List** or **Board** at the upper right. Both views
show the same page of up to 50 issues. The count on a column applies to
that page. Existing links to `/<owner>/<repo>/issues` and
`/<owner>/<repo>/board` still work.

Writers can drag cards between columns or use the controls on a card or
an issue. The standard stages have icon buttons. If the board includes a
custom stage ID, choose a stage in the selector and confirm with the check
mark. If someone else moved the card first, the server shows its current
stage so you can review the move.

## Set up a workflow

Automatic moves require the [Actions scheduler](../ci/README.md). Manual
moves, links and board settings work without it.

1. As the repository owner, open **Settings → Issues and board**.
2. In **Builder**, choose **Add stage**. Enter `review` for **ID** and
   `Review` for **Name**. Use **Up** to move it before `done`.
   Keep **New issues** set to **To do** and **Closes** checked only
   on **Done**.
3. Under **Automatic moves**, choose **Add rule**. Select **Branch updated**,
   **Any open stage** and **Review**. Add a second rule with **PR merged**,
   **Any open stage** and **Done**. Select **Save**.
4. Open an issue and expand **Links & labels**. Enter the number of an open
   pull request in this repository, such as `#42`, in **PR # or branch**.
   Save the link. It includes the PR's source branch.
5. Push a commit to that branch and refresh the board after the scheduler
   runs. The card moves to **Review**. Merge the linked PR to move the
   card to **Done** on the next poll.

An issue can instead follow a branch such as `feature/settings`. A branch
link tracks pushes and CI. Link the PR itself for merge and close events.
Use `branch:#example` for a branch starting with a hash. Each issue has one
link. Clear the field and save to unlink it. Multiple issues can follow the
same PR. The card shows the last event that moved it until a manual move.

In the same form you can assign the owner or an explicit repository member
by username and set up to eight comma-separated labels. A label can occupy
64 UTF-8 bytes and the complete list including delimiters can occupy 256.

## Transfer settings

Switch between **Builder** and **YAML** to edit the same draft. Use
**Download YAML** to save `board.yml`. In another repository choose
**Import YAML**, review the stages and rules, then **Save**. Import does
not save automatically. Copying the YAML into the editor also works.
Saving replaces the destination's stages and rules. The file contains no
issue data, memberships, credentials or job logs. Committing `board.yml`
to a branch has no effect on the saved board.

This example adds **CI** and **Review**. A push or CI start moves an open
card to **CI**. From there, success moves it to **Review** and failure
returns it to **In progress**. Merging the linked PR closes the issue.
Configure [Actions](actions.md) separately to run checks. Without a run,
the card stays in **CI** after a push until another rule or a manual move
changes it.

```yaml
version: 1
initial: 'todo'
stages:
  - id: 'todo'
    name: ''
    closed: false
  - id: 'doing'
    name: ''
    closed: false
  - id: 'check'
    name: 'CI'
    closed: false
  - id: 'review'
    name: 'Review'
    closed: false
  - id: 'done'
    name: ''
    closed: true
rules:
  - event: push
    from: 'any'
    to: 'check'
  - event: ci_started
    from: 'any'
    to: 'check'
  - event: ci_success
    from: 'check'
    to: 'review'
  - event: ci_failed
    from: 'check'
    to: 'doing'
  - event: pr_merged
    from: 'any'
    to: 'done'
```

The editor accepts the block YAML subset above, up to 16 KiB of UTF-8.
Keep `version: 1`, the field order and the two-space indentation shown.
Use lowercase `true` or `false` for `closed`. Quote punctuation with single
quotes and double any apostrophe inside the string, as in `'Team''s review'`.
Blank lines and whole-line comments are allowed. Editing in **Builder**
or reloading saved settings regenerates the YAML and drops comments.
Double-quoted strings, inline comments, tags, aliases and multiline
scalars are unsupported.

- Use 2–12 stages and up to 48 rules. Use `rules: []` for manual moves only.
- Each ID must match `[a-z][a-z0-9_-]{0,31}`. The keyword `any` is reserved.
  IDs must be unique. Names allow up to 128 UTF-8 bytes with no leading or
  trailing whitespace. Only `todo`, `doing` and `done` can use an empty
  name to show a label in the viewer's language.
- Rename the display name to preserve existing associations. To remove an
  ID, first move every issue out and update its rules and initial stage.
  The server rejects a save that would orphan cards on any page. If the
  board changed while you were editing, copy your draft from the conflict
  page and review the current settings before resubmitting.
- Pick an open initial stage and at least one closing stage. For each
  rule, `to` must be a real stage and must differ from `from`. Each
  event/source pair can appear once. An exact source wins over `any`.
  The wildcard applies only to open stages. Reopening requires an explicit
  transition from the closed stage or a manual move.

## Automation

Keep one scheduler process running per data volume. Boards start with no
rules. Push and PR rules work without runners or a CI definition.
Automations move issues only. They never merge code, approve a review,
run a script or waive branch protection.

| Event | When it is observed |
| --- | --- |
| `push` | The linked branch tip changes, including a web commit |
| `pr_opened` | An open PR is newly linked |
| `pr_merged` | The linked PR merges |
| `pr_closed` | The linked PR closes without a merge |
| `ci_started` | The pipeline becomes active or a direct run starts |
| `ci_success` | The whole pipeline or direct run succeeds |
| `ci_failed` | The whole pipeline or direct run fails |

### Timing and skipped events

The scheduler checks boards after processing Actions, then waits five
seconds before its next pass. Refresh the board to see changes. A busy
scheduler can take longer. If a card did not move, check the following.

- **Existing links.** When you enable the first rule, including after
  removing all rules, the first poll records a baseline for existing
  links. It moves no cards for those links. Adding an open PR link while
  rules are active can trigger `pr_opened`. Creating a PR on a linked
  branch alone does not establish a PR link.
- **Branch changes.** Only the observed tip matters. Multiple pushes
  between polls can produce one move, or none if the tip returns to the
  previous commit. An observed deletion ends a branch-only link. If you
  recreate that branch, clear the link, save and link it again.
- **CI results.** Checks must match the repository, branch and exact current
  tip. A job within a pipeline cannot move the card independently. The
  scheduler evaluates the whole pipeline or a newer direct run. It ignores
  runs and pipelines created before the link, tag builds, historical
  pipelines and obsolete CI configurations. A short job can trigger
  `ci_started` and its result in the same poll.
- **PR completion.** A merge or closure takes precedence over branch and CI
  events observed in the same poll. It ends tracking for that PR, even if
  no rule matched. Reopening the issue manually does not restart tracking.

## Upgrade from the three-column board

Back up the data volume before upgrading. At startup, the server migrates
the old board in one transaction. It keeps issue numbers, stages, versions
and comments, plus the saved column names, order and settings revision.
The initial stage is `todo`. Only `done` closes issues, regardless of its
position. No automation rules are added.

Open **Settings → Issues and board** at `/<owner>/<repo>/settings/board`
to edit or export the migrated board. The former inline form and its
`ordering` field are gone. The order of the `stages` list now sets the
column order. The file format remains `version: 1` regardless of the database
schema or settings revision. To roll back, restore the pre-upgrade backup
with the matching server and scheduler.
