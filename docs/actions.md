# Actions and benchmarks

## Choose what to run

Open **Actions** to see the last 100 jobs. Each run shows its branch,
commit ID, runner, attempt and log. The owner can expand **Pipelines** to
approve a stage, cancel a pipeline or retry failed jobs.

| What you want to run | Where to start | Requirements |
| --- | --- | --- |
| A single `.rattleforge/workflow.sh` | **Run → workflow.sh** | Write access, branch and runner label |
| A reviewed job with a secret | **Run → Run with a secret** | Owner, pinned branch tip, one to eight secrets and a confirmed runner with protected inputs enabled |
| A pipeline on demand | **Run → Pipeline** | Owner, saved `manual` trigger, scheduler and pipeline worker |
| A pipeline on push, PR, tag, schedule, API, webhook or previous result | **Rules** | Owner configures matching triggers and jobs, scheduler evaluates them |

The first two paths enqueue directly. Neither requires a saved policy or
scheduler. A manual pipeline uses the selected branch tip unless you supply
the full SHA of a reachable commit. The single-script form cannot select
an older commit. Check the source and worker before granting a secret.
Protected runs suppress output by default. A trusted Shell executor can opt
into [literal masking](../runner/NATIVE.md) with server permission. A script
that transforms or deliberately prints sensitive data can still disclose it.

See the [scheduler](../ci/README.md) for conditions, matrices, templates,
outputs, concurrency, owner inputs, trusted deployment grants and the optional
[Proxmox controller and runner UI](runner-power.md). Use [CI files](ci-files.md) to transfer bundles across
workers, keep build caches and publish a release. The [automation API](automation.md)
supports job control, log paging and project variables.

## Set up the repository

The repository owner can open **Rules** to edit the reviewed configuration,
import `.rattleforge/ci.yml` from a branch or start with a template. When there
is no saved policy, the templates cover the default branch and PRs, version
tags, scheduled jobs and benchmarks. The builder edits configuration stored
as JSON, which is also valid YAML. For handwritten YAML, apply the rules and
reopen the editor to use the builder. Applying a change cancels unfinished
pipelines and establishes a new snapshot of existing refs. Subsequent
changes to the file need another import. **Simulator** evaluates the saved
rules without starting a job. Choose the event, branch or tag, target and
PR action when relevant, comma-separated changed paths and JSON inputs.
Refresh after the next scheduler tick. Simulation checks selection and
dependencies only. It cannot confirm runner availability or job success.

Three sections of **Repository settings** control Actions.

- **Runners** pairs a machine with the selected scope. Choose the queue label
  and slot count, press **+**, register on the worker, then enter its
  confirmation code from the worker terminal. Each code lasts ten minutes.
  The trash icon revokes unused codes after confirmation. Personal and server
  runners have the same controls on their own pages. Private repositories
  must opt into the shared server pool.
- **Variables and secrets** stores ordinary job inputs and protected values.
- **Actions** rotates API and webhook tokens and controls explanations.
  Hover over **?** on a commit, or activate it with a click or keyboard, to
  see the latest skipped event for its SHA. The scheduler records the last
  100 skipped push, PR, tag and schedule events per repository. The owner
  sees up to ten in **Skipped events**. Only the current policy is shown.
  Disabling explanations removes stored decisions. Events before the first
  policy snapshot and updates missed between polls have no explanation.

For installation, [upgrading from earlier alphas](../ci/README.md#upgrade-from-earlier-alphas),
trigger matching and runner limits, see the [scheduler reference](../ci/README.md).
The same scheduler drives [issue transitions](boards.md) for linked branches
and PRs. Board configuration stays separate from `.rattleforge/ci.yml`.

## Runner leases and logs

Each claim reserves one runner slot for a **90-second lease**. Matching
still checks the label, repository access, runner scope, capacity and job
requirements. A worker must renew the lease during a long build. The
runner ID and attempt number bind heartbeats, log writes and completion
to that attempt. A cancelled or expired grant cannot finish a run.

The server uses Fang Jobs with SQLite for up to 1,024 leased jobs. One Fang
job represents one eligible attempt. Claims and renewals store the same
deadline in `rf_runs` within the transaction. RattleForge controls retries
(up to three attempts per run) and checks grants again before assignment.
Fang never retries an attempt independently. See the [upgrade and rollback
notes](../deploy/server/README.md#secrets-job-leases-and-rollback) before
switching executables on a populated database.

The server keeps each selected secret in Fang's AES-GCM `Plaintext` buffer
until it encodes the claim response. Fang clears these buffers on drop,
including on errors. The response and the selected worker still receive the
values. This change preserves the stored ciphertext format and requires no
key rotation.

Workers append up to 8 KiB per chunk and 64 MiB per attempt. A short
preview can omit earlier output. Open the run for [live logs](web-interface.md#live-updates)
or read [log pages](automation.md#calling-the-api) by byte offset.

Protected jobs normally send no output. Enabling masked output requires
`RF_ALLOW_MASKED_LOGS=1` on the server and an approved Shell profile with
`masked_logs` enabled on a trusted runner started with `--allow-secrets`.
[Masking limits](../runner/NATIVE.md) still apply. Jobs with a release
credential suppress output.

## Compare performance

Add one optional `benchmarks` section. This example uses `main` as the
baseline branch. Replace both instances of `main` if yours differs. Commit
the measurement script first, then apply or import the policy. Under
**Run → Pipeline**, run the baseline branch once after every policy change.
Use a dedicated runner label so later jobs run on the same machine.

```yaml
triggers:
  push: {branches: [main]}
  pull_request: {target: main}
  manual: {}
jobs:
  speed:
    runner: linux
    run: sh .rattleforge/bench.sh
    timeout: 180
benchmarks:
  job: speed
  baseline: main
  results: benchmark.json
  repeats: 3
  on_regression: warn
  metrics:
    rps: {better: higher, tolerance: 2%, unit: req/s}
    p99: {better: lower, tolerance: 2%, unit: ms}
    rss: {better: lower, tolerance: 5%, unit: MiB}
```

Your script runs the workload and writes a JSON object in the working
directory. For example, a single measurement might yield the following file.

```json
{"rps":99110,"p99":0.582,"rss":1.016}
```

The standard executor offers an isolated BusyBox environment without network
access. Supply a compatible tool tree for benchmarks that need a compiler,
load generator or runtime. The runner records the script's metrics. It does
not infer latency percentiles from shell output.

- Choose one job without a secret. Omit `job` only for a single-job policy.
  The filename must match `[A-Za-z0-9][A-Za-z0-9._-]{0,95}\.json`. Write a
  new regular file in the working directory on every repetition. The executor
  removes a pre-existing result before each run. Each report must fit in
  4096 bytes and contain exactly the configured 1–16 metric names.
  Values must be zero or finite positive numbers
  in the range 1e-30 to 1e30. Do not put credentials in the report.
- Each of 1–15 repetitions (default one) starts in a fresh sandbox. All
  share the job timeout and log budget. Reserve the log prefixes `RF_SAMPLE ` and
  `RF_CONTEXT ` for runner metadata. A missing or malformed report fails
  the job even in warning mode.
- The scheduler takes the median for each metric and looks up the most recent
  earlier successful baseline job for that repository and policy revision.
  The baseline uses the same job name and configured branch. Tag, PR and
  historical runs cannot establish it. Matching requires
  the same runner ID, CPU model, architecture, kernel, CPU affinity, detected
  cgroup limits, job limits, label and input fingerprint. The comparison does
  not detect unrelated host load or changes to the benchmark code. If the
  latest baseline is missing, differs in context or the CPU model is unknown,
  the job reports measurements without scoring a regression. This also applies
  in `fail` mode. It never silently substitutes an older matching machine.
- The run shows the median, baseline link, percentage change, allowed loss
  and a trend using matching medians among the last ten baseline jobs plus
  the current run. The signed change is `(current − baseline) / baseline × 100`.
  A nonzero value against a zero baseline has no defined percentage. The
  direction still determines regression. Commit and PR pages collapse the
  latest report for their SHA and current policy.
- `better: higher` treats decreases as losses. `better: lower` treats
  increases as losses. Tolerance ranges from 0 to 100 percent, defaults to
  zero and accepts either `2` or `2%`. A loss strictly above it yields a warning
  by default. Use `on_regression: fail` to fail a comparable regression and
  block dependent jobs. Add `required: [speed]` at the top level and protect
  the target branch to require that job for merging. Wait for the scheduler
  to finalize the report before merging.
