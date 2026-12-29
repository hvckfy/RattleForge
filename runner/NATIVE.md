# Trusted native runners

The default Linux service still uses the [isolated adapter](LINUX.md). Use a
separate registered label and host for trusted jobs that need a compiler,
network service, container image or local cache. A native slot accepts one
exact origin, project and label. It fetches one allowed ref, verifies the
commit ID, then checks out a detached, shallow working tree. A moved ref,
historical run or unknown job option fails before the build script starts.

**Trust boundary.** Shell jobs run as the worker account. They can read that
account's files, including its credentials. Use a disposable VM and a
dedicated account for each trust boundary. Restrict write access to every
allowed ref and to pipeline settings. RattleForge's approval gate for tags
alone does not restrict pushes to those tags. Do not assign arbitrary pull
requests or untrusted scripts to a native worker. Linux Docker uses a local
daemon on a dedicated host. Access to that daemon is highly privileged.
Keep untrusted jobs on separate isolated workers.

## Install

A tag build produces a ZIP for each of Linux x86-64, macOS arm64 and Windows
x86-64. Verify the outer checksum in the release and the inner checksum in
the ZIP. Extract into a directory controlled by the operator. They are
unsigned, standalone command-line tools. Install Git separately and ensure
it trusts the forge's HTTPS certificate. The Linux Docker worker also
requires the Docker CLI and daemon. A manual native workflow run only
produces GitHub Actions artifacts.

Alternatively install Python 3.9+ with `rattleforge_runner.py`,
`native_executor.py`, `windows_job.py`, `masking.py` and `transfers.py` in the same
operator-controlled directory and replace the executable below with
`python3 -I /opt/rattleforge-runner/rattleforge_runner.py`.

Create a private directory for this slot. On Unix use mode 0700, mode 0600
for files and the worker account as owner. Use absolute paths without
symlinks. On Windows use a new local directory owned by the worker account.
Disable inherited grants and limit access to that account, SYSTEM and local
Administrators. The client checks the directory and credential ACLs before
use. Register in an interactive terminal and confirm the displayed code in
runner settings. For a registered slot, retain its existing credential file.

```sh
rattleforge-runner --origin https://forge.example \
  --token-file /var/lib/rf-slot/worker.json register --name builds-1

rattleforge-runner --origin https://forge.example \
  --token-file /var/lib/rf-slot/worker.json \
  run --pipelines --timeout 14400 --profile /var/lib/rf-slot/profile.json
```

PowerShell example after registration, using a local toolchain and a Shell
profile. The working directory and token directory must be separate.

```powershell
.\rattleforge-runner.exe --origin https://forge.example --token-file C:\RF\slot\worker.json run --pipelines --timeout 14400 --profile C:\RF\slot\profile.json
```

Use one process per slot. The existing systemd unit is configured for
Bubblewrap and a small temporary filesystem. For a native slot, replace
the command and configure a dedicated writable work volume and matching
service resource limits. A worker only reloads its profile on startup.

## Operator profile

Create `profile.json` in the private directory. Replace the token placeholder
with a dedicated read-only Git credential for this project. The token is
injected only into the Git fetch environment. No credentials enter the
checkout URL. The host can authenticate to a private registry using a
private Docker config directory provisioned by the operator.

```json
{
  "origin": "https://forge.example",
  "project": "team/project",
  "label": "linux-builder",
  "refs": ["refs/heads/main"],
  "login": "reader",
  "token": "<read-only Git token>",
  "inputs": ["REGION"],
  "executor": "docker",
  "images": ["registry.example/team/builder:1"],
  "docker_config": "/var/lib/rf-slot/docker",
  "work_root": "/var/lib/rf-slot/jobs",
  "volumes": ["CARGO", "TARGET", "BUILDKIT"],
  "network": true,
  "cpu": 57600,
  "cpus": 4,
  "memory": 8192,
  "disk": 65536,
  "timeout": 14400
}
```

- `executor` selects `docker` on Linux or `shell` on Linux, macOS and
  Windows. For Shell, omit `images` and `docker_config`. Linux Shell with
  `network: false` launches the script in a new network namespace using
  `/usr/bin/unshare --user --map-current-user --net`. If user namespaces
  are unavailable the job fails closed. This does not isolate filesystem
  sockets or the worker account. Windows and macOS Shell require
  `network: true`. Set network policy on the VM. Source checkout and
  image pulls still need connectivity from the worker.
- `refs` accepts exact fully qualified branches and tags. Every input
  and secret must be allowlisted by name under `inputs`. The client
  requires `--allow-secrets` to accept protected jobs and suppresses their
  entire output by default. No automatic artifact transfers or volume mounts are
  provided to protected jobs. Keep protected workers separate.
- `images` is an exact allowlist with the default image first. Pin
  registry digests where possible. The operator can set `"pull_policy": "never"`
  to require a preloaded local image for an offline slot. The default,
  `"always"`, pulls the approved image before each job. Docker uses the image's `/bin/sh`,
  the worker UID and GID, a private work-tree mount at `/work`, and the
  configured volumes. No Docker socket, host credentials or privileged
  mode are passed to the container. For building images, configure a
  separate approved BuildKit service rather than sharing a daemon socket.
- The optional `path` string sets a host search path made up of absolute
  entries. Use operator-controlled tool directories. The build receives
  a fresh HOME, temporary directories, `RF_INPUT_*`, `RF_PARAM_*` and
  `RF_VOLUME_*`. MSVC setup can be done in a project build script.
- `work_root` and `docker_config` are optional existing private directories.
  Named volumes require `work_root`. Each volume is a persistent directory
  scoped by forge, project, full ref, label, executor, OS, architecture and
  volume name. The environment variable `RF_VOLUME_CARGO` points to the
  directory on Shell or to `/rf-cache/CARGO` inside Docker. Assign a
  separate work root to each concurrent slot. Apply host quotas and
  retention to persistent directories. Clear the appropriate directory
  while the slot is stopped to invalidate a local volume.
- `cpu` is CPU seconds per process, `cpus` is the CPU count and
  `memory` is MiB. Docker enforces CPU count and memory on the container.
  Linux Shell uses affinity, per-process CPU time and address-space
  limits. For aggregate Linux limits set `"systemd_scope": true` in a
  Shell profile. The script runs via `/usr/bin/systemd-run --user --scope`
  with CPUQuota, MemoryMax, MemorySwapMax=0 and RuntimeMaxSec. Provision
  an active user manager, cgroup v2 and delegated CPU and memory controllers
  on the worker. Missing scope support fails the job. Windows Shell uses a
  Job Object for process-tree cleanup, per-process CPU time, per-process
  and aggregate memory limits and a CPU rate cap. macOS Shell sets
  a per-process CPU time limit. Set aggregate CPU and RAM at the VM level
  on macOS, where the profile's CPU count and memory serve as admission
  limits. CPU count overrides on macOS must match the host profile.
- `disk` in MiB is a periodic, best-effort work-tree size check. Configure
  filesystem quotas for hard bounds on workspaces, transfers, volumes
  and Docker storage. `timeout` in seconds covers checkout and job
  execution and cannot exceed the CLI limit or 86400. Transfer requests
  also have separate network timeouts. Profiles set ceilings, and job
  values may only narrow them.

## Optional masked logs

Leave `masked_logs` absent for the default behavior. A protected job sends
no log bytes. On a dedicated, fully trusted Shell profile only, setting
`"masked_logs": true` together with `--allow-secrets` enables stdout and
stderr forwarding for protected jobs. Also set `RF_ALLOW_MASKED_LOGS=1`
in the server environment and restart the service. Without that opt-in
the server rejects protected log chunks with `masked=1`. Every literal
secret value is replaced before
sending, including overlapping values and values split across reads.
A short tail is held until the stream ends. Cancellation can discard that
tail. Docker and the isolated adapter always suppress protected output.

Literal masking only helps with accidental output. A script can encode or
split a secret, change its case, or send it elsewhere. Only enable logging
if everyone with access to the build log may see such output. Keep masked
logging disabled for deployment credentials unless explicitly required.

## Job examples

In pipeline settings, use the registered label. The first job uses the
operator-approved Docker image and persistent Cargo data. Configure
`windows-build` on a separate worker with a Shell profile.

```yaml
triggers:
  manual: {}
jobs:
  linux:
    runner: linux-builder
    image: registry.example/team/builder:1
    network: true
    timeout: 10800
    cpu: 36000
    cpus: 4
    memory: 8192
    disk: 32768
    run: 'CARGO_HOME="$RF_VOLUME_CARGO" CARGO_TARGET_DIR="$RF_VOLUME_TARGET" cargo build --release'
  windows:
    runner: windows-build
    timeout: 10800
    cpu: 36000
    memory: 8192
    run: 'cargo build --release'
```

Linux and macOS run `/bin/sh -ec`, Windows runs noninteractive Windows
PowerShell. Direct single jobs use `.rattleforge/workflow.sh` or
`.rattleforge/workflow.ps1`. Benchmark-specific policies still require
the isolated executor. A lost lease stops the running process group or
Windows job object, and the Docker worker additionally requests container
removal. After a host crash inspect the daemon and local work directories
before reusing the machine.

## Validation

Run `rattleforge-runner self-test` before registration. This checks the
bundled modules, Git and a short local Shell command without a server,
credentials or network requests. The release matrix runs the same check
on every packaged executable before writing its archive.

Run `python -m unittest discover -s runner -p test_native_executor.py` on
each target OS. It exercises a temporary repository, pinned fetch, real
shell execution, a log above 64 KiB, timeout and policy rejection. On a
disposable Linux Docker host set `RF_TEST_DOCKER=1` for the additional
container integration case. It imports the system shell as a temporary
local image and checks a private volume with container networking disabled.
The test removes its image at the end and needs no registry access.

## Cargo and npm caches

Set a project-relative cache path, for example `target` or `node_modules`.
The runner writes regular files to a ZIP64 archive. Cargo hard links are
copied as independent files only when every link to that inode is present
in the declared cache. Both copies count toward the archive limit. Relative
npm links such as `node_modules/.bin/tool -> ../pkg/tool.js` are restored
after extracting files, only when they point to a regular file in the same
declared cache directory. Windows must permit creating symbolic links to
restore such an archive. Directory links, link chains, links to the checkout,
external hard links and links in ordinary artifacts remain unsupported.

Prefer a persistent `CARGO_HOME` volume for Cargo Git checkouts containing
`.git` metadata and an npm download cache for packages using directory links.
A cache miss or expired object permits a clean build. A malformed archive
fails the job before the build script starts.

## Publishing from a tag

A dedicated, project-scoped Docker worker can accept tag jobs with
`api_scope: release`. Require an approved exact tag in `refs`, set
`"api_scopes": ["release"]` and `"network": true` in its private profile,
and run with `--pipelines`. Use a trusted, digest-pinned image with a CA
bundle that trusts the forge. The release container receives only the
short-lived release grant in `RF_JOB_TOKEN`, plus `RF_API_URL` (ending
in `/api/v1`), `RF_JOB_ID`, `RF_TAG` and `RF_COMMIT`. Send the token as a Bearer
authorization header. It is bound to the active attempt. The worker does
not supply its registration, Git, registry or file service credentials
to the container. Release jobs suppress all build output, use no additional
secrets, and cannot export artifacts, use caches or mount persistent volumes.

For an approved tag job to import successful dependencies, both
`import_artifacts: true` on the workflow job and
`"allow_protected_downloads": true` in its worker profile are required.
The runner requests a separate read-only file grant. Only the declared
dependencies are extracted under `.rf-artifacts/<run-id>/`. This is also
available for a trusted Shell tag job with secrets and `--allow-secrets`.
Review every dependency before enabling imports into a privileged build.

## Docker image builds with remote BuildKit

Give a dedicated Linux Docker profile an online label, install `buildctl`
on the worker host, and add this object to the private profile. Provide
a separate [BuildKit service with mutual TLS](https://github.com/moby/buildkit#expose-buildkit-as-a-tcp-service).
Require client certificates on that service. Place the CA, client certificate
and client key in private, worker-owned regular files with mode 0600. The
server certificate must match the configured host name.

```json
{
  "buildkit": {
    "address": "tcp://builder.example:1234",
    "ca": "/var/lib/rf-slot/tls/ca.pem",
    "cert": "/var/lib/rf-slot/tls/client.pem",
    "key": "/var/lib/rf-slot/tls/client-key.pem",
    "context": "image"
  }
}
```

Every successful Docker script on this profile triggers one image build.
The script prepares a directory directly under the checkout, here
`image/Dockerfile` and its build inputs. Keep the directory small and free
of credentials, links, special files, `.git` and `.rf-artifacts`. The client
uses this directory as its entire context. It writes one OCI archive
`rf-image.tar` under the checkout before the artifact upload. The script must
leave that name unused. Declare `artifacts: [rf-image.tar]` to pass the OCI
archive to another job.

The host invokes BuildKit after removing the job container. Neither daemon
socket nor TLS material is mounted in that container. The registry config
for pulling the Docker job image is excluded from the BuildKit environment.
Use a dedicated remote builder with its own storage retention, network and
resource policy. Local Docker limits do not constrain remote builds. The job
deadline covers the host-side client. Keep deployment secrets and release
grants on a separate worker. This profile rejects offline or protected jobs.
