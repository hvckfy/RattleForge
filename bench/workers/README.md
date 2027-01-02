# Fast requests while Git and MCP are busy

Run from the checkout root on an isolated Linux host with Python 3.10+, Git,
OpenSSL, a free loopback port 8080 and a built RattleForge server. The probe
never connects to a production address. It creates a new temporary directory,
account, project, commit, credential set and leased Actions job for each binary
and repeat. Do not run it alongside the smoke tests on the same host.

```sh
python3 bench/workers/run.py bin/rattleforge --seconds 3 --rounds 1 --check-burst
python3 bench/workers/run.py bin/rattleforge --seconds 3 --rounds 1 --check-writes --tls
python3 bench/workers/run.py bin/rattleforge --baseline /tmp/forge-before --rounds 6 --seconds 20 > http.jsonl
python3 bench/workers/run.py bin/rattleforge --baseline /tmp/forge-before --rounds 6 --seconds 20 --tls > tls.jsonl
```

Use `--check-burst` for the extra history queue regression test. It starts
32 readers together after both timed phases and checks one more heartbeat.
The `history_burst` line reports individual response counts. This check is
separate from the timed workload.

Use `--check-writes` to exercise the candidate's issue writer after timing.
The probe holds a SQLite write transaction in its disposable database,
submits 16 distinct comments, checks that the listener can still serve
the login page and releases the lock after the excess requests receive
HTTP 503. It compares every successful POST against the stored comments,
checks that refused writes left no rows and submits one more comment
after recovery. The `issue_writes` line reports response counts. The
baseline skips this check because older servers write synchronously.

The optional baseline must have the same login, runner enrollment, MCP token
and manual job forms as commit `4619a14`. Both binaries use the same generator.
Their launch order alternates. The TLS mode generates a temporary CA, verifies
the server certificate and connects directly to the TLS listener. Each client
opens a new connection per request. Keep HTTP and TLS results separate.

## Measurements

After one warmup of each route, the first phase runs a fast login-page reader
and an authenticated lease heartbeat client. The second keeps those clients and
adds two pairs of clients by default. Each pair reads the private commit history
and fetches a real file over MCP. Use `--pairs N` to change this pressure.
Each client waits for its previous reply. Heartbeats also wait 20 ms between
replies. This is a closed-loop stress test. The heartbeat cadence is deliberately
higher than a normal runner's. The runner finishes the same attempt at the end.

The first JSON line includes binary digests, CPU affinity and startup diagnostic
checks. Each subsequent line describes one phase.

- `requests` gives success counts, throughput, p50, p95, p99, maximum latency
  and failures per operation. Latency includes connection setup, reading and
  validating the response. `claim_ms` is one HTTP claim round trip per instance.
- `server_cpu_s` and `children_cpu_s` use Linux process accounting for the server
  and its reaped children. CPU per success covers the combined workload.
  RSS samples cover the server process only, approximately every 20 ms.
- `write_syscalls` and `write_bytes` are process I/O counters from
  `/proc/PID/io`. They include non-database writes. Use the same filesystem
  and workload when comparing. They cannot isolate SQLite latency or contention.
- The diagnostic check uses five deliberate startup failures with a private
  synthetic marker. It validates the JSON records written to a real stdout file,
  checks both output streams for the marker, and repeats with stdout pointed
  at `/dev/full`. Reported CPU includes the entire failing process. This does
  not measure per-event overhead and successful HTTP requests emit no such log.

The command exits unsuccessfully on invalid replies, timeouts, admission
refusals or stalled clients. If deliberately overloading the queue, inspect
the per-route errors. Compare like-for-like per phase and repeat, including
throughput, errors and sample counts alongside tail latency. A short run is
only a functional check. Use longer paired runs on an idle host before drawing
performance conclusions.
