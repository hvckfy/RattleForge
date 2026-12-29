# Start a runner VM on demand

Leave the feature off for always-on machines. A separate Linux controller can
start a dedicated Proxmox QEMU VM when an eligible job enters the queue.
The forge, scheduler and controller must run outside that VM. No bootstrap
CI runner is required. Install the guest runner as an automatic service.

## In the runner list

Register and confirm the runner. Note its numeric ID. After the operator
assigns an allowed VM to this ID, a small gear appears beside that runner.
The repository owner, personal runner owner or server administrator can
edit the corresponding registration. Power management starts disabled.
The operator inventory only enables the UI. The controller must also be running.

1. Open the gear and select **Start on demand**.
2. Select the permitted guest. Set the maximum wait for a queued job to
   start (60–3600 seconds) and the idle period before shutdown (30–3600 seconds).
   Allow time for boot, network setup and agent startup.
3. Save. The YAML tab edits exactly the same six settings.

```yaml
provider: proxmox
enabled: true
node: pve2
vmid: 120
startup_seconds: 600
idle_seconds: 120
```

This is a flat configuration for one runner. Use one scalar per key,
with optional quotes and line comments. Unknown and duplicate keys fail.
Hosts and credentials belong exclusively to the controller. A stale page
cannot overwrite a newer revision. Disable automatic power and save before
switching to another guest. **Disabling automation leaves the VM running.**
Let the controller observe the change before reassigning the VM.

## Operator setup

Use one controller instance and a unique label per guest. Reusing the same
label across eligible registrations may start multiple guests for one job.
A project registration gives the narrowest control over who can wake a VM.
A personal or server registration accepts work from its usual set of
eligible projects, including opted-in private projects in the server pool.

Create an operator-owned, read-only inventory at
`/etc/rattleforge/vm-targets`. Set `RF_VM_TARGETS` to that absolute path
on the web server and restart the web service. Mount the same file read-only
for a container deployment. Both services reread the inventory at runtime.

```text
# runner-id  node   vmid
9            pve2   120
12           pve2   121
```

Use at most 256 records, 32 KiB and one cluster. Each VM ID (100–999999999)
can occur only once. Node names use ASCII letters, digits and internal
hyphens, up to 63 characters. An absent, invalid or empty inventory hides
the controls. Only use VMs dedicated to CI.

For runner 9 create `/etc/rf-vm/9.json` on the controller host.

```json
{
  "host": "pve.example",
  "runner": 9,
  "token_file": "/etc/rf-vm/9.token",
  "ca_file": "/etc/rf-vm/cluster-ca.pem"
}
```

Use the [controller token and CA instructions](../ci/README.md#optional-proxmox-power-controller).
Port 8006 is the default. Keep the token and JSON readable only by the
controller account. It needs read-only access to the live SQLite database
and its WAL and shared memory files, including after recreation. Restrict
directory traversal and file ACLs to that account. Do not expose the
database directory to jobs. Keep the private state directory durable.
Check database access as the controller account before enabling automation.

The optional [systemd template](../deploy/server/rattleforge-vm@.service)
assumes the service account `rattleforge-vm` and the paths above. Install
it in `/etc/systemd/system`, reload systemd and enable just the required
instance, e.g. `systemctl enable --now rattleforge-vm@9.service`. Alternatively,
run this command under that account.

```sh
python3 -EsB /opt/rattleforge-ci/vm_controller.py \
  --config /etc/rf-vm/9.json --targets /etc/rattleforge/vm-targets \
  --data /var/lib/rattleforge --state /var/lib/rattleforge-vm/9
```

The previous [static, project-only configuration](../ci/README.md#optional-proxmox-power-controller)
continues to work without `--targets`. Stop that instance before enabling
the UI-managed one. Never run both for the same guest.

## What happens after a push

Every ten seconds the controller checks queued work against the runner's
label, scope, pause state, deployment grant expiry and explicit job target.
A direct run can also request startup. An active lease blocks shutdown.
After success, failure or cancellation, the guest can shut down once idle.
The controller checks for a live lease again immediately before requesting
graceful shutdown. Keep guest ACPI shutdown enabled.

A manually started VM is left alone. The controller persists its own start
task and QEMU process ID. A changed PID, removed assignment or revoked
registration prevents further shutdown of that session. An unreadable
inventory, API outage or invalid response defers reconciliation. If a VM
boots but never claims its job, the startup timeout permits shutdown and
the controller waits for a new job ID before trying again. Monitor service
logs and VM state. A failed shutdown, an interruption while recording a
start or a manual change can require operator intervention. No forced
power-off is issued.
