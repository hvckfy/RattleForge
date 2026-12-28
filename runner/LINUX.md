# Linux job executor

Install the [runner service or image](../deploy/runner/README.md) on a dedicated Linux worker.
The worker must support unprivileged user namespaces and Bubblewrap with
`--disable-userns`. Container runtimes can prohibit nested namespaces.
The executor fails closed when isolation is unavailable. Use a separate Linux
worker with the required features in that case. Keep the Docker socket and
host directories out of jobs.

## Authorize source access

Create a dedicated read-only repository member and issue its Git token.
Create `/etc/rattleforge-runner/executor.json` as root, with the runner's group
and mode 0640. Protect its parent directory against changes by other users.
Use the same origin as the runner and a certificate trusted by system Git.
Replace the token placeholder locally.

```json
{
  "origin": "https://forge.example",
  "projects": {
    "alice/demo": {
      "login": "reader",
      "token": "<read-only Git token>",
      "label": "linux",
      "inputs": ["REGION"],
      "input_branches": ["main"]
    }
  }
}
```

Add an entry per approved repository, including on personal and instance
runners. The Git token and runner registration token are independent.
A job with an input outside either allowlist fails before checkout. Keep
both lists empty to disallow all inputs.

## First job

Commit this file at `.rattleforge/workflow.sh` on the selected branch.

```sh
set -eu
test -f README.md
printf 'Verified README in %s\n' "${RF_INPUT_REGION:-local}"
```

Select **Actions**, the branch and the matching runner label. Click
**Запустить**. The executor fetches the branch over HTTPS and verifies
the assigned commit ID. A changed tip requires a new run. The server
limits Git HTTP transfers to 8 MiB each way. The executor accepts up to
4096 regular files and 32 MiB of file contents. Symlinks and submodules
are refused.

The bundled BusyBox tool tree is for small shell checks. Each job gets
a fresh writable copy in `/work`, read-only source at `/src`, a private
temporary filesystem and no external network. The sandbox process is
limited to 300 seconds. Files disappear after the job. Keep service or
container resource limits in place. Supply a separate trusted executor
for other toolchains.

For a protected run, explicitly enable `--allow-secrets` on the runner
and list the approved input and branch in the worker policy. Verify the
exact revision before releasing a secret. The script receives it in
`RF_INPUT_<NAME>`. The runner discards all output for that job. Never
expose production secrets to untrusted code.
