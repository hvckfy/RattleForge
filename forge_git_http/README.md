# Git Smart HTTP

Use direct HTTPS or a private HTTP/1.1 listener behind a TLS reverse proxy.
Forward Authorization and Git-Protocol, and disable caching. The project URL
is `https://forge.example/owner/name.git`. Supply the account name and its
Git token when Git asks for credentials. Create a separate named token for
each client in **Settings → HTTPS tokens**. Copy it when first shown. Issuing
another token preserves the previous ones. Revoking a row invalidates only
that token. Keep tokens out of URLs and logs.

The `fang_git_http` readiness adapter exposes both RPC services and discovery. It
checks access on every request and again after reading each POST. Both the
advertisement and the RPC for receive-pack require write access. The repository
path comes from the authorized database ID. Discovery and pushes use
`git http-backend`. For byte-for-byte default bare configurations, the read RPC runs
`git upload-pack --strict --stateless-rpc` directly with the validated
protocol version in `GIT_PROTOCOL`. This avoids a waiting CGI process and
the copy used to remove CGI response headers. Other configurations, including repositories with explicit reflog settings,
HTTP switches and includes, use CGI. Both paths
use a fresh environment and the same cancellation and concurrency limits.

## Transfer limits

The transfer settings take positive decimal integers at server startup.
Invalid values fail startup. Both direct TLS and the proxy listener use the
same settings. Changing these limits does not change SSH or browser uploads.

| Setting | Default | Scope |
|---|---:|---|
| `RF_GIT_MAX_PUSH_BYTES` | 4294967296 | Per receive-pack HTTP body and Git receive.maxInputSize, at most 1 TiB |
| `RF_GIT_MAX_DOWNLOAD_BYTES` | 4294967296 | Per upload-pack response or ZIP/tar.gz snapshot, at most 1 TiB |
| `RF_GIT_MAX_ACTIVE` | 2 | Shared by discovery, RPC and archive downloads, 1–3 concurrent transfers |
| `RF_GIT_TIMEOUT_SECONDS` | 1800 | Separate request-body and child deadlines, at most 86400 seconds |

Fang 0.3.0 handles socket readiness for both direct TLS and the HTTP proxy
listener. Git commands, authorization queries and upload staging run on a
dedicated pool of up to `RF_GIT_MAX_ACTIVE` workers. A transfer holds a shared
slot through reporting and child cleanup. Busy routes return 503. The
readiness driver has separate admission, body, work and output deadlines.
Idle limits, proxy timeouts and filesystem delays can also affect elapsed time.

Browser archives share the Git worker pool and use `fang_process_stream`.
RattleForge selects an accessible commit by SHA and supports both ZIP and
tar.gz. The optional Git adapter archive route is disabled because it serves
only HEAD as ZIP and expects an HTTPS token instead of a browser session.

Both fixed-length and chunked requests support `Expect: 100-continue`. At
the origin, Fang checks admission before issuing the interim response. A
proxy may itself send the interim response. For nginx, use
`proxy_http_version 1.1`, `proxy_request_buffering off` and
`proxy_buffering off` on these routes. Allow the configured request size
and sufficiently long upstream timeouts.

Input up to 4 KiB fits a prefilled pipe. Larger input requires a filesystem
supporting Linux `O_TMPFILE` on the private repository directory
(`$RF_DATA/repos`, mode 0700). The worker writes an anonymous file there in
bounded spans. Git receives a descriptor only after the complete body and
a second authorization check. This prevents a delete-only push with a
valid Git command but an incomplete HTTP body from changing refs.

Reserve disk space for simultaneous staging files, Git
quarantine and the repository itself. Failed or interrupted uploads release
staging space when the last descriptor closes. Git's own disk, CPU and memory
use still need host-level limits.

Clone, fetch and browser archives use demand-driven reads of up to 64 KiB.
An aborted client write, child failure or download limit violation terminates
the stream without a successful final chunk. The producer owns the transfer
permit and cancels and reaps unfinished Git processes. The CGI fallback checks
its 16 KiB header block before sending the HTTP status. Discovery replies,
receive-pack status and fetch negotiation requests retain separate 8 MiB
bounds. Oversized requests return 413. Compressed HTTP request bodies get 415.

## Verification

The Linux fixture opens an ephemeral loopback port and uses a temporary
database, disposable accounts and system Git. It checks access, token
revocation during upload, an interrupted delete-only push, admission,
the first wire response to `Expect: 100-continue`, binary push and fetch
beyond 8 MiB, v0, v1 and v2 clone, the CGI fallback and independent size limits. The
server's `tests/https.py` checks TLS. Set `RF_SMOKE_LARGE_GIT=1` for the
[large repository check](../docs/git-transport.md#large-repository-check).
The production proxy and multi-GiB disk
and memory behavior require separate deployment tests.

```sh
bazel test //forge_git_http:http_test
bazel build //forge_git_http:http_probe
python3 forge_git_http/tests/test_http.py bazel-bin/forge_git_http/http_probe
```

## Profile activity

On a push the server records the authenticated account, the branch tips before
the update and a fresh per-request reflog marker. After Git replies it counts
commits reachable from matching updates, excluding the previous branch tips.
A successful HTTP response by itself cannot establish that Git accepted a ref.
Discovery, clones and fetches skip this work. Rejected pushes and unchanged refs
add no activity. SSH and HTTPS share a unique account, repository and commit key.

For a nonempty push, the worker enables `core.logAllRefUpdates=always`
when the repository has no explicit setting. Existing values, including an
operator's decision to disable reflogs, take precedence. Enabling reflogs
causes later fetches to use the configuration-aware CGI path.

Tracking is best effort. A failed history scan or a failed counter write does
not change Git's response. The scan inspects at most 4,096 reflog records.
Previously unrecorded HTTPS pushes cannot be assigned retrospectively from a
commit author's email.
