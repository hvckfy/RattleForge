# RattleForge Actions runner

Run one Python process per slot on a **separate Linux worker host** under a
dedicated, unprivileged account. Python 3.9+ and its standard library are
sufficient. Install `rattleforge_runner.py` and the operator's executor in
administrator-controlled directories outside all checkouts. Keep the forge
database, Git storage and server secrets off the worker.

## Check the connection

1. In the project's runner settings, issue a one-time registration code for
   **label `probe` and one slot**. Use a separate registration and token file
   for this check. A probe claims a job before it learns its label. Using a
   production registration can therefore mark a real job as failed.
2. As the worker account, create a private directory and register. Substitute
   the HTTPS origin configured by your administrator. Enter the code at the
   hidden prompt. For provisioning, supply one line using a private stdin
   pipe. Keep the code out of arguments and shell history.

   ```sh
   umask 077
   mkdir -m 700 "$HOME/.rattleforge"
   python3 -I /opt/rattleforge/rattleforge_runner.py \
     --origin https://forge.example --token-file "$HOME/.rattleforge/probe.json" \
     register --name channel-check
   ```

3. Queue a manual run for the same project and label `probe`. Run the check.

   ```sh
   python3 -I /opt/rattleforge/rattleforge_runner.py \
     --origin https://forge.example --token-file "$HOME/.rattleforge/probe.json" \
     probe
   ```

The client claims at most one assignment, renews its lease, writes a short
log and reports success. It invokes no executor. If the queue is empty,
the client prints `No job available`. Confirm the log in the project before
revoking the test registration.

## Operate a slot

Register separately for the intended project, label and slot count. Use
the same registration command with a fresh code, a new name and the file
`$HOME/.rattleforge/linux.json`. Start one copy per allowed slot.

```sh
python3 -I /opt/rattleforge/rattleforge_runner.py \
  --origin https://forge.example --token-file "$HOME/.rattleforge/linux.json" \
  run --executor /opt/rattleforge/execute-job --timeout 600
```

Add `--once` to poll once. A one-shot process returns 0 for an empty queue or
success and 1 for a failed assignment or client error. A continuous worker
waits five seconds between empty polls. It keeps polling after job failures.
Use a service manager to stop the worker and all processes in its control group.

The client verifies TLS and hostnames, connects directly and rejects redirects.
For a private CA, pass `--ca-file /absolute/path/to/ca.pem` before the subcommand.
The credential file is bound to the server hostname and port. The client
requires an owned regular file with mode 0600 under an owned directory with
mode 0700. It rejects symlinks and never overwrites an existing registration.
If registration is interrupted after the server consumes the code, revoke
that registration and use a new code and filename.

## Executor contract

Supply a trusted executable using an absolute path without symlinks. Its
owner must be root or the worker account. Group and other users must have no
write permission. The worker invokes this fixed program with no arguments, an
empty environment, working directory `/` and a private process group. It supplies
one UTF-8 JSON object and a newline on stdin.

```json
{"id":19,"attempt":2,"owner":"dev","name":"demo","branch":"main","oid":"1234567890abcdef1234567890abcdef12345678","label":"linux"}
```

Use the immutable commit ID. Treat every field as data. The runner sends no
commands, repository contents, access token or checkout credentials. The
operator defines how an approved executor obtains the exact revision and
which checks it performs. Exit 0 signals success. Other exits fail the job.
Only stdout goes to the project log. Keep credentials out of it. The client
discards stderr.

**The executor is trusted code running under the worker's account.** An empty
environment cannot prevent that account from opening its own token file.
Run untrusted workloads under a separate identity in a disposable sandbox
with filesystem, network, CPU, memory and disk limits. Keep the credential
directory out of the sandbox. The executor must arrange independent cleanup
for detached containers and remote workloads, including after a forced stop.

The executor deadline defaults to 600 seconds and accepts 1–3600 seconds.
The worker sends heartbeats every 20 seconds for a 90-second lease. It sends
UTF-8 chunks of at most 8192 bytes using byte offsets. Each attempt allows
65536 log bytes, including 128 reserved for a final diagnostic. Exceeding
the output limit or deadline stops the local process group and fails the job.
Invalid UTF-8 is replaced, and control characters except tabs and newlines
become spaces.

If the lease is lost or a request has an unknown outcome, the worker stops
the executor without replaying log writes or reporting success. The server
can reassign the job after expiry. Design external operations to tolerate
retries and distinguish attempts using the pair `id` and `attempt`.

## Linux checks

From the project root, run `python3 -m unittest discover -s runner`.
The tests use fake HTTPS responses and temporary local executors. The
`probe` procedure above checks the deployed TLS endpoint.
