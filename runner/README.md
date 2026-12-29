# RattleForge Actions runner

The default isolated executor runs on Linux. For trusted builds use
[operator profiles](NATIVE.md) on dedicated Linux (Docker or Shell),
macOS (Shell) or Windows (PowerShell) workers. Each label selects a
separate registered slot. Native profiles also support artifact and cache
transfers. The examples below cover the original Linux adapter.

Run one Python process per slot on a **separate Linux worker host** under a
dedicated, unprivileged account. Python 3.9+ and its standard library are
sufficient. Install `rattleforge_runner.py` and the operator's executor in
administrator-controlled directories outside all checkouts. Keep the forge
database, Git storage and server secrets off the worker.
See the [installation guide](../deploy/runner/README.md) for systemd and
Docker, and the [Linux executor guide](LINUX.md) for the isolated adapter.

## Check the connection

1. In the project's runner settings, issue a one-time registration code for
   **label `probe` and one slot**. Use a separate registration and token file
   for this check. A probe claims a job before it learns its label. Using a
   production registration can therefore mark a real job as failed.
   The registration code expires after ten minutes.
2. As the worker account, create a private directory and register. Substitute
   the HTTPS origin configured by your administrator. Enter the code at the
   hidden prompt or supply one line using a private stdin pipe. Registration
   requires a private interactive terminal even when reading from a pipe.
   Keep the code out of arguments, terminal recordings and shell history.

   ```sh
   umask 077
   mkdir -m 700 "$HOME/.rattleforge"
   python3 -I /opt/rattleforge-runner/rattleforge_runner.py \
     --origin https://forge.example --token-file "$HOME/.rattleforge/probe.json" \
     register --name channel-check
   ```

3. After saving the runner credential the client shows a separate one-time
   confirmation code on `/dev/tty`. Share just this confirmation privately
   with the project owner. The owner verifies the runner identity and enters
   the code in the project's runner settings within ten minutes of registration.
   Keep the token file on the worker. The client never saves the confirmation.
4. After approval, queue a manual run without secrets for the same project
   and label `probe`. Run the check.

   ```sh
   python3 -I /opt/rattleforge-runner/rattleforge_runner.py \
     --origin https://forge.example --token-file "$HOME/.rattleforge/probe.json" \
     probe
   ```

The client claims at most one assignment, renews its lease, writes a short
log and reports success. It invokes no executor. If the queue is empty,
the client prints `No job available`. Confirm the log in the project before
revoking the test registration.

## Operate a slot

Register and approve separately for the intended project, label and slot count.
Use the same registration command with a fresh code, a new name and the file
`$HOME/.rattleforge/linux.json`. Start one copy per allowed slot.

```sh
python3 -I /opt/rattleforge-runner/rattleforge_runner.py \
  --origin https://forge.example --token-file "$HOME/.rattleforge/linux.json" \
  run --executor /opt/rattleforge-runner/execute-job --timeout 600
```

Add `--once` to poll once. A one-shot process returns 0 for an empty queue or
success and 1 for a failed assignment or client error. A continuous worker
waits five seconds between empty polls. It keeps polling after job failures.
Use a service manager to stop the worker and all processes in its control group.

`probe` and ordinary `run` processes request only jobs without secrets.
Add `--allow-secrets` to `run` only on a worker authorized to handle protected
inputs. Only this option enables `POST /_runner/claim?protected=1&multi=1`. If a
server sends a secret without that opt-in, the client skips the executor,
attempts to report failure and stops polling.

The client verifies TLS and hostnames, connects directly and rejects redirects.
For a private CA, pass `--ca-file /absolute/path/to/ca.pem` before the subcommand.
The credential file is bound to the server hostname and port. The client
requires an owned regular file with mode 0600 under an owned directory with
mode 0700. It rejects symlinks and never overwrites an existing registration.
If registration is interrupted after the server consumes the code or the
confirmation is lost, revoke that registration and use a new code and filename.
Upgrading from the earlier single-step enrollment also requires a fresh
registration and approval. The server invalidates legacy worker tokens.

## Executor contract

Supply a trusted executable using an absolute path without symlinks. Its
owner must be root or the worker account. Group and other users must have no
write permission. The worker invokes this fixed program with no arguments,
working directory `/` and a private process group. It supplies only the seven
metadata fields below as one UTF-8 JSON object and a newline on stdin.

```json
{"id":19,"attempt":2,"owner":"dev","name":"demo","branch":"main","oid":"1234567890abcdef1234567890abcdef12345678","label":"linux"}
```

Use the immutable commit ID. Treat every field as data. The operator defines
how an approved executor obtains the exact revision and which checks it
performs. Exit 0 signals success. Other exits fail the job.

The worker builds a new environment containing only job inputs. Each entry
from `env` and `secrets` is exposed as `RF_INPUT_<NAME>` with UTF-8 bytes.
For example, `PATH` becomes `RF_INPUT_PATH`. There can be up to 16 ordinary
variables and eight secrets. Names must match `[A-Z][A-Z0-9_]{0,47}` and be
unique across both maps. Each value must contain 1–1024 UTF-8 bytes without
ASCII control characters. The runner never passes its own token or inherited
environment to the executor.

For jobs with a secret the worker redirects both stdout and stderr to
`/dev/null` and sends no log requests, even on timeout or executor failure.
Heartbeats and the final success flag still reach the server. Jobs without
secrets send stdout to the project log and discard stderr. Keep sensitive
values out of ordinary variables and logs.

**The executor is trusted code running under the worker's account.** That
account can read the token file and may be able to inspect other processes'
environments. Isolate workers of different trust levels under separate accounts.
Treat all `RF_INPUT_*` entries as potentially sensitive. Forward only explicitly
approved inputs to an isolated workload and never dump the environment.
Run untrusted workloads under a separate identity in a disposable sandbox
with filesystem, network, CPU, memory and disk limits. Keep the credential
directory out of the sandbox. The executor must arrange independent cleanup
for detached containers and remote workloads, including after a forced stop.

The executor deadline defaults to 600 seconds and accepts 1–86400 seconds.
The worker sends heartbeats every 20 seconds for a 90-second lease. For
ordinary jobs it sends UTF-8 chunks of at most 8192 bytes using byte offsets.
Each attempt stores up to 64 MiB of logs. Near the limit the runner retains
the last 64 KiB for the end of the job and drains excess output without
stopping the build. A marker indicates omitted text in ordinary logs.
Write declared output values and benchmark lines at the end of the job,
since markers in the omitted section cannot be recovered. The execution
deadline still stops the local process group and fails the job.
Invalid UTF-8 is replaced, and control characters except tabs and newlines
become spaces.

If the lease is lost or a request has an unknown outcome, the worker stops
the executor without replaying log writes or reporting success. The server
can reassign the job after expiry. Design external operations to tolerate
retries and distinguish attempts using the pair `id` and `attempt`.

## Linux checks

From a source checkout, run `python3 -m unittest discover -s runner`.
The tests use fake HTTPS responses and temporary local executors. The
`probe` procedure above checks the deployed TLS endpoint.
