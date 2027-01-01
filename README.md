# RattleForge

A small, invite-only Git forge for a private domain. The server uses Rattle,
Fang, SQLite and the system Git executable. It serves Russian and English HTML. Editing works without
JavaScript. Local scripts enhance Markdown, diff preview, syntax coloring and live updates.

**0.1.1 development branch for Linux x86-64.** See the [server](deploy/server/README.md) and
[runner](deploy/runner/README.md) installation guides for systemd and Docker.
Use a disposable data directory for the first Linux validation. Do not
point it at existing Forgejo storage.

The [build](MODULE.bazel) pins the Fang 0.3.0 packages to
[`eb3c0179`](https://github.com/hvckfy/Rattle-Fang/tree/eb3c017963684453df0273cc1ec884357ebb72ba).
The loopback HTTP and direct HTTPS modes each use a readiness-driven HTTP/1
listener with 48 connections and up to 16 requests per connection. Git
transfers, disk files and repository browsing use separate worker pools.
See the [Fang package map](docs/fang-packages.md) and [server limits and proxy configuration](deploy/server/README.md#limits-and-reverse-proxy).

See the [measured comparison with Forgejo](docs/forgejo-comparison.md) for
throughput, CPU, tail latency, memory, Git transfers and the test conditions.

## What is connected

- A local bootstrap command creates the first administrator. Later accounts
  require a single-use link from **Пользователи**. Account and project
  invitations expire after 24 hours. Sessions last seven days.
- Internal repositories are readable after login. Private repositories are
  visible to the owner and invited members. Project owners grant read or write
  access under **Repository settings → Members**. Instance administrators have no implicit access
  to private repositories.
- The logo opens the repository directory. Select an owner in a repository
  breadcrumb to open their profile. Your name at the top right opens yours.
  The branch menu, file breadcrumbs and Files/History buttons support keyboard
  navigation. Writers can delete a branch from the picker after confirming
  its name. The default, protected and last remaining branches are excluded.
  Files, commits and the root README are rendered from Git objects.
  Writers can create, edit, move and delete regular UTF-8 files (up to 32 KiB).
  They can commit directly or create a branch and open a PR. A changed branch tip cannot silently overwrite a push.
  See [Git limits](forge_git/README.md).
- Press **T** in a repository to find a file or search code. File views offer
  Raw, Copy, History and Blame. You can also download a ZIP or tar.gz
  snapshot for a reachable commit and protect branches as a repository owner.
- **Notifications** shows mentions and replies to your issues and PRs.
  The inbox and active job logs use [server-sent events](docs/web-interface.md#live-updates)
  with a polling fallback.
- In **Settings → Language and theme**, choose English or Russian and light, dark or system appearance.
  File names, issue text, commit messages and custom board stages keep their original wording.
- Your private profile calendar counts newly delivered commits by UTC push date
  across repositories you can currently access. The SSH key or Git HTTPS token
  identifies the uploader. The same account gets one entry per repository and
  commit across both transports. Earlier pushes without attribution stay uncounted.
- Owners can remove a project in **Repository settings**, after typing its full
  name. Project metadata is deleted. The numbered Git directory normally moves
  to `repos/<id>.git.deleted`. Back up the entire data directory before
  destructive changes. There is no restore button.
- Under **Settings → Password**, confirm the current password and the new one.
  All browser sessions are revoked, including the current one. Git credentials
  (HTTPS tokens and SSH keys) are managed separately.
- **Settings → HTTPS tokens** lets you issue a named token for each client.
  Copy it when it appears. Only the name is listed afterwards. The trash
  icon revokes the selected token and leaves the others active.
  **Settings → SSH keys** manages named Ed25519 public keys. [OpenSSH](forge_ssh/README.md) runs separately.
  Set `RF_SSH_HOST` if SSH uses a different hostname. Clone URLs use the `git` user on port 22.
- **Settings → Profile** stores a display name, biography and local PNG/JPEG avatar.
  Pin a project from your directory or search visible projects, issues and PRs with Ctrl/⌘ K.
- **Issues** switches between a list and a board. Writers can assign issues, add labels,
  link a branch or PR, edit cards, and move them between stages. Owners can configure
  the stages and transitions in **Settings → Issues and board**, using the builder
  or portable [board YAML](docs/boards.md). Use `[[src/main.rt]]` to link to a file.
- **Commits** opens a patch, branch comparison or immutable snapshot. The file viewer
  links to line history and blame. [Pull requests](docs/history.md) follow both branches
  and preserve the SHA pair reviewed in earlier comments. Merges check both tips.
- **Releases** separates release notes and tags. Use **+** to start a draft.
  [Publish existing tags and CI artifacts](docs/ci-files.md) or upload multiple files.
  The release API supports resumable uploads and range downloads.
- **Actions** queues a branch tip for a matching external runner. Select
  a branch and label, then open a run to see its attempt, status and log.
  Owners register project runners under **Settings → Runners** and personal runners
  under **Мои раннеры**. Administrators manage **Раннеры сервера**. Internal
  projects share this last pool. Private projects require explicit opt-in.
  Each runner has one slot limit across all of its projects. Confirm the
  second one-use code on the intended machine within ten minutes.
  [Runner leases](docs/actions.md#runner-leases-and-logs) share one SQLite
  transaction with the attempt record. [Start a runner VM on demand](docs/runner-power.md) from an approved inventory.
  Always-on runners need no power settings.
- The owner manages repository inputs under **Settings → Variables and secrets**. Plain variables
  are shared with jobs. Secrets use Fang's AES-256-GCM provider with a separate server key.
  A protected run binds the commit, one to eight secret IDs and a trusted runner.
  [Scoped values and deployment grants](ci/README.md#owner-and-environment-inputs)
  allow explicit sharing across selected projects and environments.
  Expand a shared value to rotate all linked copies in one transaction.
  A separately replaced or revoked copy leaves the group. Older independent
  bindings remain independent, including those with identical names.
  Protected logs are disabled by default.
  Review the code and runner before granting access. The job can use and
  disclose any value granted to it. Losing the key loses the stored secrets.
  For automatic triggers, optional explanations and benchmark reports, see
  [Actions](docs/actions.md) and the [automation API](docs/automation.md).
  Choose the [isolated Linux executor](runner/LINUX.md) for ordinary checks or
  [trusted Shell and Docker workers](runner/NATIVE.md) for native builds.

See the [web interface notes](docs/web-interface.md) for navigation, display,
and the operational limits of browser editing and deletion.

## Releases

The release workflow accepts a new version tag on a commit already in
`main`. Supported forms are `vX.Y.Z` and `vX.Y.Z-alpha.N`, `-beta.N` or `-rc.N`.
It builds both Linux service archives, checks the Docker images and publishes
the archives, checksums, image digests and standalone runners for Linux x86-64,
Windows x86-64 and macOS arm64 on GitHub Releases. GHCR image
names are `ghcr.io/hvckfy/rattleforge` and `ghcr.io/hvckfy/rattleforge-runner`.
Use the exact tag for both. Manual workflow runs never publish.
The Forgejo comparison runs after publication and uses the released server archive.
Follow the [upgrade checklist](deploy/server/README.md#upgrading-the-server)
before switching your server, SSH helper and scheduler to the new release.

## First Linux validation

Target x86-64 Linux, glibc 2.34 or later, Git 2.43+, Bazel 9.3.1 and the Rattle
toolchain. The root module pins Fang, the process fork and Rattle. Keep
Fang's isolated OpenSSL provider for the password implementation. Its build
also needs GCC, make, Perl and GnuPG. Use Python 3.10+, PyYAML and the
OpenSSL command-line tools for integration fixtures and temporary certificates.
The browser fixture expects a free loopback port 8080.

The shared `FANG_REV` in [MODULE.bazel](MODULE.bazel) also pins the
[automation model generator](docs/automation.md#generated-response-models).
The profile and `/activity` share a typed SQLite decoder for the UTC day
number and the two dates of the 12-week interval. It checks column count,
storage classes and nulls at runtime. The access tests check the date order
separately because SQLite represents both dates as text. This decoder needs
no migration. Actions and disk storage install additional tables on startup.

```sh
bazel build //:rattleforge //forge_ssh:rattleforge_ssh
bazel test //forge_access:access_test //forge_work:work_test //forge_git_http:http_test //forge_ssh:ssh_test
bazel test //forge_pull:pull_test //forge_actions:actions_test //transfer_limits:limits_test
python3 tests/smoke.py bazel-bin/rattleforge
python3 tests/https.py bazel-bin/rattleforge
python3 forge_ssh/tests/transport.py bazel-bin/rattleforge bazel-bin/forge_ssh/rattleforge_ssh
python3 -m unittest discover -s runner
python3 -m unittest discover -s ci
python3 -m unittest discover -s tests -p 'test_*.py'
python3 bench/workers/run.py bazel-bin/rattleforge --seconds 3 --rounds 1
python3 bench/workers/run.py bazel-bin/rattleforge --seconds 3 --rounds 1 --tls
bazel build //forge_git:git_probe //forge_git_http:http_probe
python3 forge_git/tests/test_git.py bazel-bin/forge_git/git_probe
python3 forge_git_http/tests/test_http.py bazel-bin/forge_git_http/http_probe
```

The MCP wire test in unittest discovery expects the packaged `bin/rattleforge`
and skips that case when the binary is absent. See the [worker comparison
guide](bench/workers/README.md) for repeated measurements and a baseline.

As a dedicated service user, choose a private database and Git storage
directory. Use a protected configuration source to supply five different
persistent, independently random secrets (for example 32 random bytes
encoded as hex per secret). Keep them across restarts. The web service
expects `RF_SESSION_KEY`, `RF_INVITE_KEY`, `RF_GIT_KEY`, `RF_RUNNER_KEY`
and `RF_SECRETS_KEY` (exactly 64 hexadecimal characters). Never pass those
values to clients, runners or a checked-in file.

```sh
umask 077
export RF_DATA=/srv/rattleforge
export RF_ORIGIN=https://forge.example
mkdir -p "$RF_DATA/repos"
# Set RF_BOOTSTRAP_PASSWORD for this command only, with at least 12 characters.
bazel-bin/rattleforge bootstrap alice
unset RF_BOOTSTRAP_PASSWORD
bazel-bin/rattleforge serve
```

The `serve` command binds to `127.0.0.1:8080`. Use a TLS reverse proxy that
preserves the browser Origin and the Git Authorization and Git-Protocol
headers. Set RF_ORIGIN to the exact browser origin with no trailing slash.
The login cookie is Secure and HttpOnly. Browser form submissions check
Origin, including login. Keep invitation URLs out of access logs.

For direct HTTPS use `serve-tls` with `RF_TLS_LISTEN` set to a numeric
address and port, `RF_TLS_CERT` set to a leaf-first PEM chain file and
`RF_TLS_KEY` set to a protected, unencrypted PKCS#8 PEM key file. Set
`RF_ORIGIN` to the corresponding HTTPS origin. This mode opens only the
TLS listener. The handshake timeout is five seconds. Restart the service
after replacing the certificate.

[Git Smart HTTP](forge_git_http/README.md) streams clone, fetch and archives.
Push bodies over 4 KiB are staged on private disk before Git receives them. Plan for
simultaneous uploads plus Git quarantine. The default push, clone, fetch and archive
limits are 4 GiB. See [file storage](docs/ci-files.md) for the separate CI and release
limits. A new repository defaults to `main`.
Choose the original default branch when migrating from Forgejo. An empty
project shows commands to transfer branches, history and tags from a local
bare clone. LFS objects, users and discussions require separate migration.
Back up `forge.db`, `repos/` and `blobs/` together with all writers stopped.

## Storage on Linux

The [Linux adapter for Fang #807](https://github.com/hvckfy/Rattle-Fang/issues/807)
owns the private directory for artifacts, caches and release files. Use a
local filesystem with `openat2`, `O_TMPFILE`, hard links and procfs.
Keep runner workspaces outside the service data directory. Static browser
assets stay embedded.

**Before upgrading**, stop all writers and back up the database, repositories
and blobs together. First start migrates numeric blob names to immutable
`object-<id>` names. Rollback requires the matching snapshot. Read the
[upgrade instructions](deploy/server/README.md#blob-storage-on-linux) first.

## Design references

The [repository](docs/design/rattle-forge-repository.html),
[home](docs/design/rattle-forge-home.html) and
[migration survey](docs/design/forgejo-feature-priorities.html)
are standalone prototypes with example data. Open the local HTML files
in a browser. They are separate from the live server and its data.

## Repository MCP

Set `RF_MCP_KEY` to an independent 32-byte random key encoded as 64 hex
characters and restart RattleForge. Use HTTPS at the public endpoint. The
account's **Settings → MCP token** page issues a 24-hour Bearer token for repositories
currently visible to that account. Reissuing the token revokes the previous one. The owner can also
revoke it from the same tab.

Configure an MCP Streamable HTTP client with the URL
`https://<forge-host>/mcp` and an `Authorization: Bearer <token>` header.
Store the token in the client's secret store or environment. The endpoint
uses stateless JSON responses. Choose read-only access or explicitly issue a token
with write access. Existing tokens remain read-only. [MCP tools and limits](docs/mcp.md)
describe project permissions, manual-only operations and the agent handoff.
