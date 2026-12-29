# Install a RattleForge Actions worker

For a trusted Docker, Linux Shell, macOS or Windows job, see the
[native profile guide](../../runner/NATIVE.md). Keep the isolated service
below on a separate slot and identity. The Docker executor is a host-side
driver. Do not mount a daemon socket into the isolated runner image.

Use a dedicated Linux worker host. Run the commands from the repository root
or from the extracted runner archive containing `runner/`, `deploy/runner/`
and `REVISION`. Check the release checksum and source revision before installing.
The [client guide](../../runner/README.md) covers the protocol, a separate
`probe` registration and the contract for external executors.

The package includes the [Linux executor](../../runner/LINUX.md). Review its
configuration and isolation requirements before claiming a job. The included
tool tree contains a static BusyBox shell and basic utilities. It contains
no compiler or project credentials. Use the same HTTPS origin for registration
and polling. Keep the worker token, Git credentials and server keys separate.

## Debian with systemd

On a fresh host, install dependencies, create the service account and install
the files. Use the Debian package of Bubblewrap with unprivileged user
namespaces enabled. The service runs with `NoNewPrivileges=yes`.

```sh
sudo apt-get update
sudo apt-get install --no-install-recommends python3 git ca-certificates bubblewrap busybox-static
sudo groupadd --system rattleforge-runner
sudo useradd --system --gid rattleforge-runner --no-create-home \
  --home-dir /var/lib/rattleforge-runner --shell /usr/sbin/nologin rattleforge-runner
sudo install -d -o rattleforge-runner -g rattleforge-runner -m 0700 /var/lib/rattleforge-runner
sudo install -d -o root -g rattleforge-runner -m 0750 /etc/rattleforge-runner
sudo install -d -o root -g root -m 0755 /opt/rattleforge-runner
sudo install -m 0644 runner/rattleforge_runner.py runner/native_executor.py runner/masking.py runner/transfers.py /opt/rattleforge-runner/
sudo install -m 0755 runner/linux_executor.py /opt/rattleforge-runner/
sudo sh deploy/runner/install-rootfs.sh
sudo install -m 0600 deploy/runner/runner.env.example /etc/rattleforge-runner/runner.env
sudo install -m 0644 deploy/runner/rattleforge-runner.service /etc/systemd/system/
```

Set `RF_ORIGIN` in `/etc/rattleforge-runner/runner.env` to the exact HTTPS
origin without a trailing slash. The example uses `https://forge.example`.
Configure `/etc/rattleforge-runner/executor.json` as described in the
[executor guide](../../runner/LINUX.md). Use a regular file owned by
`root:rattleforge-runner` with mode 0640.

Request a one-time registration code for the intended project, label and
slot count. Use a private terminal within ten minutes.

```sh
sudo -u rattleforge-runner /usr/bin/python3 -I /opt/rattleforge-runner/rattleforge_runner.py \
  --origin https://forge.example --token-file /var/lib/rattleforge-runner/token.json \
  register --name linux-1
```

Give the displayed confirmation code privately to the project owner for
approval within ten minutes of registration. After approval start one slot.

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now rattleforge-runner.service
sudo systemctl status rattleforge-runner.service
```

The service provides a private 256 MiB `/tmp` and limits the control group
to two CPUs, 1 GiB of memory and 128 tasks. Authentication failures stop
polling. Resolve the cause and restart the service. During upgrades,
stop the unit before replacing scripts or the tool tree. Preserve the token
file and configuration. The tool installer refuses to overwrite an existing
tree. Refresh the BusyBox copy when its package receives updates.

## Docker

Build from the same directory with BuildKit. The Dockerfile-specific ignore
file limits the context to the worker programs and the tool installer.
The image uses UID and GID 10001. The example assumes a dedicated host with
those IDs available and no UID remapping. Adjust host ownership to the
runtime mapping if necessary.

```sh
docker build --pull -f deploy/runner/Dockerfile -t rattleforge-runner:local .
sudo install -d -o 10001 -g 10001 -m 0700 /srv/rattleforge-runner/state
docker run --rm -it --log-driver none --read-only --cap-drop ALL \
  --security-opt no-new-privileges=true --ulimit core=0 \
  --mount type=bind,src=/srv/rattleforge-runner/state,dst=/var/lib/rattleforge-runner \
  rattleforge-runner:local --origin https://forge.example \
  --token-file /var/lib/rattleforge-runner/token.json register --name linux-1
```

After owner approval, prepare `/srv/rattleforge-runner/executor.json`
according to the [executor guide](../../runner/LINUX.md). It must appear
inside the container as a regular file owned by root with group 10001 and
mode 0640. Keep it outside the build context. Mount both credentials read-only
while polling.

```sh
docker run --rm --init --name rattleforge-runner --read-only --cap-drop ALL \
  --security-opt no-new-privileges=true --ulimit core=0 \
  --cpus 2 --memory 1g --memory-swap 1g --pids-limit 128 \
  --tmpfs /tmp:rw,nosuid,nodev,size=256m,mode=1777 \
  --mount type=bind,src=/srv/rattleforge-runner/state,dst=/var/lib/rattleforge-runner,readonly \
  --mount type=bind,src=/srv/rattleforge-runner/executor.json,dst=/etc/rattleforge-runner/executor.json,readonly \
  rattleforge-runner:local --origin https://forge.example \
  --token-file /var/lib/rattleforge-runner/token.json \
  run --pipelines --executor /opt/rattleforge-runner/linux_executor.py
```

The bundled executor accepts pipeline jobs, including benchmark reports.
Omit `--pipelines` for a worker dedicated to manual workflow jobs.

Many container security profiles block the namespace or mount operations
Bubblewrap needs. Check the runtime on a disposable worker before enrolling
it for real projects. If nested isolation is unavailable, use the systemd
installation on a suitable host or a trusted external executor. Keep the
container unprivileged, keep security profiles enabled and never mount the
Docker socket.

## External executor and protected inputs

The runner accepts an operator-owned executable at an absolute path. For
Docker, replace the `executor.json` mount with a read-only bind mount of that
executable, for example at `/opt/rattleforge-runner/adapter`. Use the same
path for `--executor`. The executable and its interpreter must work inside
the image with only the job inputs in the environment.

For systemd, install the executable as root with mode 0755. Use
`systemctl edit rattleforge-runner.service` to replace the command.

```ini
[Service]
ExecStart=
ExecStart=/usr/bin/python3 -I /opt/rattleforge-runner/rattleforge_runner.py --origin ${RF_ORIGIN} --token-file /var/lib/rattleforge-runner/token.json run --executor /opt/rattleforge-runner/adapter
```

Both installations request ordinary jobs by default. Append `--allow-secrets`
to the `run` command only after reviewing the executor, trusted revisions
and permitted inputs. Protected jobs disable the project log entirely.
Restart the service after any configuration change.
