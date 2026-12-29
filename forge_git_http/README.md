# Git Smart HTTP

Mount this adapter on a private HTTP/1 listener behind a TLS reverse proxy.
Forward Authorization and Git-Protocol, and disable caching. The project URL
is `https://forge.example/owner/name.git`. Supply the account name and its
Git token when Git asks for credentials. Create a separate named token for
each client in **Settings → HTTPS tokens**. Copy it when first shown. Issuing
another token preserves the previous ones. Revoking a row invalidates only
that token. Keep tokens out of URLs and logs.

The adapter exposes two RPC services and their discovery requests. It
checks access on every request and again after reading each POST. Both the
advertisement and the RPC for receive-pack require write access. The repository
path comes from the authorized database ID. Discovery and pushes use
`git http-backend`. For standard bare repositories, the read RPC runs
`git upload-pack --strict --stateless-rpc` directly with the validated
protocol version in `GIT_PROTOCOL`. This avoids a waiting CGI process and
the copy used to remove CGI response headers. Custom configuration sections,
including HTTP switches and includes, fall back to the CGI path. Both paths
use a fresh environment and the same cancellation and concurrency limits.

The adapter buffers one exchange. Requests and responses each have an 8 MiB
limit. The CGI header block has a separate 16 KiB limit. Two exchanges can
read bodies or run Git concurrently. Each has up to 30 seconds for the
request body and a separate 30 seconds for the child process. An oversized
request gets 413. A truncated backend response fails with 502 before any pack
bytes reach the caller. Compressed HTTP request bodies get 415. Use SSH for
larger transfers. Disk growth and Git's CPU and memory need host-level limits.

The Linux fixture opens an ephemeral loopback port and uses a temporary
database, disposable accounts and system Git. It checks access, token
revocation, binary push, v0, v1 and v2 clone, pull and size limits. TLS and the
production proxy are outside this fixture.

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

Tracking is best effort. A failed history scan or a failed counter write does
not change Git's response. The scan inspects at most 4,096 reflog records.
Previously unrecorded HTTPS pushes cannot be assigned retrospectively from a
commit author's email.
