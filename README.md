# RattleForge

A small, invite-only Git forge for a private domain. The server uses Rattle,
Fang, SQLite and the system Git executable. It serves HTML in Russian and
uses no browser-side framework.

**Development snapshot.** The application has not been built or run yet.
Use a disposable data directory for the first Linux validation. Do not
point it at existing Forgejo storage.

## What is connected

- A local bootstrap command creates the first administrator. Later accounts
  require a single-use link from **Пользователи**. Account and project
  invitations expire after 24 hours. Sessions last seven days.
- Internal repositories are readable after login. Private repositories are
  visible to the owner and invited members. Project owners grant read or write
  access under **Участники**. Instance administrators have no implicit access
  to private repositories.
- The logo opens the repository directory. The username opens the owner's
  projects. Browse branches, files, recent commits and the root README.
  The preview escapes text and supports headings and fenced code blocks.
  See [Git limits](forge_git/README.md).
- **Частота коммитов** counts author-email matches across visible repositories
  for 84 UTC days on demand. A partial result is labeled when the scan runs
  out of time or a repository exceeds its history or output limit.
- **Доступ к Git** issues one revocable HTTPS token per user and manages
  Ed25519 public keys. [OpenSSH](forge_ssh/README.md) runs separately.
  The SSH clone URL assumes the web hostname, user `git` and port 22.
- **Задачи** and **Доска** share issues, discussion and status. Writers can
  comment, close and reopen issues. Simultaneous moves detect stale forms.
- **Запросы на слияние** compares two branches of one repository. A request
  records both commit IDs. Discussion can refer to a unified diff row.
  Fast-forward merges require the reviewed tips. Open another request if
  either branch changes.
- **Actions** queues a branch tip for a matching external runner. Select
  a branch and label, then open a run to see its attempt, status and log.
  The owner can enroll, pause or revoke project runners and set their slot
  limits in **Раннеры**. Runs start manually. The [runner](runner/README.md)
  needs an operator-provided isolated executor for real workloads. The web
  service never runs the project's build commands.

## First Linux validation

Target x86-64 Linux, glibc 2.34 or later, Git, Bazel 9.3.1 and the Rattle
toolchain. The root module pins Fang, the process fork and Rattle. Keep
Fang's isolated OpenSSL provider for the password implementation. Its build
also needs GCC, make, Perl and GnuPG.

```sh
bazel build //:rattleforge //forge_ssh:rattleforge_ssh
bazel test //forge_access:access_test //forge_work:work_test //forge_git_http:http_test //forge_ssh:ssh_test
bazel test //forge_pull:pull_test //forge_actions:actions_test
python3 tests/smoke.py bazel-bin/rattleforge
```

As a dedicated service user, choose a private database and Git storage
directory. Use a protected configuration source to supply four different
persistent, independently random secrets (for example 32 random bytes
encoded as hex per secret). Keep them across restarts. The web service
expects `RF_SESSION_KEY`, `RF_INVITE_KEY`, `RF_GIT_KEY` and `RF_RUNNER_KEY`. Never pass those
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

The service binds to `127.0.0.1:8080`. Use a TLS reverse proxy that
preserves the browser Origin and the Git Authorization and Git-Protocol
headers. Set RF_ORIGIN to the exact browser origin with no trailing slash.
The login cookie is Secure and HttpOnly. Browser form submissions check
Origin, including login. Keep invitation URLs out of access logs.

The initial Smart HTTP adapter buffers up to 8 MiB per request and per
response. Use SSH for larger transfers. A new repository defaults to `main`.
Choose the original default branch when migrating from Forgejo. An empty
project shows commands to transfer branches, history and tags from a local
bare clone. LFS objects, users and discussions require separate migration.
Back up both `forge.db` and the numbered
bare repositories together with the service stopped.

## Design references

The [repository](docs/design/rattle-forge-repository.html),
[home](docs/design/rattle-forge-home.html) and
[migration survey](docs/design/forgejo-feature-priorities.html)
are standalone prototypes with example data. Open the local HTML files
in a browser. They are separate from the live server and its data.
