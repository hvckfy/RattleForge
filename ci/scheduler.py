"""One coordinator per RF_DATA directory. No repository code runs here."""
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import statistics
import subprocess
import sys
import re
import time
from zoneinfo import ZoneInfo
from planner import check, cron, expand, parse, plan
import board
import housekeeping


def git(path,*args):
    return subprocess.check_output(["git","--git-dir",str(path),*args],timeout=10,stderr=subprocess.DEVNULL)


def snapshot(path,db,repo):
    refs={}
    for line in git(path,"for-each-ref","--format=%(refname) %(objectname) %(*objectname)","refs/heads","refs/tags").decode().splitlines():
        key,oid,peeled=line.split(" ")
        refs[key[5:]]=peeled or oid
    prs={str(n):[head,base,merged,oid] for n,head,base,merged,oid in db.execute(
        "SELECT number,head_ref,base_ref,merged,head_oid FROM rf_pulls WHERE repo_id=? AND closed=0",(repo,))}
    return dict(refs=refs,prs=prs)


def files(path,old,oid):
    args=["diff","--name-only", "-z",old,oid] if old else ["ls-tree","-rz","--name-only",oid]
    return git(path,*args).decode(errors="replace").split("\0")[:-1]


def stop(db,pid):
    db.execute("""UPDATE rf_runs SET state='cancelled',lease_until=0 WHERE (state IN ('running','queued')
        OR (state='success' AND id IN (SELECT run FROM rf_bench_pending)))
        AND id IN (SELECT run FROM rf_ci_jobs WHERE pipe=?)""",(pid,))
    db.execute("UPDATE rf_ci_jobs SET status='cancelled' WHERE pipe=? AND run IS NULL AND status IN ('waiting','approval')", (pid,))
    db.execute("UPDATE rf_ci_pipes SET status='cancelled' WHERE id=?",(pid,))
    db.execute("DELETE FROM rf_bench_pending WHERE run IN (SELECT run FROM rf_ci_jobs WHERE pipe=?)",(pid,))


def record_skip(db,cfg,event,ref,oid,why):
    repo=cfg["repo"]
    if db.execute("SELECT 1 FROM rf_ci_preferences WHERE repo=? AND explain=0",(repo,)).fetchone():
        return
    db.execute("INSERT INTO rf_ci_decisions(repo,revision,event,ref,oid,reason) VALUES(?,?,?,?,?,?)",
               (repo,cfg["revision"],event,ref,oid,"; ".join(why)[:300]))
    db.execute("""DELETE FROM rf_ci_decisions WHERE repo=? AND id NOT IN
        (SELECT id FROM rf_ci_decisions WHERE repo=? ORDER BY id DESC LIMIT 100)""",(repo,repo))


def create(db,cfg,doc,event,ref,oid,changes=(),pr=0,target="",action="",params=None,covered=False,tag=False,historical=False):
    selected,why=plan(doc,event,ref,changes,target,action,params,covered)
    repo=cfg["repo"]
    if "concurrency" not in doc and doc.get("cancel_stale",True) and event in ("push","pull_request") and action!="merged":
        for pid, in db.execute("""SELECT id FROM rf_ci_pipes WHERE repo=? AND ref=? AND
             ((event='push' AND (?=0 OR ?=1)) OR (event='pull_request' AND pr=?)) AND status IN ('active','approval')""",(repo,ref,pr,int(doc.get("prefer_pr",True)),pr)).fetchall():
            stop(db,pid)
    if not selected:
        if event in ("push","pull_request","tag","schedule"):
            record_skip(db,cfg,event,ref,oid,why)
        return False
    concurrency = doc.get("concurrency")
    group = None
    if concurrency:
        group = concurrency["group"]
        if concurrency.get("scope") == "ref":
            group += (":tag:" if event == "tag" or tag else ":branch:") + ref
        if concurrency.get("mode") == "cancel":
            for pid, payload in db.execute("""SELECT id,plan FROM rf_ci_pipes
                    WHERE repo=? AND status IN ('active','approval')""", (repo,)).fetchall():
                if json.loads(payload).get("group") == group:
                    stop(db, pid)
    data = dict(jobs=selected, inputs=params or {}, historical=historical, tag=event=="tag" or tag,
                group=group)
    pid=db.execute("""INSERT INTO rf_ci_pipes(repo,revision,event,ref,oid,pr,plan,status)
        VALUES(?,?,?,?,?,?,?,'active')""",(repo,cfg["revision"],event,ref,oid,pr,json.dumps(data))).lastrowid
    for name,j in selected.items():
        # Bind output values and grants only on dispatch, after successful dependencies.
        db.execute("INSERT INTO rf_ci_jobs(pipe,name,spec,status) VALUES(?,?,?,?)",
                   (pid,name,"","approval" if j["approval"] else "waiting"))
    return True


def read_samples(log,bench,runner):
    ctx = None
    samples = []
    for line in log:
        if not line.strip():
            continue
        check(ctx is None, "context must be last")
        if line.startswith("RF_CONTEXT "):
            check(len(line) <= 1024, "context too large")
            ctx = json.loads(line[11:])
        elif line.startswith("RF_SAMPLE "):
            check(len(line) <= 4096 and len(samples) < bench.get("repeats", 1), "sample limit")
            sample = json.loads(line[10:])
            check(type(sample) is dict and sample.keys() == bench["metrics"].keys(), "metrics")
            for value in sample.values():
                check(type(value) in (float, int) and (value == 0 or 1e-30 <= value <= 1e30), "bad measurement")
            samples.append(sample)
    check(type(ctx) is dict and set(ctx)=={"model","arch","kernel","match","cpus","cpu","memory"},"context")
    for key in ("model","arch","kernel","match"):
        check(type(ctx[key]) is str and 0<len(ctx[key])<=96 and ctx[key].isprintable(),"metadata")
    for key, cap in (("cpus", 65536), ("cpu", 604800), ("memory", 1048576)):
        check(type(ctx[key]) is int and 1 <= ctx[key] <= cap, "capacity")
    check(re.fullmatch("[a-f0-9]{64}",ctx["match"]),"parameters")
    check(len(samples)==bench.get("repeats",1),"missing sample")
    machine=f'#{runner} · {ctx["model"]} · {ctx["arch"]} · {ctx["cpus"]} CPU · {ctx["memory"]} MiB · {ctx["kernel"]}'
    return samples,machine,json.dumps([runner,ctx],sort_keys=True)


def spark(values):
    if len(values)<2:
        return ""
    lo,hi=min(values),max(values)
    return "".join("▁▂▃▄▅▆▇█"[round((v-lo)/(hi-lo)*7)] for v in values) if hi>lo else "▄"*len(values)


def evaluate(db,p,data,bench,states):
    """Finalize the last successful attempt before releasing dependent jobs."""
    job=bench["job"]
    if states.get(job) not in ("success","failed","cancelled"):
        return
    row=db.execute("""SELECT q.id,q.runner_id FROM rf_ci_jobs j JOIN rf_runs q ON q.id=j.run
        JOIN rf_bench_pending b ON b.run=q.id
        WHERE j.pipe=? AND j.name=? AND q.secret_id IS NULL""",(p["id"],job)).fetchone()
    if row is None:
        return
    rid,runner=row
    db.execute("DELETE FROM rf_bench_pending WHERE run=?",(rid,))
    if states[job]!="success":
        return
    base=bench["baseline"]
    previous=None
    values=[]
    try:
        samples,machine,context=read_samples(run_lines(db, rid),bench,runner)
    except (ValueError,TypeError,KeyError,RecursionError,OverflowError):
        samples,machine,context,verdict=[],"","","invalid"
    else:
        # A tag or a historical replay named like a branch must never set its baseline.
        prior=db.execute("""SELECT b.run,b.context,b.samples FROM rf_bench_reports b JOIN rf_runs r ON r.id=b.run
            WHERE b.repo=? AND b.revision=? AND b.job=? AND b.ref=? AND b.run<?
            AND b.event NOT IN ('tag','historical','pull_request') AND r.state='success'
            ORDER BY b.run DESC LIMIT 10""",(p["repo"],p["revision"],job,base,rid)).fetchall()
        verdict="first" if not prior else "different"
        history=[]
        if prior and prior[0][1]==context and json.loads(context)[1]["model"]!="unknown":
            verdict="ok"
            previous=prior[0][0]
            history=[json.loads(s) for _,ctx,s in reversed(prior) if ctx==context]
        for name,rule in bench["metrics"].items():
            medians=[statistics.median(s[name] for s in batch) for batch in history+[samples]]
            now=medians[-1]
            delta=old=""
            worse=False
            if history:
                before=medians[-2]
                old=f"{before:.8g}"
                if before:
                    delta=f"{(now-before)*100/before:+.2f}%"
                elif not now:
                    delta="0%"
                loss=now-before if rule["better"]=="lower" else before-now
                worse=loss>before*rule["tolerance"]/100
                if worse:
                    verdict=bench.get("on_regression","warn")
            values.append((rid,name,rule.get("unit",""),rule["better"],str(rule["tolerance"]),
                           f"{now:.8g}",old,delta,int(worse),spark(medians)))
    event="tag" if data["tag"] else "historical" if data["historical"] else p["event"]
    db.execute("INSERT INTO rf_bench_reports VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (rid,p["repo"],p["revision"],job,p["ref"],p["oid"],event,context,machine,base,previous,
                verdict,json.dumps(samples),len(samples)))
    db.executemany("INSERT INTO rf_bench_values VALUES(?,?,?,?,?,?,?,?,?,?)",values)
    if verdict in ("invalid","fail"):
        db.execute("UPDATE rf_runs SET state='failed' WHERE id=?",(rid,))
        states[job]="failed"


def run_lines(db, rid):
    """Read one attempt incrementally, including markers split across chunks."""
    attempt = db.execute("SELECT attempt FROM rf_runs WHERE id=?", (rid,)).fetchone()[0]
    source = ()
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rf_log_chunks'").fetchone():
        source = db.execute("""SELECT data FROM rf_log_chunks
            WHERE run_id=? AND attempt=? ORDER BY offset""", (rid, attempt))
    line, found = "", False
    for chunk, in source:
        found = True
        parts = chunk.split("\n")
        for piece in parts[:-1]:
            yield (line + piece)[:4097]
            line = ""
        line = (line + parts[-1])[:4097]
    if found:
        if line:
            yield line
    else:
        row = db.execute("""SELECT log FROM rf_run_attempts
            WHERE run_id=? AND attempt=?""", (rid, attempt)).fetchone()
        if row:
            yield from row[0].split("\n")


def output_values(db, rid, declared):
    values = {}
    for line in run_lines(db, rid):
        if line.startswith("RF_OUTPUT "):
            name, sep, value = line[10:].removesuffix("\r").partition("=")
            check(sep and name in declared and name not in values and len(value.encode()) <= 128
                  and value.isprintable(), "invalid output")
            values[name] = value
    check(values.keys() == set(declared), "missing output")
    return values


def job_task(data, name, bench):
    j = data["jobs"][name]
    task = dict(run=j["run"], historical=data["historical"], tag=data["tag"],
                inputs={**data["inputs"], **j.get("params", {})},
                cpu=j.get("cpu", 180), memory=j.get("memory", 512), timeout=j.get("timeout", 300))
    if bench.get("job") == name:
        task["benchmark"] = {"results": bench["results"], "repeats": bench.get("repeats", 1)}
    for key in ("cpus", "disk", "network", "image", "cache", "artifacts", "api_scope"):
        if key in j:
            task[key] = j[key]
    return task


def job_spec(task):
    spec = json.dumps(task, ensure_ascii=False, separators=(",", ":"))
    check(len(json.dumps(spec, ensure_ascii=False).encode()) <= 8192, "job payload too large")
    return spec


def deployment_grants(data):
    """Optional operator grants. Nothing in RF_DATA can authorize a deployment."""
    location = os.environ.get("RF_CI_DEPLOY_GRANTS")
    if not location:
        return {}
    try:
        path = Path(location)
        check(path.is_absolute() and path.resolve(strict=True) == path
              and data.resolve() not in path.parents, "grant location")
        for directory in path.parents:
            meta = directory.stat()
            check(meta.st_uid == 0 and not meta.st_mode & 0o022, "grant directory")
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            meta = os.fstat(stream.fileno())
            check(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_uid == 0
                  and not meta.st_mode & 0o222, "grant permissions")
            raw = stream.read(65537)
        return parse_grants(raw)
    except (OSError, ValueError, RecursionError, RuntimeError):
        print("Invalid RF_CI_DEPLOY_GRANTS. Manual approval required.", file=sys.stderr, flush=True)
        return {}


def parse_grants(raw):
    def unique(pairs):
        result = dict(pairs)
        check(len(result) == len(pairs), "duplicate grant field")
        return result

    check(len(raw) <= 65536, "grant file too large")
    records = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    check(type(records) is list and len(records) <= 128, "grant list")
    grants = {}
    for record in records:
        check(type(record) is dict and type(record.get("expires")) is int, "grant expiry")
        expires = record.pop("expires")
        key = json.dumps(record, sort_keys=True, allow_nan=False)
        check(key not in grants, "duplicate grant")
        grants[key] = expires
    return grants


def pipeline_variables(db, cfg, environment):
    """Mirror the claim-time effective set without reading any values."""
    return db.execute("""SELECT a.id, coalesce(s.name,a.name)
        FROM rf_action_inputs a JOIN rf_repos r ON r.id=a.repo_id AND r.owner_id=? AND r.ready=1
        LEFT JOIN rf_input_scopes s ON s.input=a.id
        WHERE a.repo_id=? AND a.plain IS NOT NULL AND
          ((s.input IS NULL AND a.name NOT LIKE '@%') OR
           (s.owner=r.owner_id AND s.environment IN ('',?) AND a.name='@'||s.environment||':'||s.name))
        ORDER BY a.id""", (cfg["owner"], cfg["repo"], environment)).fetchall()


def authorize_deployment(db, path, cfg, p, data, name):
    job = data["jobs"][name]
    if (job["approval"] != "trusted" or job.get("when","success") != "success"
            or "secret" not in job or p["event"] != "tag" or not data["tag"]
            or data["historical"] or data["inputs"] or p["pr"]
            or p["revision"] != cfg["revision"]):
        return None
    grants = deployment_grants(path.parent.parent)
    if not grants:
        return None
    repo = cfg["repo"]
    ref = "refs/tags/" + p["ref"]
    # Exact comparisons only, including the immutable generations of all
    # inputs. JSON string comparison distinguishes true from 1, 1.0, etc.
    variables = [key for key, _ in pipeline_variables(db, cfg, job["environment"])]
    key = json.dumps(dict(
        repo=repo, owner=cfg["owner"], revision=cfg["revision"],
        policy_sha256=hashlib.sha256(cfg["config"].encode()).hexdigest(),
        ref=ref, oid=p["oid"], job=name, environment=job["environment"],
        target=job["target"], runner=job["runner"], variables=variables,
        secrets=job.get("secrets", [job["secret"]])), sort_keys=True)
    if grants.get(key, 0) <= time.time():
        return None
    if not db.execute("""SELECT 1 FROM rf_targets t JOIN rf_repos r ON r.id=t.project
        WHERE t.id=? AND t.project=? AND t.scope=t.project AND t.label=? AND t.paused=0
        AND r.owner_id=? AND r.ready=1""", (job["target"], repo, job["runner"], cfg["owner"])).fetchone():
        return None
    # Ledger writes and dispatch share BEGIN IMMEDIATE. Retrying a job,
    # recreating a tag or extending the expiry cannot spend the same grant.
    db.execute("""CREATE TABLE IF NOT EXISTS rf_ci_auto_deploy(
        run INTEGER PRIMARY KEY,repo INTEGER NOT NULL REFERENCES rf_repos(id) ON DELETE CASCADE,
        grant_sha256 TEXT NOT NULL UNIQUE,created INTEGER NOT NULL)""")
    digest = hashlib.sha256(key.encode()).hexdigest()
    if db.execute("SELECT 1 FROM rf_ci_auto_deploy WHERE grant_sha256=?", (digest,)).fetchone():
        return None
    try:
        head = git(path, "--no-replace-objects", "rev-parse", "--verify", ref+"^{commit}").strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if head != p["oid"].encode() or grants[key] <= time.time():
        return None
    # The server resolves ordinary inputs at claim. A change after dispatch
    # must invalidate the grant, just as rotating a secret invalidates a run.
    for event, row in (("INSERT", "NEW"), ("DELETE", "OLD"), ("UPDATE", "OLD"), ("UPDATE", "NEW")):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS rf_ci_auto_variable_{event}_{row}
            AFTER {event} ON rf_action_inputs WHEN {row}.plain IS NOT NULL BEGIN
            UPDATE rf_runs SET state='cancelled',lease_until=0
            WHERE repo_id={row}.repo_id AND state IN ('queued','running')
                AND id IN (SELECT run FROM rf_ci_auto_deploy WHERE repo={row}.repo_id);
            END""")
    return digest


def dispatch(db, cfg, p, data, name, bench, states, runs, outputs):
    j = data["jobs"][name]
    repo = cfg["repo"]
    task = job_task(data, name, bench)
    environment = j.get("environment", "")
    variables = pipeline_variables(db, cfg, environment)
    names = {field for _, field in variables}
    check(len(names) == len(variables) <= 16, "conflicting or excessive variables")
    if "api_scope" in j or j.get("import_artifacts"):
        check(p["event"] == "tag" and data["tag"] and not data["historical"]
              and db.execute("""SELECT 1 FROM rf_targets t JOIN rf_repos r ON r.id=t.project
                    WHERE t.id=? AND t.project=? AND t.scope=t.project AND t.label=? AND t.paused=0
                    AND r.owner_id=? AND r.ready=1""", (j["target"], repo, j["runner"], cfg["owner"])).fetchone(),
              "dedicated project runner required")
    if "secret" in j:
        for key in j.get("secrets", [j["secret"]]):
            secret = db.execute("""SELECT coalesce(s.name,a.name) FROM rf_targets t
                JOIN rf_repos r ON r.id=t.project AND r.owner_id=? AND r.ready=1
                JOIN rf_action_inputs a ON a.repo_id=t.project
                LEFT JOIN rf_input_scopes s ON s.input=a.id
                WHERE a.repo_id=? AND a.plain IS NULL AND a.id=?
                  AND t.id=? AND t.label=? AND t.paused=0
                  AND ((s.input IS NULL AND a.name NOT LIKE '@%') OR (s.owner=r.owner_id
                       AND s.environment IN ('',?) AND a.name='@'||s.environment||':'||s.name
                       AND t.scope=t.project))""",
                (cfg["owner"], repo, key, j["target"], j["runner"], environment)).fetchone()
            check(secret and secret[0] not in names, "secret unavailable or conflicting")
            names.add(secret[0])
    if "target" not in j:
        for param, ref in j.get("from", {}).items():
            producer, _, key = ref.rpartition(".")
            check(states[producer] == "success", "producer failed")
            if producer not in outputs:
                outputs[producer] = output_values(db, runs[producer], data["jobs"][producer]["outputs"])
            task["inputs"][param] = outputs[producer][key]
    if "target" not in j or j.get("import_artifacts"):
        downloads = [runs[n] for n in j.get("needs", [])
                     if states[n] == "success" and "artifacts" in data["jobs"][n]]
        check(not j.get("import_artifacts") or downloads, "missing approved artifacts")
        if downloads:
            task["downloads"] = downloads
    spec = job_spec(task)
    rid = db.execute("""INSERT INTO rf_runs(repo_id,author_id,branch,oid,label,secret_id,target)
         VALUES(?,?,?,?,?,?,?)""", (repo, cfg["owner"], p["ref"], p["oid"], j["runner"],
                                    j.get("secret"), j.get("target") if "secret" in j else None)).lastrowid
    # Even "" is explicit: direct jobs have no row and cannot use scoped inputs.
    db.execute("INSERT INTO rf_run_env(run,environment) VALUES(?,?)", (rid, environment))
    if "api_scope" in j:
        db.execute("INSERT INTO rf_release_jobs(run,target) VALUES(?,?)", (rid, j["target"]))
    db.execute("UPDATE rf_ci_jobs SET run=?,spec=? WHERE pipe=? AND name=?", (rid, spec, p["id"], name))
    if len(j.get("secrets", [])) > 1:
        db.executemany("INSERT INTO rf_extra_secrets(run,input) VALUES(?,?)",
                       ((rid, key) for key in j["secrets"][1:]))
    if "downloads" in task:
        db.executemany("INSERT INTO rf_ci_downloads(run,source) VALUES(?,?)",
                       ((rid, source) for source in task["downloads"]))
    if bench.get("job") == name:
        db.execute("INSERT INTO rf_bench_pending(run) VALUES(?)", (rid,))
    return rid


def dependency_state(job, states):
    """A skipped prerequisite cannot accidentally release a success-only job."""
    deps = [states[n] for n in job.get("needs", [])]
    if any(v not in ("success", "failed", "cancelled", "skipped") for v in deps):
        return "waiting"
    if job.get("when") == "always":
        return "ready"
    if job.get("when") == "failure":
        return "ready" if any(v in ("failed", "cancelled") for v in deps) else "skipped"
    return "ready" if all(v == "success" for v in deps) else "skipped"


def job_order(jobs):
    remaining = set(jobs)
    while remaining:
        ready = [n for n in jobs if n in remaining and not remaining.intersection(jobs[n].get("needs", []))]
        check(ready, "dependency cycle")
        remaining.difference_update(ready)
        yield from ready


def pipeline_states(db, pid):
    rows = db.execute("""SELECT j.name,coalesce(r.status,j.status),j.run FROM rf_ci_jobs j
            LEFT JOIN rf_run_state r ON j.run=r.id WHERE j.pipe=?""", (pid,)).fetchall()
    return {n: state for n, state, _ in rows}, {n: rid for n, _, rid in rows}


def advance(db,cfg,doc,path):
    repo = cfg["repo"]
    busy = set()
    pending = db.execute("SELECT id FROM rf_ci_pipes WHERE repo=? AND status IN ('active','approval') ORDER BY id",
                         (repo,)).fetchall()
    for pid, in pending:
        # A follow-up created earlier in this pass can supersede other queued runs.
        p = db.execute("SELECT * FROM rf_ci_pipes WHERE id=? AND status IN ('active','approval')", (pid,)).fetchone()
        if p is None:
            continue
        data = json.loads(p["plan"])
        group = data.get("group")
        if group and group in busy:
            continue
        states, runs = pipeline_states(db, pid)
        bench = doc.get("benchmarks", {})
        if bench:
            evaluate(db, p, data, bench, states)
        active = sum(v in ("queued", "running") for v in states.values())
        outputs = {}
        for name in job_order(data["jobs"]):
            if states[name] not in ("waiting", "approval"):
                continue
            decision = dependency_state(data["jobs"][name], states)
            if decision == "waiting":
                continue
            if decision == "ready":
                if active >= doc.get("parallel", 4):
                    continue
                grant = None
                if states[name] == "approval":
                    grant = authorize_deployment(db, path, cfg, p, data, name)
                    if grant is None:
                        continue
                try:
                    rid = dispatch(db, cfg, p, data, name, bench, states, runs, outputs)
                except ValueError:
                    decision = "failed"
                else:
                    if grant:
                        db.execute("""INSERT INTO rf_ci_auto_deploy(run,repo,grant_sha256,created)
                            VALUES(?,?,?,?)""", (rid, repo, grant, int(time.time())))
                    states[name] = "queued"
                    active += 1
                    continue
            db.execute("UPDATE rf_ci_jobs SET status=? WHERE pipe=? AND name=?", (decision, pid, name))
            states[name] = decision
        status = ("active" if active else "approval" if "approval" in states.values()
                  else "failed" if {"failed", "cancelled"} & set(states.values()) else "success")
        db.execute("UPDATE rf_ci_pipes SET status=? WHERE id=?", (status, pid))
        if group and status in ("active", "approval"):
            busy.add(group)
        downstream = doc["triggers"].get("pipeline", {})
        if downstream.get("after") == p["event"] and downstream.get("status", "success") == status:
            create(db,cfg,doc,"pipeline",p["ref"],p["oid"],tag=data["tag"],historical=data["historical"])


def events(db,cfg,doc,path,now,current):
    previous=json.loads(cfg["snapshot"])
    refs=current["refs"]
    old=previous["refs"]
    covered=set()
    # Enumerating every file after the first push of a large repository can
    # dominate the entire scheduler pass. Only path filters need this list.
    jobs = expand(doc)[0]
    def changed_paths(event, previous, tip):
        rule = doc["triggers"].get(event)
        if rule is not None and rule.get("enabled", True) and ("paths" in rule or any(
                "paths" in j and event in j.get("on", [event]) for j in jobs.values())):
            return files(path, previous, tip)
        return ()
    for n,(head,base,merged,original) in current["prs"].items():
        before=previous["prs"].get(n)
        key="heads/"+head
        oid=refs.get(key,original)
        if merged:
            if (not before or not before[2]) and "heads/"+base in refs:
                create(db,cfg,doc,"pull_request",base,refs["heads/"+base],pr=int(n),target=base,action="merged")
            continue
        if key not in refs or "heads/"+base not in refs:
            continue
        if not before or oid!=old.get(key) or before[:2]!=[head,base]:
            changed=changed_paths("pull_request", refs["heads/"+base], oid)
            if create(db,cfg,doc,"pull_request",head,oid,changed,int(n),base,"updated" if before else "opened"):
                covered.add(head)
    for key in old.keys()-refs.keys():
        if key.startswith("heads/") and doc.get("cancel_stale",True):
            for pid, in db.execute("SELECT id FROM rf_ci_pipes WHERE repo=? AND ref=? AND event IN ('push','pull_request') AND status IN ('active','approval')",(cfg["repo"],key[6:])).fetchall():
                stop(db,pid)
    for key,oid in refs.items():
        if oid==old.get(key):
            continue
        kind,ref=key.split("/",1)
        if ref in covered and kind=="heads" and doc.get("prefer_pr",True):
            record_skip(db,cfg,"push",ref,oid,["covered by PR"])
            continue
        event = "tag" if kind == "tags" else "push"
        create(db,cfg,doc,event,ref,oid,changed_paths(event, old.get(key), oid))
    rule=doc["triggers"].get("schedule")
    minute=int(now.timestamp())//60
    current["minute"]=minute
    if rule and minute!=previous.get("minute") and cron(rule["cron"],now.astimezone(ZoneInfo(rule.get("timezone","UTC")))):
        ref=rule.get("branch","main")
        if "heads/"+ref in refs:
            create(db,cfg,doc,"schedule",ref,refs["heads/"+ref])
    if previous!=current:
        db.execute("UPDATE rf_ci SET snapshot=? WHERE repo=?",(json.dumps(current),cfg["repo"]))


def control(db,cfg,doc,op,arg,current,path):
    repo=cfg["repo"]
    if op in ("manual","api","webhook","simulate"):
        obj=json.loads(arg)
        ref=obj["ref"]
        if isinstance(obj.get("inputs"),str):
            obj["inputs"]=json.loads(obj["inputs"] or "{}")
        if isinstance(obj.get("files"),str):
            obj["files"]=[v.strip() for v in obj["files"].split(",") if v.strip()]
        if not obj.get("sha"):
            obj.pop("sha",None)
        if op=="simulate":
            selected,why=plan(doc,obj["event"],ref,obj.get("files",[]),obj.get("target",""),obj.get("action",""),obj.get("inputs"),obj.get("open_pr",False))
            return " → ".join(selected)+" | "+"; ".join(why)
        oid=current["refs"]["heads/"+ref]
        historical=False
        if obj.get("sha",oid)!=oid:
            check(op=="manual" and re.fullmatch("[a-f0-9]{"+str(len(oid))+"}",obj["sha"]),"branch moved")
            git(path,"merge-base","--is-ancestor",obj["sha"],oid)
            oid=obj["sha"]
            historical=True
        check(create(db,cfg,doc,op,ref,oid,params=obj.get("inputs"),historical=historical),"rule skipped")
        return "Queued"
    pid=int(arg)
    p=db.execute("SELECT * FROM rf_ci_pipes WHERE id=? AND repo=? AND revision=?",(pid,repo,cfg["revision"])).fetchone()
    check(p,"pipeline not found")
    if op=="cancel":
        check(p["status"] in ("active","approval"),"not active")
        stop(db,pid)
    elif op=="retry":
        check(p["status"]=="failed","not failed")
        data = json.loads(p["plan"])
        if data.get("group"):
            for payload, in db.execute("""SELECT plan FROM rf_ci_pipes
                WHERE repo=? AND status IN ('active','approval')""", (repo,)):
                check(json.loads(payload).get("group") != data["group"], "group busy")
        states, _ = pipeline_states(db, pid)
        reset = set()
        for name in job_order(data["jobs"]):
            job = data["jobs"][name]
            if states[name] in ("failed", "cancelled") or reset.intersection(job.get("needs", [])):
                reset.add(name)
                status = "approval" if job["approval"] else "waiting"
                db.execute("UPDATE rf_ci_jobs SET run=NULL,status=? WHERE pipe=? AND name=?",
                           (status, pid, name))
        db.execute("UPDATE rf_ci_pipes SET status='active' WHERE id=?",(pid,))
    elif op=="approve":
        check(p["status"]=="approval","not awaiting approval")
        key=("tags/" if json.loads(p["plan"])["tag"] else "heads/")+p["ref"]
        if json.loads(p["plan"])["historical"]:
            git(path,"merge-base","--is-ancestor",p["oid"],current["refs"][key])
        else:
            check(current["refs"].get(key)==p["oid"],"ref moved")
        states, _ = pipeline_states(db, pid)
        for name,j in json.loads(p["plan"])["jobs"].items():
            if dependency_state(j, states) == "ready":
                db.execute("UPDATE rf_ci_jobs SET status='waiting' WHERE pipe=? AND name=? AND status='approval'",(pid,name))
        db.execute("UPDATE rf_ci_pipes SET status='active' WHERE id=?",(pid,))
    else:
        raise ValueError("unknown operation")
    return "OK"


def request(db,data,r):
    repo,owner,op,arg=(r[k] for k in ("repo","owner","op","arg"))
    path=data/"repos"/f"{repo}.git"
    check(db.execute("SELECT 1 FROM rf_repos WHERE id=? AND owner_id=? AND ready=1",(repo,owner)).fetchone(),"owner changed")
    current=snapshot(path,db,repo)
    if op in ("apply","import","disable"):
        if op=="import":
            oid=current["refs"]["heads/"+arg.strip()]
            arg=git(path,"show",oid+":.rattleforge/ci.yml").decode()
        if op=="disable":
            arg=""
        required=""
        if arg:
            templates={}
            for scope in ("server",str(owner)):
                folder=data/"ci-templates"/scope
                for file in folder.glob("*.yml"):
                    templates[scope+"/"+file.stem]=parse(file.read_text())
            doc=parse(arg,templates)
            arg=json.dumps(doc,ensure_ascii=False,indent=2)
            if len(arg.encode()) > 16384:
                arg=json.dumps(doc,ensure_ascii=False,separators=(",", ":"))
            parse(arg)
            required=",".join(expand(doc)[1])
        for pid, in db.execute("SELECT id FROM rf_ci_pipes WHERE repo=? AND status IN ('active','approval')",(repo,)).fetchall():
            stop(db,pid)
        db.execute("""INSERT INTO rf_ci(repo,owner,config,revision,required,snapshot) VALUES(?,?,?,1,?,?)
            ON CONFLICT(repo) DO UPDATE SET config=excluded.config,required=excluded.required,
            snapshot=excluded.snapshot,revision=revision+1""",(repo,owner,arg,required,json.dumps(current)))
        return "Saved" if arg else "Disabled"
    cfg=db.execute("SELECT * FROM rf_ci WHERE repo=?",(repo,)).fetchone()
    check(cfg and cfg["config"],"configure Actions first")
    return control(db,cfg,parse(cfg["config"]),op,arg,current,path)


def tick(db,data):
    for r in db.execute("SELECT * FROM rf_ci_requests ORDER BY id LIMIT 32").fetchall():
        with db:
            db.execute("DELETE FROM rf_ci_requests WHERE id=?",(r["id"],))
            db.execute("SAVEPOINT request")
            try:
                msg=request(db,data,r)
            except Exception as exc:
                db.execute("ROLLBACK TO request")
                msg="Rejected: "+(str(exc)[:160] if type(exc) is ValueError else type(exc).__name__)
            db.execute("RELEASE request")
            db.execute("""INSERT INTO rf_ci(repo,owner,config,revision,message)
                SELECT id,owner_id,'',0,? FROM rf_repos WHERE id=? AND owner_id=?
                ON CONFLICT(repo) DO UPDATE SET message=excluded.message""",(msg,r["repo"],r["owner"]))
    for cfg in db.execute("SELECT * FROM rf_ci WHERE config<>''").fetchall():
        repo=cfg["repo"]
        path=data/"repos"/f"{repo}.git"
        try:
            doc=parse(cfg["config"])
            current=snapshot(path,db,repo)
            with db:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("SELECT 1 FROM rf_ci WHERE repo=? AND owner=? AND revision=?",(repo,cfg["owner"],cfg["revision"])).fetchone():
                    continue
                events(db,cfg,doc,path,datetime.datetime.now(datetime.timezone.utc),current)
                advance(db,cfg,doc,path)
        except Exception as exc:
            print("Pipeline tick failed",repo,type(exc).__name__,file=sys.stderr,flush=True)
    board.tick(db,data,git)
    try:
        housekeeping.collect(db, data)
    except (OSError, sqlite3.Error) as exc:
        print("Storage cleanup deferred", type(exc).__name__, file=sys.stderr, flush=True)


def main():
    data=Path(os.environ["RF_DATA"])
    lock=(data/"actions.lock").open("a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    db=sqlite3.connect((data/"forge.db").as_uri()+"?mode=rw",uri=True)
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    while True:
        try:
            tick(db,data)
        except sqlite3.Error as exc:
            print(type(exc).__name__,file=sys.stderr,flush=True)
        time.sleep(5)


if __name__=="__main__":
    main()
