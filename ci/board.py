"""Project workflow transitions. No user-defined scripts or YAML run here."""
import json
import sqlite3
import subprocess
import sys


def _check(db, link, oid):
    """Newest applicable pipeline as a whole, or a more recent direct run."""
    repo, branch = link["repo"], link["branch"]
    pipe = db.execute("""
        SELECT p.id,p.status,p.plan,coalesce((SELECT max(run) FROM rf_ci_jobs WHERE pipe=p.id),0) last_run
        FROM rf_ci_pipes p JOIN rf_ci c ON c.repo=p.repo AND c.revision=p.revision
        WHERE p.repo=? AND p.ref=? AND p.oid=? AND p.id>? AND (p.pr=0 OR ?=0 OR p.pr=?)
        AND p.event<>'tag' AND c.config<>'' ORDER BY p.id DESC LIMIT 1
        """, (repo, branch, oid, link["pipe_floor"], link["pr"], link["pr"])).fetchone()
    if pipe:
        plan = json.loads(pipe["plan"])
        if plan.get("historical") or plan.get("tag"):
            pipe = None
    run = db.execute("""
        SELECT r.id,r.status FROM rf_run_state r
        WHERE r.repo_id=? AND r.branch=? AND r.oid=? AND r.id>?
        AND NOT EXISTS (SELECT 1 FROM rf_ci_jobs j WHERE j.run=r.id)
        ORDER BY r.id DESC LIMIT 1
        """, (repo, branch, oid, link["run_floor"])).fetchone()
    if pipe and (not run or pipe["last_run"] >= run["id"] or not pipe["last_run"]):
        key, state = f'p{pipe["id"]}', pipe["status"]
        if run:
            link["run_floor"] = run["id"]
    elif run:
        key, state = f'r{run["id"]}', run["status"]
        if pipe:
            link["pipe_floor"] = pipe["id"]
    else:
        return "", ""
    event = {"active":"ci_started", "running":"ci_started", "success":"ci_success",
             "failed":"ci_failed"}.get(state, "")
    return key + ":" + state, event


def _advance(db, link, refs, rules, closed):
    repo, number, branch, pr = (link[k] for k in ("repo", "issue", "branch", "pr"))
    oid = link["oid"] if refs is None else refs.get(branch, "")
    pending = []
    finished = 0
    marker = link["marker"]
    if pr:
        pull = db.execute("""SELECT head_ref,merged,closed FROM rf_pulls
            WHERE repo_id=? AND number=?""", (repo, pr)).fetchone()
        if not pull or pull["head_ref"] != branch:
            finished = 1
        elif pull["merged"] or pull["closed"]:
            # Always prefer the terminal PR event, even after branch deletion.
            pending.append("pr_merged" if pull["merged"] else "pr_closed")
            finished = 1
        elif link["linked"]:
            pending.append("pr_opened")
    if not finished and not oid:
        # A future branch with the same name must not inherit the link.
        finished = 1 if not pr else 0
    if not finished and oid:
        if oid != link["oid"]:
            pending.append("push")
        if any(event.startswith("ci_") for event, source in rules):
            # Do not replay a passing result when a ref is reset to a previous SHA.
            if oid != link["oid"] and marker:
                old_key = marker.split(":")[0]
                floor = "run_floor" if old_key.startswith("r") else "pipe_floor"
                link[floor] = max(link[floor], int(old_key[1:]))
            marker, event = _check(db, link, oid)
            if marker != link["marker"] and event:
                # A short run can both start and finish between two polls.
                if event != "ci_started" and (
                        marker.split(":")[0] != link["marker"].split(":")[0] or
                        link["marker"].endswith((":queued", ":approval"))):
                    pending.append("ci_started")
                pending.append(event)
    if link["linked"] == 2:
        # An owner enabled automation on previously linked issues.
        pending.clear()
    stage, reason = link["stage"], link["last_event"]
    for event in pending:
        # Exact source wins. A wildcard can never reopen a closed issue.
        target = rules.get((event, stage))
        if not target and stage not in closed:
            target = rules.get((event, "any"))
        if target and target != stage:
            stage, reason = target, event
    if stage != link["stage"]:
        db.execute("UPDATE rf_issue_state SET stage=? WHERE repo_id=? AND number=?", (stage, repo, number))
        db.execute("UPDATE rf_issues SET version=version+1 WHERE repo_id=? AND number=?", (repo, number))
    if pending or link["linked"] or finished or marker != link["marker"] or oid != link["oid"]:
        db.execute("""UPDATE rf_board_links SET oid=?,linked=0,finished=?,marker=?,last_event=?,
            run_floor=?,pipe_floor=? WHERE repo=? AND issue=?""",
            (oid, finished, marker, reason, link["run_floor"], link["pipe_floor"], repo, number))


def tick(db, data, git):
    # The scheduler can start before the server migrates a v2 database.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rf_board_links'").fetchone():
        return
    repos = db.execute("""SELECT b.repo, max(b.event IN ('push','ci_started','ci_success','ci_failed'))
        FROM rf_board_rules b JOIN rf_repos r ON r.id=b.repo WHERE r.ready=1 AND EXISTS
        (SELECT 1 FROM rf_board_links l WHERE l.repo=b.repo AND l.finished=0) GROUP BY b.repo""").fetchall()
    for repo, needs_refs in repos:
        try:
            path = data/"repos"/f"{repo}.git"
            # PR-only rules never launch Git. Otherwise one ref scan per repo
            # outside the write transaction, regardless of issue count.
            refs = None
            if needs_refs:
                lines = git(path,"for-each-ref","--format=%(refname) %(objectname)","refs/heads").splitlines()
                refs = {ref[11:].decode(errors="surrogateescape"):oid.decode("ascii")
                        for ref,oid in (line.split(b" ",1) for line in lines)}
            with db:
                db.execute("BEGIN IMMEDIATE")
                rules = {(event, source):dest for event,source,dest in db.execute(
                    "SELECT event,source,destination FROM rf_board_rules WHERE repo=?", (repo,))}
                if not rules or (refs is None and any(not e.startswith("pr_") for e,_ in rules)):
                    continue
                closed = {k for k, in db.execute("SELECT key FROM rf_board_stages WHERE repo=? AND closed=1",(repo,))}
                links = db.execute("""SELECT l.*,i.stage FROM rf_board_links l
                    JOIN rf_issue_state i ON i.repo_id=l.repo AND i.number=l.issue
                    JOIN rf_repos r ON r.id=l.repo AND r.ready=1 WHERE l.repo=? AND l.finished=0""",(repo,)).fetchall()
                for link in links:
                    _advance(db, dict(link), refs, rules, closed)
        except (sqlite3.Error, OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
            print("Board tick failed",repo,type(exc).__name__,file=sys.stderr,flush=True)
