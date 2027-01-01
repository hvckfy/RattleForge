# Git transfer paths in RattleForge 0.1.1

The server mounts Git Smart HTTP and browser archives on the same Fang 0.3.0
readiness driver for direct HTTPS and HTTP behind a TLS proxy. SSH continues
to use the separate forced command. See the [transfer limits and proxy
settings](../forge_git_http/README.md#transfer-limits) before upgrading.

| Request | Identity | Required permission |
|---|---|---|
| `GET /owner/project.git/info/refs?service=git-upload-pack` | HTTPS token | Read |
| `POST /owner/project.git/git-upload-pack` | HTTPS token | Read |
| `GET /owner/project.git/info/refs?service=git-receive-pack` | HTTPS token | Write |
| `POST /owner/project.git/git-receive-pack` | HTTPS token | Write |
| `GET /owner/project/archive?sha=<full-oid>&format=zip` | Browser session | Read |
| `GET /owner/project/archive?sha=<full-oid>&format=tar.gz` | Browser session | Read |

## Request lifecycle

1. The shared Basic parser extracts a Git credential in bounded scratch space.
   Only the login and the full keyed digest of the individual token cross
   the worker boundary. Browser downloads pass a session digest instead.
2. A dedicated worker checks the current database rows. The grant binds
   the account and numeric repository, even if a name is reused. A request
   that exceeds admission limits receives a final error before an origin
   `100 Continue` response.
3. For each POST, the worker stages the complete request and rechecks the
   same credential, user, repository and permission before dispatch. The
   first check alone cannot authorize an upload that outlasts its token.
4. A real receive-pack gets a unique reflog marker and a pre-push branch
   snapshot. Only commits from matching ref updates are counted. The
   [accounting rules](../forge_git_http/README.md#profile-activity) cover
   rejected refs and missing history.
5. The readiness driver requests process output as the client consumes
   it. A failure after headers terminates the stream without a successful
   final chunk. The worker cancels and reaps unfinished children.

Archive links pin a reachable commit and produce a `source-<short SHA>/`
directory. The browser worker verifies the session and repository again
after resolving reachability. Existing links using
`/explore?mode=archive&sha=…&format=…` lead to the dedicated route via a
303 redirect. Scripts consuming those links must follow redirects or use
the new path directly.

## Upgrade checks

- Confirm the repository directory is private, is on a filesystem with
  anonymous temporary file support, and has room for staging, Git
  quarantine and the final repository. Test this on the actual volume
  mounted in the server container or service.
- Use the [Linux loopback fixture](../forge_git_http/README.md#verification)
  to check both process paths, limits, interrupted pushes and revocation.
  Run `tests/https.py` for direct TLS and `tests/smoke.py` for snapshots.
- On a disposable repository, test the intended large pack size through the
  production proxy. Check disk and process memory under concurrent load,
  then verify the fetched commit and extracted files. The loopback fixture
  exercises bounded transfers above 8 MiB by default.

### Large repository check

With at least 16 GiB free in the temporary directory, run the extended
TLS fixture from the repository root.

```sh
RF_SMOKE_LARGE_GIT=1 python3 tests/https.py bazel-bin/rattleforge
```

This pushes a 2,080 MiB random blob, creates a fresh bare clone and
fetches the same commit into an existing clone. Both clients verify the
tip, the size of the blob and object integrity with `git fsck --full`.
The test uses loopback TLS. Proxy limits and production throughput need
a separate check on the target deployment.
