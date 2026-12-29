"""Optional, standalone power controller for a dedicated Proxmox QEMU runner.

Run outside the guests as a separate user with a read-only view of forge.db.
Workflows and build agents cannot set an endpoint, VM ID or API token.
"""
import argparse
import contextlib
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import ssl
import stat
import sys
import time
from urllib.parse import quote


def require(ok):
    if not ok:
        raise ValueError("Invalid VM configuration, state or API response")


def private_file(path):
    info = path.lstat()
    require(path.is_absolute() and stat.S_ISREG(info.st_mode) and info.st_size <= 8192
            and info.st_uid in (0, os.geteuid()) and not info.st_mode & 0o077)
    return path.read_text().strip()


def config(path, managed=False):
    cfg = json.loads(private_file(path))
    if managed:
        required = {"host", "runner", "token_file"}
        require(type(cfg) is dict and required <= cfg.keys() <= required | {"port", "ca_file"})
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", cfg["host"]))
        require(type(cfg["runner"]) is int and 0 < cfg["runner"] < 2**63)
        cfg.setdefault("port", 8006)
        require(type(cfg["port"]) is int and 1 <= cfg["port"] <= 65535)
        return cfg
    required = {"host", "node", "vmid", "project", "runner", "label", "token_file"}
    require(type(cfg) is dict and required <= cfg.keys() <= required | {
        "port", "ca_file", "idle_seconds", "startup_seconds"})
    for key in ("host", "node"):
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", cfg[key]))
    require(re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", cfg["label"]))
    for key in ("vmid", "project", "runner"):
        require(type(cfg[key]) is int and 0 < cfg[key] < 2**63)
    for key, default, low, high in (("port", 8006, 1, 65535), ("idle_seconds", 120, 30, 3600),
                                    ("startup_seconds", 600, 60, 3600)):
        cfg.setdefault(key, default)
        require(type(cfg[key]) is int and low <= cfg[key] <= high)
    return cfg


def load_targets(path):
    """Same bounded, operator-controlled inventory as src/power.rt."""
    require(path.is_absolute() and stat.S_ISREG(path.lstat().st_mode))
    with path.open("rb") as stream:
        raw = stream.read(32769)
    require(len(raw) <= 32768)
    targets = {}
    for line in raw.decode("ascii").split("\n"):
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        require(len(fields) == 3 and len(targets) < 256)
        runner, node, vmid = fields
        require(re.fullmatch(r"[1-9][0-9]{0,18}", runner) and int(runner) < 2**63)
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,62}", node) and not node.endswith("-"))
        require(re.fullmatch(r"[1-9][0-9]{2,8}", vmid) and int(vmid) not in targets)
        targets[int(vmid)] = (int(runner), node)
    return targets


def policy(db, base, targets):
    row = db.execute("""SELECT p.node,p.vmid,p.startup,p.idle,p.revision
        FROM rf_runner_power p JOIN rf_authorized_runners r ON r.id=p.runner
        WHERE p.runner=? AND p.enabled=1""", (base["runner"],)).fetchone()
    if not row:
        return None
    node, vmid, startup, idle, revision = row
    if load_targets(targets).get(vmid) != (base["runner"], node):
        return None
    require(60 <= startup <= 3600 and 30 <= idle <= 3600)
    return dict(base, node=node, vmid=vmid, startup_seconds=startup,
                idle_seconds=idle, revision=revision)


class Proxmox:
    def __init__(self, cfg):
        self.host = cfg["host"]
        self.port = cfg["port"]
        self.context = ssl.create_default_context(cafile=cfg.get("ca_file"))
        self.token_file = Path(cfg["token_file"])
        self.node = "/api2/json/nodes/" + cfg["node"]
        self.vm = self.node + "/qemu/" + str(cfg["vmid"]) + "/status/"

    def request(self, method, path):
        token = private_file(self.token_file)
        require(re.fullmatch(r"[A-Za-z0-9._-]+@[A-Za-z0-9._-]+![A-Za-z0-9._-]+=[a-zA-Z0-9_-]+", token))
        client = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=10)
        try:
            client.request(method, path, headers={"Authorization": "PVEAPIToken=" + token})
            response = client.getresponse()
            require(response.status == 200)
            body = response.read(65537)
            require(len(body) <= 65536)
            return json.loads(body)["data"]
        finally:
            client.close()

    def status(self):
        info = self.request("GET", self.vm + "current")
        require(info["status"] in ("running", "stopped"))
        if info["status"] == "stopped":
            return 0
        require(type(info.get("pid")) is int and info["pid"] > 0)
        return info["pid"]

    def power(self, action):
        require(action in ("start", "shutdown"))
        upid = self.request("POST", self.vm + action)
        require(isinstance(upid, str) and upid.startswith("UPID:") and len(upid) < 1024)
        return upid

    def started(self, upid):
        task = self.request("GET", self.node + "/tasks/" + quote(upid, safe="") + "/status")
        if task["status"] == "running":
            return None
        return task["status"] == "stopped" and task.get("exitstatus") == "OK"


def demand(db, cfg):
    """Only turn on a dedicated, enrolled repository runner for planned work.
    Any active lease on it, including a direct job, blocks shutdown.
    """
    if "revision" in cfg:
        return db.execute("""
            SELECT EXISTS(SELECT 1 FROM rf_live_leases WHERE runner_id=:runner),
                   coalesce((SELECT max(q.id)
                     FROM rf_run_state q
                     JOIN rf_targets t ON t.project=q.repo_id AND t.label=q.label
                     LEFT JOIN rf_release_jobs a ON a.run=q.id
                     WHERE t.id=:runner AND t.paused=0 AND q.status='queued'
                       AND (q.target IS NULL OR q.target=:runner)
                       AND (a.run IS NULL OR a.target=:runner)
                       AND NOT EXISTS(SELECT 1 FROM rf_deploy_guard d
                                      WHERE d.run=q.id AND d.until_epoch<=unixepoch())
                       AND (EXISTS(SELECT 1 FROM rf_ci_jobs j WHERE j.run=q.id)
                         OR q.target=:runner OR EXISTS(SELECT 1 FROM rf_standalone_runs m WHERE m.run=q.id))),0)
            """, cfg).fetchone()
    running, queued = db.execute("""
        SELECT EXISTS(SELECT 1 FROM rf_live_leases WHERE runner_id=:runner),
               coalesce((SELECT max(q.id)
                FROM rf_run_state q JOIN rf_ci_jobs j ON j.run=q.id
                JOIN rf_targets t ON t.project=q.repo_id AND t.label=q.label
                WHERE t.id=:runner AND t.scope=:project AND q.repo_id=:project
                  AND q.label=:label AND t.paused=0 AND q.status='queued'
                  AND (q.target IS NULL OR q.target=:runner)),0)
        """, cfg).fetchone()
    return running, queued


def reconcile(db, state, cfg, api, now, current=lambda: True):
    """Persist accepted starts. Never take ownership of an already running VM."""
    running, queued = demand(db, cfg)
    if "upid" in state:
        finished = api.started(state["upid"])
        if finished is None:
            return
        if not finished:
            state.clear()
            state["retry"] = now + 60
            return
        pid = api.status()
        state.clear()
        if pid:
            state.update(pid=pid, activity=now)
        return

    if "pid" not in state:
        if not queued or running or queued <= state.get("blocked", 0) or now < state.get("retry", 0):
            return
        if not api.status() and current() and demand(db, cfg) == (running, queued):
            state["upid"] = api.power("start")
        return

    if running:
        state["activity"] = now
        state.pop("shutdown_for", None)
        return
    if "shutdown_for" in state and api.status() != state["pid"]:
        # Another run can be queued while the previous guest is shutting down.
        # Only suppress the original queue that failed to claim its slot.
        blocked = state["shutdown_for"]
        state.clear()
        if blocked:
            state["blocked"] = blocked
        return
    limit = cfg["startup_seconds"] if queued else cfg["idle_seconds"]
    if now - state["activity"] < limit or now < state.get("retry", 0):
        return
    if api.status() != state["pid"]:
        # Another QEMU instance or an operator intervened. Relinquish this guest.
        state.clear()
        if queued:
            state["blocked"] = queued
        return
    # Refresh the lease after the network round trip, before requesting a clean shutdown.
    if not current() or demand(db, cfg) != (running, queued):
        return
    api.power("shutdown")
    state["shutdown_for"] = queued
    state["retry"] = now + 90


def reconcile_managed(db, state, base, targets, now, client=Proxmox):
    """A missing policy or inventory entry relinquishes the VM without a power action."""
    cfg = policy(db, base, targets)
    if not cfg:
        state.clear()
        return
    guest = [cfg["node"], cfg["vmid"]]
    if state.get("guest") != guest:
        state.clear()
        state.update(guest=guest, session={})
    reconcile(db, state["session"], cfg, client(cfg), now,
              current=lambda: policy(db, base, targets) == cfg)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--targets", type=Path, help="Operator inventory for UI-managed power")
    args = parser.parse_args()
    cfg = config(args.config, args.targets is not None)
    if args.targets:
        key = ["managed", cfg["host"], cfg["port"], cfg["runner"]]
    else:
        api = Proxmox(cfg)
        key = [cfg[k] for k in ("host", "port", "node", "vmid", "project", "runner", "label")]
    os.umask(0o077)
    folder = args.state
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077)
    with (folder / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db_path = (args.data.resolve() / "forge.db").as_uri() + "?mode=ro"
        journal = folder / "state.json"
        state = {}
        if journal.exists():
            record = json.loads(journal.read_text())
            require(record["guest"] == key)
            state = record["state"]
        while True:
            try:
                before = json.dumps(state, sort_keys=True)
                with contextlib.closing(sqlite3.connect(db_path, uri=True)) as db:
                    if args.targets:
                        reconcile_managed(db, state, cfg, args.targets, int(time.time()))
                    else:
                        reconcile(db, state, cfg, api, int(time.time()))
            except (OSError, sqlite3.Error, http.client.HTTPException, LookupError, TypeError, ValueError) as exc:
                print("VM reconciliation deferred", type(exc).__name__, file=sys.stderr, flush=True)
            else:
                if json.dumps(state, sort_keys=True) != before:
                    tmp = folder / "state.new"
                    with tmp.open("w") as out:
                        json.dump({"guest": key, "state": state}, out)
                        out.flush()
                        os.fsync(out.fileno())
                    tmp.replace(journal)
            time.sleep(10)


if __name__ == "__main__":
    main()
