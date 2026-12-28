"""One coordinator per RF_DATA directory. No repository code runs here."""
import datetime
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import re
import time
from zoneinfo import ZoneInfo
from planner import check, cron, parse, plan


def git(path,*args):
    return subprocess.check_output(["git","--git-dir",str(path),*args],timeout=10,stderr=subprocess.DEVNULL)


def snapshot(path,db,repo):
    refs={}
    for line in git(path,"for-each-ref","--format=%(refname) %(objectname) %(*objectname)","refs/heads","refs/tags").decode().splitlines():
        key,oid,peeled=line.split(" ")
        refs[key[5:]]=peeled or oid
    prs={str(n):[head,base,merged,oid] for n,head,base,merged,oid in db.execute(
        "SELECT number,head_ref,base_ref,merged,head_oid FROM rf_pulls WHERE repo_id=?",(repo,))}
    return dict(refs=refs,prs=prs)


def files(path,old,oid):
    args=["diff","--name-only", "-z",old,oid] if old else ["ls-tree","-rz","--name-only",oid]
    return git(path,*args).decode(errors="replace").split("\0")[:-1]


def stop(db,pid):
    db.execute("""UPDATE rf_runs SET state='cancelled',lease_until=0 WHERE state IN ('running','queued')
        AND id IN (SELECT run FROM rf_ci_jobs WHERE pipe=?)""",(pid,))
    db.execute("UPDATE rf_ci_pipes SET status='cancelled' WHERE id=?",(pid,))


def create(db,cfg,doc,event,ref,oid,changes=(),pr=0,target="",action="",params=None,covered=False,tag=False,historical=False):
    selected,why=plan(doc,event,ref,changes,target,action,params,covered)
    repo=cfg["repo"]
    if doc.get("cancel_stale",True) and event in ("push","pull_request") and action!="merged":
        for pid, in db.execute("""SELECT id FROM rf_ci_pipes WHERE repo=? AND ref=? AND
             ((event='push' AND (?=0 OR ?=1)) OR (event='pull_request' AND pr=?)) AND status IN ('active','approval')""",(repo,ref,pr,int(doc.get("prefer_pr",True)),pr)).fetchall():
            stop(db,pid)
    if not selected:
        return False
    payload=json.dumps(dict(jobs=selected,inputs=params or {},historical=historical,tag=event=="tag" or tag))
    pid=db.execute("""INSERT INTO rf_ci_pipes(repo,revision,event,ref,oid,pr,plan,status)
        VALUES(?,?,?,?,?,?,?,'active')""",(repo,cfg["revision"],event,ref,oid,pr,payload)).lastrowid
    for name,j in selected.items():
        spec=json.dumps(dict(run=j["run"],historical=historical,tag=event=="tag" or tag,inputs=params or {},
                         cpu=j.get("cpu",180),memory=j.get("memory",512),timeout=j.get("timeout",300)),ensure_ascii=False)
        check(len(json.dumps(spec))<3000,"job payload too large")
        db.execute("INSERT INTO rf_ci_jobs(pipe,name,spec,status) VALUES(?,?,?,?)",
                   (pid,name,spec,"approval" if j["approval"] else "waiting"))
    return True


def advance(db,cfg,doc):
    repo=cfg["repo"]
    for p in db.execute("SELECT * FROM rf_ci_pipes WHERE repo=? AND status IN ('active','approval') ORDER BY id",(repo,)).fetchall():
        pid=p["id"]
        data=json.loads(p["plan"])
        states=dict(db.execute("""SELECT j.name,coalesce(r.status,j.status) FROM rf_ci_jobs j
            LEFT JOIN rf_run_state r ON j.run=r.id WHERE j.pipe=?""",(pid,)))
        active=sum(v in ("queued","running") for v in states.values())
        for name,j in data["jobs"].items():
            if states[name]!="waiting" or active>=doc.get("parallel",4):
                continue
            if any(states[n]!="success" for n in j.get("needs",[])):
                continue
            if "secret" in j and not db.execute("""SELECT 1 FROM rf_targets t JOIN rf_action_inputs s ON t.project=s.repo_id
                WHERE s.repo_id=? AND s.plain IS NULL AND s.id=? AND t.id=? AND t.label=? AND t.paused=0""",
                (repo,j["secret"],j["target"],j["runner"])).fetchone():
                db.execute("UPDATE rf_ci_jobs SET status='failed' WHERE pipe=? AND name=?",(pid,name))
                states[name]="failed"
                continue
            rid=db.execute("""INSERT INTO rf_runs(repo_id,author_id,branch,oid,label,secret_id,target)
                 VALUES(?,?,?,?,?,?,?)""",(repo,cfg["owner"],p["ref"],p["oid"],j["runner"],j.get("secret"),j.get("target"))).lastrowid
            db.execute("UPDATE rf_ci_jobs SET run=? WHERE pipe=? AND name=?",(rid,pid,name))
            states[name]="queued"
            active+=1
        status=("active" if active else "failed" if {"failed","cancelled"}&set(states.values())
                else "approval" if "approval" in states.values() else "success")
        db.execute("UPDATE rf_ci_pipes SET status=? WHERE id=?",(status,pid))
        downstream=doc["triggers"].get("pipeline",{})
        if downstream.get("after")==p["event"] and downstream.get("status","success")==status:
            create(db,cfg,doc,"pipeline",p["ref"],p["oid"],tag=data["tag"],historical=data["historical"])


def events(db,cfg,doc,path,now,current):
    previous=json.loads(cfg["snapshot"])
    refs=current["refs"]
    old=previous["refs"]
    covered=set()
    for n,(head,base,merged,original) in current["prs"].items():
        before=previous["prs"].get(n)
        key="heads/"+head
        oid=refs.get(key,original)
        if merged:
            if not before or not before[2]:
                create(db,cfg,doc,"pull_request",base,refs["heads/"+base],pr=int(n),target=base,action="merged")
            continue
        if key not in refs or "heads/"+base not in refs:
            continue
        if not before or oid!=old.get(key) or before[:2]!=[head,base]:
            changed=files(path,refs["heads/"+base],oid)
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
            continue
        create(db,cfg,doc,"tag" if kind=="tags" else "push",ref,oid,files(path,old.get(key),oid))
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
        db.execute("""UPDATE rf_ci_jobs SET run=NULL,status='waiting' WHERE pipe=? AND
            (status='failed' OR run IN (SELECT id FROM rf_run_state WHERE status IN ('failed','cancelled')))""",(pid,))
        db.execute("UPDATE rf_ci_pipes SET status='active' WHERE id=?",(pid,))
    elif op=="approve":
        check(p["status"]=="approval","not awaiting approval")
        key=("tags/" if json.loads(p["plan"])["tag"] else "heads/")+p["ref"]
        if json.loads(p["plan"])["historical"]:
            git(path,"merge-base","--is-ancestor",p["oid"],current["refs"][key])
        else:
            check(current["refs"].get(key)==p["oid"],"ref moved")
        success={row[0] for row in db.execute("SELECT j.name FROM rf_ci_jobs j JOIN rf_run_state r ON r.id=j.run WHERE j.pipe=? AND r.status='success'",(pid,))}
        for name,j in json.loads(p["plan"])["jobs"].items():
            if set(j.get("needs",[]))<=success:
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
            parse(arg)
            required=",".join(doc.get("required",[]))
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
                advance(db,cfg,doc)
        except Exception as exc:
            print("Pipeline tick failed",repo,type(exc).__name__,file=sys.stderr,flush=True)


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
