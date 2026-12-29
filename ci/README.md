# RattleForge Actions

## Runtime

The scheduler is required for named pipelines, rule imports, simulation,
benchmark evaluation and [board automation](../docs/boards.md#automation).
Direct `.rattleforge/workflow.sh` jobs use the server and worker alone.
Run one coordinator per data volume. Give it the same `RF_DATA` as the server,
including `forge.db` and `repos/`. It takes an exclusive `actions.lock` and
reads Git refs locally. Only the worker executes project commands.

- **Linux** requires Git, Python 3, PyYAML and time zone data. On Debian
  install `git python3 python3-yaml tzdata`. The systemd unit invokes
  `/usr/bin/python3 -EsB /opt/rattleforge-ci/scheduler.py` as `rattleforge`.
- **Docker** uses a second container from the same server image, with the
  data volume mounted read-write, no network, entrypoint `/usr/bin/python3`
  and arguments `-EsB /opt/rattleforge-ci/scheduler.py`.
- **Workers** need a matching label, an available slot and a compatible
  executor. Use `run --pipelines` for named jobs. The bundled Linux executor
  needs Git over HTTPS, a read-only Git credential, an explicit project
  allowlist, Bubblewrap, a BusyBox tool tree and unprivileged user namespaces.
  Run one worker process per active slot. Extra slots alone do not start
  more processes.

See [installation commands](../deploy/server/README.md#actions-and-board-automation)
for both deployments and [Actions and benchmarks](../docs/actions.md)
for enrollment, explanations, templates and report examples.

## Upgrade from alpha.11

1. Drain running jobs. Stop the scheduler, workers, server and Git writers.
   Back up the entire data directory, matching server keys and worker configuration.
2. Replace the server and SSH helper. Install all three scheduler modules
   together, including the new `board.py` alongside `planner.py` and
   `scheduler.py`. Use a root-owned 0755 directory and 0644 files. Even
   installations without board rules import this module. With Docker, replace
   both server and scheduler containers using the same new image.
3. Update both `rattleforge_runner.py` and `linux_executor.py` on workers
   that accept benchmarks. Preserve the runner token, tool tree and allowlist.
   The executor must be executable. An alpha.11 executor rejects the new
   benchmark job description.
4. Start the server first so it can migrate the existing database. Existing
   Actions policies stay in place. Start the scheduler and workers, verify
   the simulator and queue a test job. Existing runs have no benchmark data.
   After enabling benchmarks, run the baseline branch once.

For rollback, restore the matching pre-upgrade backup and binaries together.

## Configure

The owner can edit **Actions → Rules** or import `.rattleforge/ci.yml` from
a chosen branch. Stored settings are a reviewed snapshot, shown as JSON (valid
YAML). Editing a branch does not change policy until it is imported again.
The rules editor accepts multiline UTF-8 input up to 16 KiB after browser
line endings are normalized. Use the explicit disable action to turn off
pipelines. Submitting a blank configuration leaves the saved rules intact.
A successful replacement cancels unfinished pipelines. Refresh after a scheduler
tick for results. Use the simulator with the saved rules. It does not enqueue jobs.

```yaml
parallel: 3
cancel_stale: true
prefer_pr: true
required: [test]
protected_tags: ["v*"]
environments: [production]
triggers:
  push: {branches: [main, "check/**"], paths: ["src/**"]}
  pull_request: {target: main, actions: [opened, updated, merged]}
  tag: {pattern: "v*"}
  schedule: {branch: main, cron: "0 3 * * *", timezone: Europe/Moscow}
  manual: {inputs: [REGION]}
  api: {branches: [main], inputs: [REGION]}
  webhook: {branches: [main], approval: true}
  pipeline: {after: push, status: success}
jobs:
  test: {runner: linux, run: "sh ci/test.sh", timeout: 120, cpu: 60, memory: 256}
  lint: {runner: linux, run: "sh ci/lint.sh"}
  build: {runner: linux, needs: [test, lint], run: "sh ci/build.sh"}
  publish:
    runner: linux
    needs: [build]
    on: [tag]
    environment: production
    approval: required
    run: "sh ci/publish.sh"
```

## Trigger matching

The scheduler sleeps five seconds between passes. Multiple ref updates can
collapse into one event. Deleted transient refs and missed schedule minutes
are not replayed. Each policy application takes a fresh snapshot. Existing
refs and open PRs need a subsequent change to fire an automatic pipeline.

| Trigger | Selection |
| --- | --- |
| `push` | New or changed branch. A new branch compares against an empty tree. Later changes compare the previous and current tips. |
| `pull_request` | `opened` and `updated` evaluate the head against the base tree. `target` matches the base branch. A head change triggers an update. A base-only push does not. `merged` runs on the resulting base tip. Closing without merging has no pipeline trigger. |
| `tag` | New or changed tag, filtered by `pattern`. A version tag can run jobs without a release. |
| `schedule` | Five numeric cron fields, ranges, lists and steps. Sunday is 0. Defaults are UTC and branch `main`. Specify the actual branch and an IANA zone explicitly. |
| `manual` | Owner chooses a branch and optionally the full SHA of an ancestor. Historical fetches can be larger than shallow checkouts. |
| `api`, `webhook` | Token-authenticated request for the current branch tip. An optional SHA must match that tip. |
| `pipeline` | One follow-up after the selected event reaches `success` or `failed`. It reuses the project, ref and SHA. A pipeline cannot trigger another follow-up recursively. |

Rules accept `enabled` and `approval` booleans. An absent or disabled trigger
selects no jobs. Patterns are case sensitive. `*` stays within one path
component and `**` spans zero or more components. Reserve `paths` filters
for events with changed files. Merged PRs, scheduled, manual, external and
follow-up events have no changed-file list.

`prefer_pr` defaults to true. A selected PR pipeline suppresses the matching
push in that pass. `cancel_stale` defaults to true and cancels superseded push
and PR pipelines even if new filters skip the replacement. Manual and scheduled
jobs keep their own lifetimes.

Use job-level `on` and `paths` to narrow execution. Omitting `on` includes the
job on every matching event, including follow-ups. For example, the policy
above repeats test, lint and build after a successful push. `needs` lists
prerequisites. All must succeed before the dependent job runs. A filtered
prerequisite also filters its dependants. Unknown names and cycles are rejected.

## External requests and templates

POST to `/_actions/api` or `/_actions/webhook` with the respective bearer token
and URL-encoded `ref`, optional `sha` and `inputs` (a JSON object encoded as
a string). HTTP 204 acknowledges the request. Evaluation is asynchronous.
Rotate or revoke the token under **Repository settings → Actions**. Both
endpoints expect the RattleForge form format over HTTPS.

Declare parameters on the trigger. Supply at most eight strings of up to
128 UTF-8 bytes each. A name matches `[A-Z][A-Z0-9_]{0,47}`. Jobs receive
`RF_PARAM_NAME` for parameters and `RF_INPUT_NAME` for repository inputs.
Never put credentials in rules, command strings or parameters.

Install validated shared YAML templates in `RF_DATA/ci-templates/server/` or
`RF_DATA/ci-templates/USER_ID/`. Use `extends: server/basic` or `extends: 42/basic`.
Local keys replace top-level template keys. Imported templates are snapshots.

## Execution

Required job names apply to protected merge targets and must pass on the current
PR, exact SHA and current policy revision. Ensure all `required` jobs can
run on PRs. A missing or skipped required job blocks merging. A pending
benchmark must finish evaluation too. A protected tag pattern gates Actions
execution by owner approval. It does not prevent Git clients from writing tags.
Review the exact commit before approval. An environment requires approval too.
For a secret add `secret` (repository secret ID) and `target` (confirmed runner ID)
to an environment job restricted to `on: [tag]`. The worker must opt in with
`--allow-secrets` and explicitly allow the input and `refs/tags/TAG` in `input_branches`.
Secret jobs suppress output. The stock sandbox has no network and a minimal
BusyBox tree. Jobs use independent snapshots with no shared workspace.
Publishing externally requires a separately provisioned compatible executor.

Each policy supports 1–32 jobs. Job names and runner labels match
`[A-Za-z0-9._-]{1,64}`. Commands are limited to 512 UTF-8 bytes. The
per-pipeline `parallel` limit is 1–16, default 4, subject to runner slots.
Maxima and defaults are 180 CPU seconds per process, 512 MiB of address space
per process and 300 wall seconds. Retain cgroup limits for the whole worker.
Each attempt has a 64 KiB log budget. Cancellation invalidates leases.
Running commands stop on lease loss.
