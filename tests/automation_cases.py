"""Automation integration cases run against the disposable smoke instance."""
from http.client import HTTPConnection
import json
import secrets
from urllib.parse import urlencode

from smoke import (ADDRESS, PRIVATE, check, git, project_generation, project_target,
                   readonly_value, runner_post)


def check_automation(owner, post_runs, db, root, worker):
    from scheduler import tick

    def issue(kind):
        return readonly_value(owner.request(post_runs, {"op": "key", "event": kind}))

    key = issue("automation")

    def call(path, form=None, status=200, token=key):
        headers = {"Host": "forge.example", "Connection": "close"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        client = HTTPConnection(*ADDRESS, timeout=15)
        try:
            client.request("GET" if form is None else "POST", "/api/v1/" + path,
                           body=None if form is None else urlencode(form), headers=headers)
            response = client.getresponse()
            raw = response.read()
        finally:
            client.close()
        check(response.status == status, f"Automation {path} returned {response.status}, expected {status}")
        if status >= 400:
            return
        check(response.getheader("Cache-Control") == "no-store", "Missing API cache policy")
        if path.startswith("runs/log?"):
            return raw, int(response.getheader("X-Next-Offset"))
        if status == 204:
            check(not raw, "Unexpected automation body")
            return
        return json.loads(raw)

    call("repository", status=403, token=None)
    call("repository", status=403, token=worker)
    call("repository", status=403, token=issue("api"))
    owner.request(post_runs, {"op": "revoke", "event": "api"}, redirect=PRIVATE + "/actions?tab=settings")
    project = call("repository")
    check(project["name"] == "Demo.v1" and project["private"] and project["owner"] == "alice",
          "Wrong project grant")
    head = next(b["sha"] for b in call("branches") if b["name"] == project["default_branch"])
    git(root, "tag", "-a", "api-check", "-m", "API fixture", head)
    git(root, "push", "origin", "refs/tags/api-check")
    ref = git(root, "rev-parse", "refs/tags/api-check").decode()
    check({"name": "api-check", "sha": ref} in call("tags"), "Expected the full annotated tag ID")
    git(root, "push", "origin", ":refs/tags/api-check")
    check(call("runners") == [], "Server-wide runner must not appear in repository access")
    check(call("runs?id=1")["status"] == "success", "Missing individual run")
    check(all("log" not in row for row in call("runs")), "Log payload leaked into run list")
    call("runs?id=1&id=2", status=400)
    call("runs?id=2147483647", status=404)
    call("runs", {"branch": "main", "label": "linux", "sha": "1" * 40}, 409)
    run = call("runs", {"branch": "main", "label": "linux", "sha": head}, 201)
    check(run["sha"] == head, "Run revision changed")
    call(f"runs/cancel?id={run['id']}", {}, 204)
    check(call(f"runs?id={run['id']}")["status"] == "cancelled", "Run not cancelled")

    post_runners = project_target(PRIVATE + "/runners", project_generation(owner))
    invite = owner.request(post_runners, {"action": "invite", "label": "api-test", "slots": "2"})
    pair = runner_post("register", 200, body={"name": "fixture", "code": readonly_value(invite)})
    pending, = call("runners")
    check(pending["pending"] and pending["slots"] == 2, "Wrong enrollment details")
    rid = pending["id"]
    call(f"runners/resume?id={rid}", {}, 404)
    owner.request(post_runners, {"action": "approve", "id": rid, "confirmation": pair["confirmation"]},
                  redirect=PRIVATE + "/runners")
    call(f"runners/pause?id={rid}", {}, 204)
    check(call("runners")[0]["paused"], "Runner not paused")
    call(f"runners/resume?id={rid}", {}, 204)
    check(not call("runners")[0]["paused"], "Runner not resumed")
    owner.request(post_runners, {"action": "revoke", "id": rid}, redirect=PRIVATE + "/runners")
    owner.request(post_runners, {"action": "secret", "name": "CHECK_SECRET", "value": secrets.token_hex(18)},
                  redirect=PRIVATE + "/runners")
    hidden, = db.execute("SELECT id FROM rf_action_inputs WHERE repo_id=? AND name='CHECK_SECRET'",
                         (project["id"],)).fetchone()
    call(f"variables/delete?id={hidden}", {}, 404)
    call("variables", {"name": "CHECK_REGION", "value": 'east "test" станция'}, 204)
    variables = call("variables")
    check(all(v["name"] != "CHECK_SECRET" for v in variables), "Secret exposed to automation")
    item = next(v for v in variables if v["name"] == "CHECK_REGION")
    check(item["value"] == 'east "test" станция', "Variable encoding changed")
    call(f"variables/delete?id={item['id']}", {}, 204)
    owner.request(post_runners, {"action": "delete", "id": hidden}, redirect=PRIVATE + "/runners")

    call("pipelines/retry?id=2147483647", {}, 409)
    call("pipelines", {"ref": "main", "sha": head}, 202)
    tick(db, root)
    pipeline = call("pipelines")[0]
    pid = pipeline["id"]
    check(pipeline["status"] == "active" and pipeline["sha"] == head, "Missing manual pipeline")
    job = runner_post("claim?pipeline=1", 200, worker)
    check(call(f"pipelines?id={pid}")[0]["run"] == job["id"], "Missing pipeline/run link")
    lease = f"?id={job['id']}&attempt={job['attempt']}"
    part = ("Сборка!\n" * 450).encode()
    for i in range(13):
        runner_post(f"log{lease}&offset={len(part) * i}", 204, worker, part)
    runner_post(f"finish{lease}&success=0", 204, worker)
    first, cursor = call("runs/log" + lease)
    second, end = call(f"runs/log{lease}&offset={cursor}")
    check(first == part * 8 and cursor == len(first) and second == part * 5 and end == len(part) * 13,
          "Log paging must preserve UTF-8 bytes beyond 64 KiB")
    check(call(f"runs/log{lease}&offset={end}") == (b"", end), "Unexpected page after end of log")
    preview = owner.request(PRIVATE + f"/actions/{job['id']}?log={job['attempt']}&offset={cursor}")
    check(preview.encode() == second, "UI log paging disagrees with API")
    tick(db, root)
    call(f"pipelines/retry?id={pid}", {}, 202)
    tick(db, root)
    check(call(f"pipelines?id={pid}")[0]["run"] != job["id"], "Failed job was not retried")
    call(f"pipelines/cancel?id={pid}", {}, 202)
    tick(db, root)
    check(call("pipelines")[0]["status"] == "cancelled", "Pipeline not cancelled")

    other_id, = db.execute("SELECT id FROM rf_repos WHERE name='shared'").fetchone()
    other_runs = project_target("/alice/shared/actions", str(other_id))
    other_key = readonly_value(owner.request(other_runs, {"op": "key", "event": "automation"}))
    check(call("repository", token=other_key)["name"] == "shared", "Project boundary")
    call("runs?id=1", status=404, token=other_key)
    call("runs/log" + lease, status=404, token=other_key)
    call(f"pipelines?id={pid}", status=404, token=other_key)
    owner.request(other_runs, {"op": "revoke", "event": "automation"}, redirect="/alice/shared/actions?tab=settings")

    replacement = issue("automation")
    call("repository", status=403)
    owner.request(post_runs, {"op": "revoke", "event": "automation"}, redirect=PRIVATE + "/actions?tab=settings")
    call("repository", status=403, token=replacement)
