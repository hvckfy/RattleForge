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

## Upgrade from earlier alphas

1. Drain running jobs. Stop the scheduler, workers, server and Git writers.
   Back up the entire data directory, matching server keys and worker configuration.
2. Replace the server and SSH helper. Install `board.py`,
   `planner.py`, `housekeeping.py` and `scheduler.py` together in a root-owned
   0755 directory with 0644 files. The scheduler imports all four modules.
   The optional `vm_controller.py` runs separately. With Docker, replace
   both server and scheduler containers using the same new image.
3. Upgrade workers before enabling new job settings. Preserve the runner token,
   tool tree and allowlist. Keep the isolated executor executable. For native
   workers follow the [operator profile guide](../runner/NATIVE.md).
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
prerequisites. Their default condition is success. A prerequisite excluded
during planning also filters its dependants, with one exception for
explicit cleanup jobs described below. Unknown names and cycles are rejected.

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
Use either `secret: 4` or `secrets: [4, 8]` for up to eight distinct repository
secret IDs. Supply `target` (confirmed runner ID) on an environment job restricted
to `on: [tag]` or an exact protected branch as described below. Owner approval
is the default. The worker must opt in with `--allow-secrets` and explicitly
allow the input and the full ref in its operator profile.
Secret jobs suppress output by default and cannot declare a matrix, outputs,
artifact exports or cache transfers. Only a trusted Shell worker can opt in
to literal log masking. The stock sandbox has no network and a minimal
BusyBox tree. Jobs use independent snapshots with no shared workspace.
Publishing externally requires a separately provisioned compatible executor.

Policies support 1–32 jobs **after** matrix expansion. Job names and runner
labels match `[A-Za-z0-9._-]{1,64}`. Commands are limited to 512 UTF-8 bytes.
The per-pipeline `parallel` limit is 1–16, default 4, subject to runner slots.
The isolated adapter keeps its previous ceilings of 180 CPU seconds per process,
512 MiB of address space per process and 300 seconds wall time. These remain
the defaults for named jobs. The native worker allows larger values within
its operator profile. A job may request up to 604800 CPU seconds per process
(`cpu`), 1024 cores (`cpus`), 1048576 MiB (`memory`), 16777216 MiB (`disk`) and
86400 seconds wall time (`timeout`). `network` and an exact Docker `image`
are optional. The worker controls permission, quotas and available tools.
Keep benchmark jobs on the isolated Linux adapter.

## Owner and environment inputs

The owner can share an input with up to 32 explicitly selected owned repositories
at a time. Each destination receives an independent copy with its own generation
ID. To update every copy, select all destinations again. Adding another repository
to the account does not grant it access. Optionally limit the input to one
environment named with 1–48 ASCII letters, digits, dots, underscores or hyphens.
For example, an input scoped to `production` is available only
to a job declaring `environment: production` with that name listed under
`environments`. Matching is exact and case sensitive.

| Input | Named pipeline | Direct workflow |
| --- | --- | --- |
| Ordinary repository variable | Included | Included |
| Owner variable without environment | Included in all jobs of selected repositories | Excluded |
| Owner variable with environment | Included only in the matching environment | Excluded |
| Scoped secret | Explicit local generation ID and a dedicated project runner required | Excluded |

Even when the environment restriction is empty, a shared secret requires
the normal protected ref, environment and approval checks. Specify the exact
project registration as `target`. User and server pools cannot claim it.
Choose secret IDs for this repository, including any secondary entries in
`secrets`. Granting access to a secret does not inject it automatically.
Keep each worker's input allowlist up to date. A run can receive up to
16 plain variables and 8 secrets, all under distinct `RF_INPUT_` names.
Conflicting names fail dispatch. Rotating a bound secret invalidates queued
and running jobs. Update the policy and any operator grants to the new IDs.

## Release jobs

Use an explicitly approved job to publish files with a short-lived release
credential. Specify the exact dedicated project runner, a matching protected
tag, environment and `approval: required`. The protected Docker profile must
allow publishing. Jobs using `api_scope: release` cannot request secrets,
export artifacts, use caches, declare outputs or opt in to automatic approval.

```yaml
triggers: {tag: {pattern: "v*"}}
protected_tags: ["v*"]
environments: [production]
jobs:
  package: {runner: builder, run: "sh ci/package.sh", artifacts: [dist]}
  publish:
    on: [tag]
    needs: [package]
    approval: required
    environment: production
    runner: publisher
    target: 3
    api_scope: release
    import_artifacts: true
    run: "sh ci/publish.sh"
```

By default, neither secret jobs nor release jobs receive upstream artifacts.
To import them, both the job (`import_artifacts: true`) and the worker
profile (`allow_protected_downloads: true`) must opt in. This requires a
dedicated project runner and manual approval. Review the producing jobs and
files before approving. Only successful direct dependencies can provide a
bundle. Treat downloaded files as data and do not execute them.

## Optional preapproved deployments

The operator can preapprove a specific tagged commit or delegate deployment
to trusted SSH signers. This requires **both** a job marked `approval: trusted`
and an independent operator grant. A tag name, merged PR or repository
file cannot issue a grant. Only jobs with a secret, a dedicated project
runner, an environment and `when: success` (the default) are eligible.
An explicit `approval: true` on the trigger still requires owner review.
Other jobs keep their own gates, including dependencies on a protected tag.

```yaml
triggers: {tag: {pattern: "v*"}}
protected_tags: ["v*"]
environments: [production]
jobs:
  deploy:
    on: [tag]
    approval: trusted
    environment: production
    runner: dedicated
    target: 3
    secrets: [4, 8]
    run: "sh ci/deploy.sh"
```

Set `RF_CI_DEPLOY_GRANTS=/etc/rattleforge/deploy.json` in the **scheduler
service** only. The optional JSON array has at most 128 entries and 64 KiB.
Use an absolute, root-owned, read-only regular file (e.g. 0440 with a group
readable by the scheduler), outside `RF_DATA`, with no links. Every parent
directory must be root-owned and unwritable by group and others. Replace
the file atomically. Missing or invalid files leave manual review in place.

```json
[{
  "repo": 14, "owner": 2, "revision": 7,
  "policy_sha256": "a39325b3d47ab684cf38b29bbb8beae85465b01016c51a326df97c47895b3893",
  "ref": "refs/tags/v1.2.0", "oid": "70797e1d5b88398c2f41e5fa08ad7ef2311f56b6",
  "job": "deploy", "environment": "production",
  "runner": "dedicated", "target": 3,
  "secrets": [4, 8], "variables": [9], "expires": 1800000000
}]
```

Replace the example values. Check the **full commit ID** independently,
including the deployment script. For an annotated tag use the peeled commit
ID. Review `rf_ci.config` for the specified repository, owner and revision.
`policy_sha256` hashes its exact stored UTF-8 bytes, without adding a trailing
newline. Use the job's secret IDs in order. Supply all effective plain variable
IDs in ascending order (or `[]`), including repository variables, owner
variables shared with the repository and variables for this environment.
Exclude other environments. Review their values and the worker profile.
Use an exact ref and an isolated deployment runner with `--allow-secrets`.

The scheduler rechecks the tag at dispatch. `expires` is a Unix timestamp
in seconds applying to dispatch. Removing a single-use grant prevents future
approvals. Cancel an already queued or running job explicitly. Rotating a bound secret
or changing any plain variable in the repository invalidates the run,
even if the changed variable targets another environment. The database ledger
`rf_ci_auto_deploy` records the run ID, repository, grant digest and time.
The same grant cannot authorize a second run, even with a later expiration.
A failed job retry requires manual review. A lost worker lease can still be
retried within the original run. Make deployment commands idempotent.

### Delegate future deployments to trusted SSH signers

For a branch job, use `on: [push]`, one literal `if.ref` (no globs),
an environment, a dedicated project runner and `approval: required` or
`approval: trusted`. Enable branch protection in repository settings.
The scheduler requires an exact local `receive.hideRefs` rule and a matching
branch tip even for manual approval. Do not mix this with custom hide-ref
exceptions. A moved or unprotected branch cannot dispatch the job.

```yaml
triggers: {push: {branches: [main]}}
environments: [production]
jobs:
  deploy:
    on: [push]
    if: {ref: main}
    environment: production
    approval: trusted
    runner: dedicated
    target: 3
    secrets: [4, 8]
    run: "sh ci/deploy.sh"
```

In the operator JSON file replace the single-use grant's `oid` with
`mode`, `protected_branch` and `signers`. Keep the exact project, account,
configuration, input generations, job, runner, environment and expiry.
Set `ref` to the exact fully qualified deployment ref. No wildcards are allowed.

```json
[{
  "repo": 14, "owner": 2, "revision": 8,
  "policy_sha256": "e94b4cde43a205c6850a6f3a90ca620afeb71d48186a7a4b3b5547a813bf7bb3",
  "ref": "refs/heads/main", "protected_branch": "refs/heads/main",
  "mode": "signed", "signers": "/etc/rattleforge/project-14-production.signers",
  "job": "deploy", "environment": "production",
  "runner": "dedicated", "target": 3,
  "secrets": [4, 8], "variables": [9], "expires": 1800000000
}]
```

Install SSH-signature-capable Git and OpenSSH (`/usr/bin/ssh-keygen`) on
the scheduler host. The signers file uses the SSH allowed-signers format
with a principal and public key on each line. It needs the same ownership
and permissions as the grants file. Use dedicated signing keys per project
and environment. Authorizing a signer lets that signer approve deployment
of code with access to the selected secrets. Never use general account
login keys as the deployment allowlist.

- A branch grant requires Git to verify the tip commit's SSH signature.
  The deployment branch and `protected_branch` must be identical.
- A tag grant uses the tag workflow above. Set `ref` to the exact
  `refs/tags/TAG` and `protected_branch` to the release branch. Git must
  verify the annotated tag's SSH signature, its signed name and its direct
  target commit at the protected branch tip. A lightweight tag is ineligible.
- The scheduler rechecks signed grants while work waits in the queue.
  Lost trust cancels queued work. Each claim needs a check within the last
  20 seconds and before the grant expires. Stopping the scheduler therefore
  stops new claims after this interval. Cancel live jobs explicitly.
  Each commit can be dispatched once per authorization context. Removing
  or changing a signing key does not reset this ledger. If verification
  fails before dispatch, normal owner approval is still available.

## Reusable workflows

Declare reviewed workflows alongside the jobs or inherit them from a shared
policy template. A call expands into namespaced jobs before matrix expansion.
The following pipeline calls the same workflow twice and imports two outputs.

```yaml
triggers: {manual: {}}
workflows:
  package:
    inputs: [MODE]
    jobs:
      compile: {runner: linux, run: 'sh build.sh "$RF_PARAM_MODE"'}
      bundle: {runner: linux, needs: [compile], run: 'sh bundle.sh "$RF_PARAM_MODE"', outputs: [FILE]}
    outputs: {NAME: bundle.FILE}
jobs:
  debug: {uses: package, with: {MODE: debug}}
  stable: {uses: package, with: {MODE: release}}
  report:
    runner: linux
    needs: [debug, stable]
    from: {DEBUG: debug.NAME, RELEASE: stable.NAME}
    run: 'printf "%s\\n" "$RF_PARAM_DEBUG" "$RF_PARAM_RELEASE"'
```

Each child gets a fresh workspace. Have `compile` declare `artifacts` and
`bundle` read them from `.rf-artifacts` if it needs the compiled files.
The example's bundle script must print `RF_OUTPUT FILE=...`. Calls accept
`uses`, `with`, `on` and `needs`. Pass all declared inputs as literal strings,
up to eight per invocation. Names are subject to the common parameter limit.
Caller dependencies constrain the workflow roots. A dependency on the call
waits for every expanded step. Only mapped outputs of non-matrix steps are
available outside a call. Nested calls and privileged steps are excluded.
Keep deployments in the outer workflow. The 32-job limit includes all calls.

## Conditions, matrices and finalizers

Keep custom settings in the YAML editor. Templates at the top level can
supply reusable job fields. A job's `extends` selects one entry and its own
fields override the template. The same template map may come from the
shared policy snapshot described above.

```yaml
triggers:
  manual: {inputs: [CHANNEL]}
  push: {branches: [main]}
concurrency: {group: builds, scope: ref, mode: queue}
templates:
  compile:
    runner: "${OS}"
    run: "cargo build --release"
    timeout: 14400
    cpu: 36000
    memory: 8192
    artifacts: [target/release]
jobs:
  build:
    extends: compile
    matrix:
      OS: [linux, windows, macos]
  package:
    runner: linux
    needs: [build]
    run: "sh ci/package.sh"
    artifacts: [dist]
    outputs: [VERSION]
  report:
    runner: linux
    needs: [package]
    if: {ref: main, inputs: {CHANNEL: preview}}
    from: {RELEASE: package.VERSION}
    run: 'printf "%s" "$RF_PARAM_RELEASE"'
  diagnose:
    runner: linux
    needs: [build, package]
    when: failure
    run: "sh ci/diagnose.sh"
  cleanup:
    runner: linux
    needs: [build, package, diagnose]
    when: always
    run: "sh ci/cleanup.sh"
```

- A matrix forms the Cartesian product of up to eight named axes. Values
  are unique strings matching the label syntax. The expanded names here
  are `build.linux`, `build.windows` and `build.macos`. The expanded name
  must be unique and fit 64 characters. `needs: [build]` and `required: [build]`
  select every variant. Only the runner label interprets `${OS}`. Commands
  receive matrix values via `RF_PARAM_OS`.
- `if` matches all specified `ref`, `target`, `action` and `inputs` patterns,
  using the same wildcards as triggers. Input filters see trigger inputs
  and matrix values. Missing input means no match. The simulator evaluates
  these predicates before any command runs.
- `when: success` requires all direct dependencies to succeed. `failure` runs
  after all direct dependencies finish when at least one failed or was
  cancelled. `always` also accepts skipped dependencies. A finalizer cannot
  turn a failed pipeline into a success. Retry re-evaluates downstream
  jobs and requires fresh approvals. Explicit cancellation normally stops
  pending commands too. Use `finalize_on_cancel: true` together with
  `when: always` and `needs` to finish cleanup after a manual cancellation
  or concurrency-group replacement. If some dependencies were filtered out,
  cleanup follows the remaining ones. A cancelled pipeline only starts
  cleanup if an upstream run was already dispatched. Cleanup cannot use
  privileged inputs, job approvals, outputs, caches or artifact transfers.
  Trigger and protected-tag approval gates still take precedence. The group
  waits for cleanup and the cancelled pipeline remains cancelled. A second
  manual cancellation stops cleanup. Policy replacement, branch deletion
  and stale-ref cancellation remain hard stops. Use the independent
  controller for VM power management.
- A concurrency group covers one repository by default. `scope: ref`
  separates branches and tags. `mode: queue` processes matching pipelines
  in order, including approval waits. `mode: cancel` supersedes older runs.
  An explicit group replaces `cancel_stale` for newly selected pipelines.
- The example expects the package script to print `RF_OUTPUT VERSION=1.2.3`
  on a separate line. A consumer maps that value to `RF_PARAM_RELEASE`.
  Only declared outputs from successful direct prerequisites can be read.
  Each must appear once with 1–128 printable UTF-8 bytes. Missing, duplicate
  or invalid outputs fail the consuming job before dispatch. Job inputs
  have a combined budget of eight unique names across parameters, matrix
  axes and imported outputs. Outputs are public log text. Never put secrets
  into them or evaluate them as shell commands.

## File transfers and caching

A native job can publish files and directories via `artifacts` after success.
Each ordinary dependent job receives its successful direct producers' bundles
in `.rf-artifacts/<source-run-id>/`. The scheduler records the permitted run
IDs alongside each consumer. A failed dependency cannot publish an input to a
cleanup job. Keep output paths distinct from the project checkout.

```yaml
triggers: {manual: {}}
jobs:
  build:
    runner: linux-builder
    run: "cargo build --release"
    timeout: 7200
    cpu: 7200
    memory: 4096
    cache:
      key: cargo-release
      files: [Cargo.lock]
      paths: [target]
      restore_keys: [cargo-release-, cargo-]
    artifacts: [target/release/app]
```

The cache key includes the selected lockfile names and contents, computed
before execution. On an exact miss the runner tries the listed prefixes in
order. Use paths relative to the workspace with no wildcards, absolute names
or parent components. Each list has a maximum of 16 paths. Avoid symlinks,
hardlinks and platform-reserved names. Keep the serialized job within 8192
bytes, including inputs and transfer metadata. Pre-existing files are never
overwritten on extraction. The scheduler periodically collects expired files.
Release attachments stay pinned while a release references them.

## Optional Proxmox power controller

For individual runner switches, an operator allowlist, personal and server
runners, and the YAML editor, follow [on-demand power](../docs/runner-power.md).
The following static mode supports dedicated project registrations.

The independent Linux controller watches queued pipeline jobs through a
read-only connection to the forge database. Run **one instance per dedicated
VM**, outside the guest, under a separate service account. Give the guest
runner its own project registration and label. Only a queued job eligible for
that registration can request startup. All live leases for the runner block
shutdown, even for direct runs. No pipeline chooses a VM ID, URL or token.

Use a separate Proxmox API token scoped to the guest with `VM.Audit` and
`VM.PowerMgmt`. Store the token as `USER@REALM!TOKENID=UUID` in a private
file. Both configuration and token files must use absolute paths, be owned
by root or the controller account and have no group or world permissions.
Use a certificate trusted by the host or specify a CA file. See the
[Proxmox status and power API](https://github.com/proxmox/qemu-server/blob/master/src/PVE/API2/Qemu.pm)
and [token documentation](https://pve.proxmox.com/pve-docs/pveum-plain.html).

```json
{
  "host": "pve.example",
  "port": 8006,
  "node": "pve2",
  "vmid": 120,
  "project": 14,
  "runner": 9,
  "label": "windows",
  "token_file": "/etc/rf-vm/windows.token",
  "ca_file": "/etc/rf-vm/cluster-ca.pem",
  "startup_seconds": 600,
  "idle_seconds": 120
}
```

```sh
python3 -EsB /opt/rattleforge-ci/vm_controller.py \
  --config /etc/rf-vm/windows.json --data /var/lib/rattleforge \
  --state /var/lib/rf-vm/windows
```

Keep the state directory private and durable. The controller checks every
ten seconds, records accepted starts and waits for the task to finish.
Once idle after success, failure or cancellation, it requests a graceful
guest shutdown. It retries a pending shutdown after 90 seconds. A VM that
fails to claim its queue is shut down after `startup_seconds`. A new run
ID can wake it again. Existing external sessions are never adopted. A change
of QEMU PID releases ownership. Do not mix manual starts with this automation.
Ensure the guest supports ACPI shutdown. The controller never forces power off.
An unavailable management API, an unresponsive guest or interruption between
a start request and recording its response can require operator intervention.
