# RattleForge Actions

The scheduler is an optional companion process. Keep the existing server and
runner for manual workflow.sh jobs. Upgrade both before enabling pipelines.
Install python3, python3-yaml, tzdata and git. Copy planner.py, board.py and scheduler.py
to /opt/rattleforge-ci (root-owned). Install deploy/server/rattleforge-actions.service
alongside rattleforge.service. Set RF_DATA to the same directory for both services
and enable the scheduler after starting the new server. Run one coordinator per
data volume. In Docker start a second copy of the server image with the same
data mount, no network and entrypoint /usr/bin/python3 with arguments
-EsB /opt/rattleforge-ci/scheduler.py. Add --pipelines to the runner run command
only with a compatible executor. Run several worker processes for parallel work.
The scheduler uses a five-second polling interval. Multiple updates between polls
can collapse into one event. Deleted transient refs and missed schedule minutes
are not replayed. First activation snapshots existing refs without deploying them.

## Configure

See [Actions and benchmarks](../docs/actions.md) for rule templates, skipped
events, runner enrollment and automated performance comparisons.

The owner can edit the form under Actions or import .rattleforge/ci.yml from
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

Rules accept enabled and approval booleans. Paths and branches use * for one
component and ** across directories. A new ref initially matches paths in its
tree. PR comparison uses the base tree. Jobs can filter on events and paths.
Skipped dependencies skip their dependants. The pipeline event chains once
within a repository after success or failure of a selected trigger. Cron accepts
five numeric fields with ranges, steps and lists, Sunday 0. Use a valid IANA zone.
Manual SHA must be reachable from the chosen branch. Historical fetches can be
larger than the default shallow checkout. Parameters appear as RF_PARAM_NAME.
Never put credentials in the config, command string or parameters.

POST /_actions/api or /_actions/webhook with the respective Actions bearer token
and URL-encoded ref, optional sha and inputs (a JSON string). A 204 acknowledges
the request, rule evaluation is asynchronous. Rotate or revoke the token in
Actions. Only connect trusted sources over HTTPS. Both endpoints accept the
RattleForge form format. Filter sources at the reverse proxy if necessary.

Install validated shared YAML templates in RF_DATA/ci-templates/server/ or
RF_DATA/ci-templates/USER_ID/. Use extends: server/basic or extends: 42/basic.
Local keys replace top-level template keys. Imported templates are snapshots.

## Execution

Required job names apply to protected merge targets and must pass on the current
PR, exact SHA and current policy revision. A protected tag pattern gates Actions
execution by owner approval. It does not prevent Git clients from writing tags.
Review the exact commit before approval. An environment requires approval too.
For a secret add secret (repository secret ID) and target (confirmed runner ID)
to an environment job restricted to on: [tag]. The worker must opt in with
--allow-secrets and explicitly allow the input and refs/tags/TAG in input_branches.
Secret jobs suppress output. The stock sandbox has no network and a minimal
BusyBox tree. Jobs use independent snapshots with no shared workspace.
Publishing externally requires a separately provisioned compatible executor.

CPU is seconds per process, memory is address space in MiB per process, timeout
is wall seconds. Maxima are 180, 512 and 300 respectively. Retain cgroup limits
for the whole worker. Parallelism is per pipeline, subject to runner slots.
Cancellation invalidates leases. Running commands stop on lease loss.
