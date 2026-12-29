"""Real streamed release/runner transfers in the disposable HTTP smoke fixture."""
from hashlib import sha256
from http.client import HTTPConnection
from io import BytesIO
import json
from urllib.parse import urlencode
from zipfile import ZipFile

from smoke import (ADDRESS, ORIGIN, PRIVATE, check, git, project_target, readonly_value,
                   runner_post)


def request(path, token=None, body=None, *, status=200, browser=None, digest=None):
    headers = {"Host": "forge.example", "Connection": "close"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if browser:
        headers.update({"Cookie": browser.cookie, "Origin": ORIGIN})
    if digest:
        headers["X-RF-SHA256"] = digest
    if isinstance(body, dict):
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        body = urlencode(body).encode()
    elif body is not None:
        headers["Content-Type"] = "application/octet-stream"
    client = HTTPConnection(*ADDRESS, timeout=15)
    try:
        client.request("GET" if body is None else "POST", path, body=body, headers=headers)
        response = client.getresponse()
        data = response.read()
    finally:
        client.close()
    check(response.status == status, f"Transfer {path} returned {response.status}, expected {status}")
    if status == 200 and path.partition("?")[0] == "/api/v1/releases":
        check(response.getheader("Cache-Control") == "no-store", "Missing release API cache policy")
    elif status == 200 and body is None:
        check(response.chunked and response.getheader("X-RF-SHA256") == sha256(data).hexdigest(),
              "Missing chunked response or invalid download checksum")
        check(response.getheader("Cache-Control") == "private, no-store", "Missing download cache policy")
    return data


def check_files(owner, member, post_runs, db, root, worker):
    from scheduler import tick
    from housekeeping import collect

    release = readonly_value(owner.request(post_runs, {"op": "key", "event": "release"}))
    automation = readonly_value(owner.request(post_runs, {"op": "key", "event": "automation"}))
    api = "/api/v1/releases"
    files = api + "/files"
    actions = PRIVATE + "/actions"
    releases = PRIVATE + "/releases"
    tip = git(root, "ls-remote", "origin", "refs/heads/main").split()[0].decode()
    git(root, "tag", "-a", "fixture-annotated", "-m", "Existing tag", tip)
    git(root, "push", "origin", "refs/tags/fixture-annotated")
    first = {"op": "create", "tag": "fixture-annotated", "sha": tip, "notes": "Draft files"}
    request(api, automation, first, status=403)
    request(api, release, dict(first, sha="1" * 40), status=409)
    rid = json.loads(request(api, release, first))["id"]
    check("Draft files" in owner.request(releases), "Missing draft")
    check(json.loads(request(api, release))[0] ==
          {"id": rid, "tag": "fixture-annotated", "sha": tip, "state": "draft"}, "Wrong release index")
    request(api, automation, status=403)
    request(api + "?release=0", release, status=400)
    request(api, release, dict(first, state="latest"), status=409)
    text = bytes(range(256)) * 1025 + b"\x00\xff"
    digest = sha256(text).hexdigest()
    first_url = f"{files}?release={rid}&name=linux.bin"
    second_url = f"{files}?release={rid}&name=windows.exe"
    request(first_url, release, text, digest="0" * 64, status=422)
    request(first_url, release, status=404)
    request(first_url, release, text, digest=digest, status=204)
    request(first_url, release, b"duplicate", status=409)
    request(first_url, automation, status=403)
    check(request(first_url, release) == text, "Release bytes changed")
    repo, = db.execute("SELECT repo_id FROM rf_releases WHERE id=?", (rid,)).fetchone()
    request(second_url + f"&repo_id={repo}", body=b"\x00\x01\xff", browser=owner, status=204)
    check(request(second_url, release) == b"\x00\x01\xff", "Second file unavailable")
    check(request(f"{releases}?file={rid}&name=linux.bin", browser=owner) == text, "Browser download")
    request(api, release, {"op": "update", "release": rid, "notes": "Edited draft"})
    request(api, release, {"op": "publish", "release": rid, "state": "prerelease"})
    detail = json.loads(request(f"{api}?release={rid}", release))
    check(detail["state"] == "prerelease" and detail["notes"] == "Edited draft", "Wrong release details")
    check(detail["files"] == [
        {"name": "linux.bin", "size": len(text), "sha256": digest},
        {"name": "windows.exe", "size": 3, "sha256": sha256(bytes([0, 1, 255])).hexdigest()},
    ], "Wrong release file metadata")
    published = owner.request(releases)
    check(all(label in published for label in ("Edited draft", "linux.bin", "windows.exe", digest)),
          "Incomplete published release")
    latest = json.loads(request(api, release, {"op": "create", "branch": "main", "tag": "fixture-latest",
                                              "sha": tip, "state": "latest"}))["id"]
    check(git(root, "ls-remote", "origin", "refs/tags/fixture-latest").split()[0].decode() == tip,
          "Release tag is not pinned to supplied SHA")
    request(api, release, {"op": "publish", "release": rid, "state": "latest"})
    check(db.execute("SELECT state FROM rf_release_flags WHERE release=?", (latest,)).fetchone()[0] == "published",
          "Previous latest still active")

    form = owner.request(releases + "?tab=new")
    check('<option value="existing">' in form and '<option value="draft">' in form, "No existing-tag draft option")
    git(root, "push", "origin", f"{tip}:refs/tags/fixture-browser")
    owner.request(project_target(releases, str(repo)), {"tag": "fixture-browser", "branch": "existing",
                  "notes": "Browser draft", "state": "draft"}, multiline=True, redirect=releases)
    browser_draft = json.loads(request(api, release))[0]
    check(browser_draft["state"] == "draft" and browser_draft["sha"] == tip, "Browser draft lost")
    owner.request(project_target(releases + "?publish=1", str(repo)),
                  {"id": browser_draft["id"], "state": "published"}, redirect=releases)
    check(json.loads(request(api, release))[0]["state"] == "published", "Browser draft not published")

    # The second repository is readable by the member but has no write grants.
    shared, = db.execute("SELECT id FROM rf_repos WHERE name='shared'").fetchone()
    git(root, "push", str(root / "repos" / f"{shared}.git"), f"{tip}:refs/tags/draft")
    shared_runs = project_target("/alice/shared/actions", str(shared))
    shared_key = readonly_value(owner.request(shared_runs, {"op": "key", "event": "release"}))
    shared_draft = {"op": "create", "tag": "draft", "sha": tip,
                    "notes": "Draft for writers only"}
    sid = json.loads(request(api, shared_key, shared_draft))["id"]
    request(f"{files}?release={sid}&name=readme.txt", shared_key, b"draft", status=204)
    request(first_url, shared_key, status=404)
    request(f"{api}?release={rid}", shared_key, status=404)
    check("Draft for writers only" not in member.request("/alice/shared/releases"), "Draft visible to reader")
    shared_asset = f"/alice/shared/releases?file={sid}&name=readme.txt"
    request(shared_asset, browser=member, status=404)
    request(api, shared_key, {"op": "publish", "release": sid, "state": "published"})
    check(request(shared_asset, browser=member) == b"draft", "Published file missing for reader")
    owner.request(shared_runs, {"op": "revoke", "event": "release"}, redirect="/alice/shared/actions?tab=settings")

    # Exercise uploads under live leases and delivery to a declared downstream job.
    config = """triggers: {manual: {}}
jobs:
  build:
    runner: linux
    run: echo
    artifacts: [out]
    cache: {key: cargo, paths: [target]}
  package:
    runner: linux
    run: echo
    needs: [build]
    cache: {key: cargo, paths: [target]}
"""
    owner.request(post_runs, {"op": "apply", "arg": config}, redirect=actions)
    tick(db, root)
    owner.request(post_runs, {"op": "manual", "ref": "main"}, redirect=actions)
    tick(db, root)
    build = runner_post("claim?pipeline=1", 200, worker)
    lease = f"?id={build['id']}&attempt={build['attempt']}"
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("out/program", text)
    bundle = data.getvalue()
    checksum = sha256(bundle).hexdigest()
    upload = "/_runner/blob" + lease
    cache = "&kind=cache&platform=linux-x86_64&key=cargo-f00d"
    old_token = runner_post("job-token" + lease, 200, worker)["token"]
    token = runner_post("job-token" + lease, 200, worker)["token"]
    check(token != old_token, "Transfer token not rotated")
    request(upload + cache, worker, status=403)
    request(upload + cache, old_token, status=403)
    request(upload + "&kind=artifact", token, bundle, digest=checksum, status=204)
    request(upload + cache, token, bundle, digest=checksum, status=204)
    artifact = f"/api/v1/artifacts?run={build['id']}"
    request(artifact, automation, status=404)
    runner_post("finish" + lease + "&success=1", 204, worker)
    tick(db, root)
    check(request(artifact, automation) == bundle, "Wrong artifact")
    check(request(actions + f"/{build['id']}?artifact=1", browser=owner) == bundle, "UI artifact")
    request(upload + cache, token, status=403)
    runner_post("job-token" + lease, 403, worker)
    deploy = runner_post("claim?pipeline=1", 200, worker)
    check(json.loads(deploy["pipeline"])["downloads"] == [build["id"]], "Missing artifact dependency")
    next_lease = f"?id={deploy['id']}&attempt={deploy['attempt']}"
    download = "/_runner/blob" + next_lease
    token = runner_post("job-token" + next_lease, 200, worker)["token"]
    request(download + "&kind=artifact&source=1", token, status=403)
    check(request(download + f"&kind=artifact&source={build['id']}", token) == bundle, "Wrong dependency bytes")
    check(request(download + cache, token) == bundle, "Cache miss")
    check(request(download + cache.replace("f00d", "") + "&prefix=1", token) == bundle, "Fallback miss")
    request(download + cache.replace("linux", "macos"), token, status=404)
    runner_post("finish" + next_lease + "&success=1", 204, worker)
    tick(db, root)
    request(api, release, {"op": "attach", "release": rid, "run": build["id"], "name": "build.zip"})
    with db:
        db.execute("UPDATE rf_files SET expires=0 WHERE repo=?", (repo,))
    collect(db, root)
    request(artifact, automation, status=404)
    check(request(f"{files}?release={rid}&name=build.zip", release) == bundle, "Published artifact expired")
    check(request(first_url, release) == text, "Published release file expired")
    for event in ("automation", "release"):
        owner.request(post_runs, {"op": "revoke", "event": event}, redirect=actions + "?tab=settings")
    request(first_url, release, status=403)
