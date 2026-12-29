# Actions and benchmarks

Open **Actions** to see recent runs. The **Pipelines** section contains approvals,
cancellation and retry controls. **Run** offers the manual workflow and, for the
owner, a configured pipeline or a reviewed run with a secret.

The repository owner can open **Rules** to edit the reviewed configuration,
import `.rattleforge/ci.yml` from a branch or start with a template. Templates
use the repository’s default branch. The builder edits configuration stored
as JSON, which is also valid YAML. For handwritten YAML, apply the rules and
reopen the editor to use the builder. Applying a change cancels unfinished
pipelines and establishes a new snapshot of existing refs. A subsequent push
does not silently replace the reviewed rules. **Simulator** evaluates the
saved rules without starting a job. Refresh after the next scheduler tick.

**Repository settings** contains three separate sections.

- **Runners** pairs a machine with the selected scope. Choose the queue label
  and slot count, press **+**, register on the worker, then enter its
  confirmation code. The trash icon revokes unused codes after confirmation.
  Personal and server runners have the same controls on their own pages.
- **Variables and secrets** stores ordinary job inputs and protected values.
- **Actions** rotates API and webhook tokens and controls explanations.
  Hover over **?** on a commit, or activate it with a click or keyboard, to
  see which tracked event was skipped. The scheduler records the 100 latest
  skipped automatic events per repository. Only the current policy is shown.
  Disabling explanations removes stored decisions. Events before the first
  policy snapshot and updates missed between polls have no explanation.

Use the [scheduler setup and rules reference](../ci/README.md) and
[Linux runner guide](../runner/LINUX.md). Run one scheduler per data volume.
Upgrade the server, scheduler, runner and executor together. Enable
`--pipelines` on workers that accept named jobs.

## Compare performance

Add one optional `benchmarks` section. This example uses `main` as the
baseline branch. On a new repository run the baseline branch manually once
after applying the policy. Keep a dedicated runner on the specified label.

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

- Pick a job without a secret. The results filename must start with an
  alphanumeric character and have a `.json` suffix, with no directory
  components. Each report must fit in 4096 bytes and contain exactly the
  configured 1–16 metric names. Values must be zero or finite positive numbers
  in the range 1e-30 to 1e30. Do not put credentials in the report.
- Each of 1–15 repetitions starts in a fresh sandbox. All share the job
  timeout and log budget. Reserve the log prefixes `RF_SAMPLE ` and
  `RF_CONTEXT ` for runner metadata. A missing or malformed report fails
  the job even in warning mode.
- The scheduler takes the median for each metric and looks up the most recent
  earlier successful baseline job for that repository and policy revision.
  Tag, PR and historical runs cannot establish the baseline. Matching requires
  the same runner ID, CPU model, architecture, kernel, CPU affinity, detected
  cgroup limits, job limits, label and input fingerprint. The comparison does
  not detect unrelated host load or changes to the benchmark code. The first
  measurement and differing environments are explicitly marked as unscored.
- The run shows the median, baseline link, percentage change, allowed loss
  and a trend over up to ten matching baseline samples plus the current run.
  A nonzero value against a zero baseline has no defined percentage. The
  direction still determines regression. Commit and PR pages collapse the
  latest report for their SHA and current policy.
- Tolerance is a percentage. A loss strictly above it yields a warning by
  default. Use `on_regression: fail` to fail a comparable regression and
  block dependent jobs. Add `required: [speed]` at the top level and protect
  the target branch to require that job for merging. Wait for the scheduler
  to finalize the report before merging.
