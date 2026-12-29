# Issues and boards

Open **Issues** and use the list and board icons at the upper right. Both
views show the same page of up to 50 issues. The count on a column applies
to that page. Writers can drag cards between columns or use the controls on
a card or an issue. The three standard stages have icon buttons. A custom
stage adds a selector with all the available stages.

## Set up a workflow

1. As the repository owner, open **Settings → Issues and board**.
2. In **Builder**, add a stage with ID `review` and name `Review`. Move it
   before `done`. Choose where new issues start and which stages close them.
3. Add a rule from **Any open stage** to **Review** when the branch changes.
   Add a second rule to move open issues to **Done** when their PR merges.
4. Save. On an issue, open **Links & labels**, enter `#42` for an open pull
   request in this repository, and save. Its source branch is included
   automatically. A push to that branch now moves the card to **Review**.
   Merging PR #42 moves it to **Done**.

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
The file contains no issue data, memberships, credentials or job logs.

The following example adds two stages. A push moves the card to CI, a
passing check moves it to Review, a failing check sends it back to
In progress, and a merge closes it.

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

The editor accepts the block YAML subset above, up to 16 KiB. Keep the
field order and indentation shown. Use single quotes for punctuation and
double an apostrophe inside a quoted string. Blank lines and whole-line
comments are allowed. The builder regenerates canonical YAML after edits.
Scripts, custom tags, aliases and multiline scalars are unsupported.

- Use 2–12 stages and up to 48 rules. Use `rules: []` for manual moves only.
- Each ID must match `[a-z][a-z0-9_-]{0,31}`. The keyword `any` is reserved.
  Names allow up to 128 UTF-8 bytes. Empty names on `todo`, `doing` and
  `done` use the viewer's language.
- Rename the display name to preserve existing associations. To remove an
  ID, first move every issue out and update its rules and initial stage.
  A conflicting save leaves all previous settings and cards intact.
- Pick an open initial stage and at least one closing stage. Each
  event/source pair can appear once. An exact source wins over `any`.
  The wildcard applies only to open stages. Reopening requires an explicit
  transition from the closed stage or a manual move.

## Automation

Run the [Actions scheduler](../ci/README.md) once per data volume. Rules
start disabled. Neither a runner nor a CI definition is needed for push
and PR transitions. Automations move issues only. They never merge code,
approve a review, run a script or waive branch protection.

| Event | When it is observed |
| --- | --- |
| `push` | The linked branch tip changes, including a web commit |
| `pr_opened` | An open PR is newly linked |
| `pr_merged` | The linked PR merges |
| `pr_closed` | The linked PR closes without a merge |
| `ci_started` | The pipeline becomes active or a direct run starts |
| `ci_success` | The whole pipeline or direct run succeeds |
| `ci_failed` | The whole pipeline or direct run fails |

The scheduler compares snapshots. Several pushes between polls count as
one observed tip change. Checks must match the repository, branch and exact
current tip. The scheduler ignores jobs that predate a link, tag builds,
historical runs and pipelines from an obsolete CI configuration. A quick
job may start and finish in the same poll. PR merge or closure takes
precedence over branch and CI changes and ends tracking. Deleting a
branch ends a branch-only link after the scheduler observes the deletion.
When rules are first enabled on existing links, the first poll establishes
a baseline without moving cards. Refresh the page after the scheduler tick.

The first startup migrates existing column labels, order, issue versions
and discussions in one transaction. Back up the database before upgrading.
Restore that backup to roll back to an older server.
