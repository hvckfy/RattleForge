# RattleForge server pilot

Use the Linux amd64 server archive on a dedicated test host. The commands
below assume a root Bash session in the unpacked directory with
`bin/rattleforge`, `bin/rattleforge_ssh` and `deploy/server/` present. Verify
the release checksum before installation. Choose **Docker** or **systemd**
and give one server exclusive use of its data directory.

## Configuration shared by both installations

Install the OpenSSL command-line tools on the host. Native deployments
need Git 2.43 or later for all merge modes, including replay with an
explicit merge base. Create the configuration once for a fresh installation.

```bash
bash deploy/server/create-env.sh
```

The script fills [server.env.example](server.env.example) with five
independently generated keys, each 32 random bytes encoded as 64 hexadecimal
characters. It creates `/etc/rattleforge/server.env` with mode 0600 and
refuses to overwrite it. Keep a protected backup. Losing `RF_SECRETS_KEY`
prevents decryption of stored Actions secrets. Preserve `RF_SESSION_KEY`,
`RF_INVITE_KEY`, `RF_GIT_KEY` and `RF_RUNNER_KEY` across restarts as well.
Keep this file out of Git, image layers and runner configurations.

Edit `RF_ORIGIN` to match the browser's HTTPS origin exactly, for example
`https://forge.example:8443`. Use a lowercase hostname, omit the default
port 443, and omit any path or trailing slash. The examples initially
listen on the host's loopback interface. To serve a private network,
choose its address in the selected installation below and point private
DNS at it. Keep `RF_DATA=/var/lib/rattleforge` for the supplied mounts and
unit file.

For direct HTTPS, prepare a leaf-first PEM certificate chain matching the
hostname (up to 1 MiB) and an unencrypted PKCS#8 PEM private key (up to 64 KiB). The commands below
assume local source files `/root/chain.pem` and `/root/key.pem`. Replace
those paths as needed. Keep the key and its directory readable only by
root and the service group. The server checks the opened key file and
accepts modes `0400`, `0440`, `0600` and `0640`. Use a dedicated group
when granting group read access. Set the mode on the source before mounting it
read-only.

Create the first administrator only once with the server stopped. Replace
`alice` with a lowercase login. The hidden password prompt accepts a
password of 12 to 1024 bytes without control characters. The bootstrap
password belongs only to that process and stays out of `server.env`.

## Docker

Build from the archive root with Docker BuildKit, or use the corresponding
published server image in place of `rattleforge:pilot`. The image runs as
UID and GID 10002. Use a host where those IDs are dedicated to this service.
The bind mount commands assume Docker without user namespace remapping.

```bash
docker build --platform linux/amd64 -f deploy/server/Dockerfile -t rattleforge:pilot .
install -d -o 10002 -g 10002 -m 0700 /var/lib/rattleforge /var/lib/rattleforge/repos
install -d -o root -g 10002 -m 0750 /etc/rattleforge/tls
install -o root -g 10002 -m 0640 /root/chain.pem /etc/rattleforge/tls/chain.pem
install -o root -g 10002 -m 0640 /root/key.pem /etc/rattleforge/tls/key.pem
```

Bootstrap inside a temporary container. Only the data directory persists.

```bash
docker run --rm -it --network none --cap-drop ALL \
  --env-file /etc/rattleforge/server.env \
  --mount type=bind,src=/var/lib/rattleforge,dst=/var/lib/rattleforge \
  --entrypoint /bin/bash rattleforge:pilot -ec '
    umask 077
    IFS= read -rsp "Initial administrator password > " RF_BOOTSTRAP_PASSWORD
    echo
    export RF_BOOTSTRAP_PASSWORD
    exec /usr/local/bin/rattleforge bootstrap alice'
```

The container listens on its network interface. The host publish address
controls where clients can connect. Replace `127.0.0.1` with the intended
private host address to enable remote access. Restrict access to the
Docker daemon because container configuration includes the service keys.

```bash
docker run -d --name rattleforge --restart unless-stopped \
  --cap-drop ALL --security-opt no-new-privileges=true --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
  --env-file /etc/rattleforge/server.env --env RF_TLS_LISTEN=0.0.0.0:8443 \
  --mount type=bind,src=/var/lib/rattleforge,dst=/var/lib/rattleforge \
  --mount type=bind,src=/etc/rattleforge/tls,dst=/etc/rattleforge/tls,readonly \
  --publish 127.0.0.1:8443:8443 rattleforge:pilot
```

## Linux with systemd

Use a Debian trixie host with Git, CA certificates and systemd. The unit
runs under a dedicated service account and creates `repos/` on startup.
The installer commands also prepare this directory for bootstrap.

```bash
groupadd --system rattleforge
useradd --system --gid rattleforge --home-dir /var/lib/rattleforge \
  --no-create-home --shell /usr/sbin/nologin rattleforge
install -d -o rattleforge -g rattleforge -m 0700 /var/lib/rattleforge /var/lib/rattleforge/repos
install -d -o root -g root -m 0755 /usr/local/bin /usr/local/libexec
install -o root -g root -m 0755 bin/rattleforge /usr/local/bin/rattleforge
install -o root -g root -m 0755 bin/rattleforge_ssh /usr/local/libexec/rattleforge_ssh
install -o root -g root -m 0644 deploy/server/rattleforge.service /etc/systemd/system/rattleforge.service
systemctl daemon-reload
```

For **direct HTTPS**, keep the default `serve-tls` command and install both
TLS files. Set `RF_TLS_LISTEN` in the environment file to the numeric
address and unprivileged port to bind, such as `127.0.0.1:8443` for local
validation or the server's private address for network access.

```bash
install -d -o root -g rattleforge -m 0750 /etc/rattleforge/tls
install -o root -g rattleforge -m 0640 /root/chain.pem /etc/rattleforge/tls/chain.pem
install -o root -g rattleforge -m 0640 /root/key.pem /etc/rattleforge/tls/key.pem
```

For **a local TLS reverse proxy**, skip the TLS files and use
`systemctl edit rattleforge.service` to install this override.

```ini
[Service]
ExecStart=
ExecStart=/usr/local/bin/rattleforge serve
```

The `serve` command binds HTTP to `127.0.0.1:8080`. Keep the proxy on
the same host, forward the browser's `Origin`, Git's `Authorization` and
`Git-Protocol` headers, and set `RF_ORIGIN` to the external HTTPS origin.
Keep request queries containing invitation codes out of proxy logs.
Docker port publishing cannot reach a container's loopback listener.

Run bootstrap as the service user. The system manager reads the root-only
environment file for this temporary unit.

```bash
systemd-run --pty --wait --collect --uid=rattleforge --gid=rattleforge \
  --property=EnvironmentFile=/etc/rattleforge/server.env --property=UMask=0077 \
  /bin/bash -ec '
    IFS= read -rsp "Initial administrator password > " RF_BOOTSTRAP_PASSWORD
    echo
    export RF_BOOTSTRAP_PASSWORD
    exec /usr/local/bin/rattleforge bootstrap alice'
systemctl enable --now rattleforge.service
systemctl status rattleforge.service
```

## Limits and reverse proxy

Both `serve` and `serve-tls` use the HTTP/1 readiness driver in
[Fang 0.3.0](https://github.com/hvckfy/Rattle-Fang/tree/eb3c017963684453df0273cc1ec884357ebb72ba).
Each server opens one listener with **48 concurrent connections**, up to
16 requests per connection and a five-second TLS handshake deadline.
[Live updates](../../docs/web-interface.md#live-updates) can occupy up to
12 of these connections. Git, file transfers and repository browsing use
separate worker pools. Reads of the repository tree, file view and commit
list share four workers with room for 32 queued requests and a 30-second
job deadline. A saturated pool can return HTTP 503.

Browser POSTs to the issue list and issue detail use a separate writer.
One job runs at a time and up to seven can wait. The 30-second job deadline
includes queue time. The server checks the session, write permission and
repository ID after dequeue. A full queue or an expired waiting job returns
HTTP 503 while the connection is still available. After a lost connection,
refresh the issue before resubmitting a change that may have committed.
SQLite still uses its existing journal settings. An exclusive database
lock can delay other requests that need the database.

The [worker probe](../../bench/workers/README.md) can exercise write
overload on a disposable instance. The two issue POST routes share up to
eight Fang completion slots with a 400 KiB response limit each, including
space for an escaped draft. The form body limit is 64 KiB.

Set optional limits in the server environment and restart. Fang Config
reads the eleven listed overrides once at startup. An invalid override
stops startup and reports the variable name. Use positive
decimal integers without unit suffixes. The listener read timeout is 60
seconds. Its write timeout is the larger of the two transfer timeouts.
Individual routes also enforce their own deadlines.

| Variable | Default | Maximum | Applies to |
| --- | ---: | ---: | --- |
| `RF_GIT_MAX_PUSH_BYTES` | 4294967296 | 1 TiB | HTTP push body and Git receive limit |
| `RF_GIT_MAX_DOWNLOAD_BYTES` | 4294967296 | 1 TiB | Clone, fetch or ZIP/tar.gz response |
| `RF_GIT_TIMEOUT_SECONDS` | 1800 | 86400 | Separate request body and Git child deadlines |
| `RF_GIT_MAX_ACTIVE` | 2 | 3 | Discovery, Git HTTP RPC and archive transfers combined |
| `RF_FILE_BYTES` | 8589934592 | 1 TiB | One new release file, artifact or cache entry |
| `RF_FILE_TRANSFERS` | 2 | 64 | Shared disk upload and download slots within the listener limit |
| `RF_FILE_TIMEOUT_SECONDS` | 3600 | 86400 | File transfer deadline, also the resumable upload lifetime |
| `RF_REPO_FILE_QUOTA` | 34359738368 | 1 PiB | Stored files and upload reservations per repository |
| `RF_CACHE_QUOTA` | 8589934592 | 1 PiB | Retained cache bytes per repository |
| `RF_ARTIFACT_DAYS` | 30 | 3650 | Artifact retention |
| `RF_CACHE_DAYS` | 7 | 3650 | Cache retention |

The Git limits above apply to [HTTP transport](../../docs/git-transport.md).
SSH runs separately. Discovery responses, push status and fetch negotiation
requests have independent 8 MiB limits. Large inbound requests need Linux
`O_TMPFILE` support on `$RF_DATA/repos` (mode 0700). Allow space for
simultaneous staged pushes, Git quarantine and the resulting repositories.
Store [CI and release files](../../docs/ci-files.md) on a persistent private
`$RF_DATA/blobs` volume. The scheduler cleans up expired files. Restarting
loses incomplete resumable upload sessions. Lowering `RF_FILE_BYTES` leaves
previously stored files readable. File admission and finalization get up to
30 seconds each. Downloads allow gaps of up to 60 seconds between writes.
A shorter configured lifetime takes precedence.

See [blob storage on Linux](#blob-storage-on-linux) before choosing a volume.

For a local nginx TLS virtual host with `serve`, the following location
uses the default 8 GiB file limit plus 2048 bytes for multipart framing.
Adjust the [request body cap](https://nginx.org/en/docs/http/ngx_http_core_module.html#client_max_body_size)
and [proxy timeouts and buffering](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_request_buffering)
when changing limits. Proxy timeouts measure gaps in I/O.

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header Connection "";
    proxy_set_header Origin $http_origin;
    proxy_set_header Authorization $http_authorization;
    proxy_set_header Git-Protocol $http_git_protocol;
    proxy_request_buffering off;
    proxy_buffering off;
    proxy_cache off;
    gzip off;
    client_max_body_size 8589936640;
    client_body_timeout 60s;
    send_timeout 60s;
    proxy_read_timeout 3700s;
    proxy_send_timeout 3700s;
    access_log off;
}
```

Preserve `Last-Event-ID` for reconnecting browsers and forward range,
validator and `X-RF-*` headers unchanged. A proxy may acknowledge
`Expect: 100-continue` before the application admits the upload. Check
the final response before reporting success.

When startup fails, look for a JSON event named `forge.service.failed` on
standard output. Check service diagnostics, directory ownership and the
numeric limits above before retrying. Keep configuration values private.

## Actions and board automation

Start one scheduler per data directory after the upgraded server has opened
the database. It evaluates pipeline rules and board transitions even when
no runner is connected. Stop the scheduler before replacing the server or
backing up the database. Keep the two versions in sync on each upgrade.
See the [Actions guide](../../docs/actions.md) and
[scheduler reference](../../ci/README.md).

For **systemd**, run these commands from the unpacked server archive. If
`RF_DATA` differs from the default, update both the scheduler unit's
`Environment` and `ReadWritePaths` to match.

```bash
apt-get install -y --no-install-recommends openssh-client git python3 python3-yaml tzdata
install -d -o root -g root -m 0755 /opt/rattleforge-ci
install -o root -g root -m 0644 ci/{scheduler,planner,board,housekeeping,vm_controller}.py /opt/rattleforge-ci/
install -o root -g root -m 0644 deploy/server/rattleforge-actions.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable rattleforge-actions.service
systemctl restart rattleforge-actions.service
```

For **Docker**, reuse the server image and its data mount. The scheduler
does not need the TLS key or the server environment file.

```bash
docker run -d --name rattleforge-actions --restart unless-stopped \
  --network none --cap-drop ALL --security-opt no-new-privileges=true \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
  --mount type=bind,src=/var/lib/rattleforge,dst=/var/lib/rattleforge \
  --entrypoint /usr/bin/python3 rattleforge:pilot -EsB /opt/rattleforge-ci/scheduler.py
```

## Upgrading the server

When opening an older database the server upgrades access schema 3 to 4
in one transaction. Existing HTTPS token digests and SSH key IDs are retained.
Older entries receive names such as `HTTPS #1` and `SSH #1`. No client needs
to replace a working credential. The updated SSH helper reads access schema
versions 2 through 4. Install the matching helper before reopening SSH.
Refresh open settings tabs. Issuance now requires a name and revocation
requires the selected row ID. There is no global Git token revoke action.

When upgrading from alpha.11, the same startup also applies the board and
profile migrations introduced in alpha.13.

1. Save the previous version and verify the new release checksum and revision.
   Pause new work. Stop the scheduler and optional VM controller. Drain active
   jobs, Git writers including SSH and file transfers. Stop the one server
   that owns this data directory. Keep every other writer stopped.
   Save a consistent copy of the complete data directory, the matching server
   configuration, both binaries and the scheduler code. Include SQLite sidecar
   files, `repos/` and `blobs/` in that snapshot. Protect the backup like
   the live data. Test migration on an isolated copy before cutover.
2. Keep the existing keys. Leave `RF_MCP_KEY` unset to disable MCP or supply a
   separate random 64-hex key to enable it. Old account tokens stay read-only.
   If SSH is on a different host, set `RF_SSH_HOST` to its DNS name, without
   a scheme, port or path. The default comes from `RF_ORIGIN`.
3. Install both executables and all five Python files in `ci/` from the same
   package. For Docker, update both the server and scheduler containers to
   the same tag. Keep the current volumes.
4. Start the server first. On first open it migrates issue stages and custom
   board columns and creates tables for profiles, MCP write permissions and
   benchmark reports. Confirm the login page responds, SQLite integrity checks
   pass and existing projects, issues and stage order are intact. Then enable
   Git access and start one scheduler. Resume the optional VM controller
   and runners after checking their configuration. Update runners separately
   before using pipeline reports.
5. If migration fails, keep writes stopped and restore the old data, configuration,
   binaries and scheduler together. Replacing just the executable leaves the new
   database schema in place. Never run bootstrap again during an upgrade.

### Blob storage on Linux

RattleForge 0.1.1 uses [Fang’s Linux file adapter](https://github.com/hvckfy/Rattle-Fang/tree/eb3c017963684453df0273cc1ec884357ebb72ba/packages/fang-files/linux).
Use a private local volume, a canonical absolute `RF_DATA` path and trusted
ancestors. The server creates `blobs/` if missing. The directory must be
owned by the service UID with mode 0700. Use the same UID and volume in
the scheduler. Test `openat2`, `O_TMPFILE`, hard-link publication through
`/proc/self/fd` and file synchronization on the chosen filesystem inside
the actual service or container. Keep external writers and mount changes
out of the storage tree.

At first startup, committed numeric blobs become `object-<id>` with
mode 0400. Migration uses a hard link on the same filesystem and keeps
each ID and checksum. It can resume after interruption. A name collision,
wrong owner, unexpected file kind or inconsistent metadata can stop startup.
Keep the backup and investigate the cause before retrying. Never merge
directories by copying files over an existing store. Confirm a previously
uploaded file downloads with its recorded checksum before restarting the
matching scheduler. Use the saved data snapshot for rollback to 0.1.0.

### Secrets, job leases and rollback

Use the original `RF_SECRETS_KEY`. The Fang 0.3.0 adapter keeps the existing
AES-256-GCM storage layout (12-byte nonce, ciphertext, 16-byte tag) and
authenticated record context. There is no bulk re-encryption. The key
decoder and decrypted records use wiping buffers. Restoring a database
with the wrong key prevents protected jobs from reading their inputs.

The job tables are additive. `rf_attempt_jobs` links the current attempt to
a Fang lease. [Runner claims and renewals](../../docs/actions.md#runner-leases-and-logs)
also update `rf_runs.lease_until` in the same SQLite transaction. Until a
snapshot is restored, the scheduler and an older compatible binary can
still see the current lease in `rf_runs`. Existing valid attempts can finish
or acquire a mapping on their next heartbeat. Opening the database alone
does not extend any lease.

This compatibility only covers job leases. For a full rollback, stop new
work and all writers as in step 1. Restore the complete snapshot with its
keys, server, SSH helper and scheduler as a unit. Never run both server
versions against the same directory or edit queue tables to free slots.
Changes after the snapshot will be lost. Reconcile already published
releases and external deployments before allowing retries. Start one
server, check the restored state, then resume the scheduler and clients.

## Pilot checks and backups

1. Open `/login` at the configured HTTPS origin. Confirm that the certificate
   is trusted, then sign in and create a private test repository.
2. Create a named token in **Settings → HTTPS tokens**. Use it as the HTTPS password to
   push a small commit, clone into a second directory and compare the tips.
   Revoke the token when finished. Check [Git transfer limits](../../forge_git_http/README.md)
   and [asset quotas](../../docs/ci-files.md). Include the private `blobs/` directory
   in every backup alongside `repos/` and `forge.db`.
3. Keep Actions runners on separate hosts. Neither installation starts a
   runner or an SSH daemon. Git over SSH requires a separate OpenSSH setup.
   See `SSH.md` in the archive or `forge_ssh/README.md` in the source tree.
   The helper expects the Unix login `git` and a shell that can run its
   forced command. Plan that account's ownership of the shared data before
   enabling SSH. Keep the web account's default login disabled.
4. Restart the server after replacing the certificate. Recreate a Docker
   container to apply environment changes. Preserve the bind-mounted data.
5. Before an upgrade, stop the server and any Git writers, including SSH.
   Back up the entire `RF_DATA` directory as one unit and retain the matching
   protected configuration separately. Restore both on a separate host
   before testing an upgrade. Never bootstrap over an existing installation.

## Optional VM power

[Runner power settings and the operator inventory](../../docs/runner-power.md)
are independent of the scheduler. The controller runs outside the guest
and requires management network access. The default installation starts
no VM controller. Keep management credentials out of the web service,
workflow files, runner profiles and guest environments.
