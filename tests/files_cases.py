"""Real streamed release/runner transfers in the disposable HTTP smoke fixture."""
from contextlib import ExitStack, closing
from hashlib import sha256
from http.client import HTTPConnection
from io import BytesIO
import json
import os
import socket
import sqlite3
import stat
import time
from urllib.parse import urlencode
from zipfile import ZipFile

from smoke import (ADDRESS, ORIGIN, PRIVATE, check, git, project_target, readonly_value,
                   runner_post)


def request(path, token=None, body=None, *, status=200, browser=None, digest=None, fields=None, follow=True):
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
    headers.update(fields or {})
    client = HTTPConnection(*ADDRESS, timeout=15)
    try:
        client.request("GET" if body is None else "POST", path, body=body, headers=headers)
        response = client.getresponse()
        data = response.read()
    finally:
        client.close()
    if response.status == 303 and browser and follow and body is None:
        location = response.getheader("Location")
        check(location.startswith("/") and not location.startswith("//"), "Nonlocal file redirect")
        return request(location, browser=browser, status=status, follow=False)
    check(response.status == status, f"Transfer {path} returned {response.status}, expected {status}")
    if status == 200 and path.partition("?")[0] in ("/api/v1/releases", "/api/v1/releases/uploads"):
        check(response.getheader("Cache-Control") == "no-store", "Missing release API cache policy")
    elif status == 200 and body is None:
        check(response.getheader("Content-Length") == str(len(data)) and
              response.getheader("X-RF-SHA256") == sha256(data).hexdigest(),
              "Missing fixed length or invalid download checksum")
        check(response.getheader("Cache-Control") == "private, no-store, no-transform", "Missing download cache policy")
    return data


def ranges(path, token, body, browser=None):
    """The same representation must back validators, resumed bytes and HEAD."""
    checksum = sha256(body).hexdigest()
    tag = f'"{checksum}"'

    def read(status, *, method="GET", **fields):
        headers = {"Host": "forge.example", "Connection": "close", **fields}
        if browser:
            headers["Cookie"] = browser.cookie
        else:
            headers["Authorization"] = "Bearer " + token
        client = HTTPConnection(*ADDRESS, timeout=15)
        try:
            client.request(method, path, headers=headers)
            response = client.getresponse()
            data = response.read()
        finally:
            client.close()
        check(response.status == status, f"Range {path} returned {response.status}, expected {status}")
        check(response.getheader("X-RF-SHA256") == checksum and response.getheader("ETag") == tag,
              "Whole-object validators changed")
        check(response.getheader("Accept-Ranges") == "bytes", "Missing range advertisement")
        if status in (200, 206):
            length = len(body) if method == "HEAD" else len(data)
            check(response.getheader("Content-Length") == str(length), "Wrong representation length")
        if status == 416:
            check(response.getheader("Content-Range") == f"bytes */{len(body)}", "Missing available length")
        if status == 206:
            start = len(body) - len(data)
            check(response.getheader("Content-Range") == f"bytes {start}-{len(body)-1}/{len(body)}",
                  "Wrong returned byte interval")
        return data

    check(read(200, method="HEAD", Range="bytes=1-") == b"", "HEAD sent bytes")
    check(read(416, Range=f"bytes={len(body)}-") == b"", "Invalid range returned a body")
    check(read(304, **{"If-None-Match": tag}) == b"", "Validator missed")
    if body:
        check(read(206, Range="bytes=-1") == body[-1:], "Invalid suffix")
        start = len(body) // 2
        fields = {"Range": f"bytes={start}-", "If-Range": tag}
        check(sha256(body[:start] + read(206, **fields)).hexdigest() == checksum, "Resumed file differs")
        fields["If-Range"] = '"old-version"'
        check(read(200, **fields) == body, "Stale validator must restart from zero")


def transfer_checks(files, rid, release, automation, db, root):
    path = f"{files}?release={rid}&name=parts.dat"
    payload = bytes(range(251)) * 259
    checksum = sha256(payload).hexdigest()
    start = b'--rf\r\nContent-Disposition: form-data; name="file"; filename="ignored"\r\n\r\n'
    end = b"\r\n--rf--\r\n"
    fields = {"Content-Type": "multipart/form-data; boundary=rf", "X-RF-File-Bytes": str(len(payload))}
    request(path, release, start + payload + end[:-2], fields=fields, status=400)
    request(path, release, start + payload + end, fields=fields, digest="f" * 64, status=422)
    request(path, release, start + payload + end, fields=fields, digest=checksum, status=204)
    check(request(path, release) == payload, "Multipart framing became part of the object")
    empty = f"{files}?release={rid}&name=empty"
    request(empty, release, b"", digest=sha256(b"").hexdigest(), status=204)
    ranges(empty, release, b"")

    partial = f"{files}?release={rid}&name=split.bin"
    status_url = partial.replace("/files?", "/uploads?")
    split = 16385
    prefix = {"Content-Range": f"bytes 0-{split-1}/{len(payload)}"}
    suffix = {"Content-Range": f"bytes {split}-{len(payload)-1}/{len(payload)}"}
    request(partial, release, payload[:split], fields=prefix, status=400)
    request(partial, release, payload[split:], fields=suffix, digest=checksum, status=409)
    request(partial, release, payload[:split], fields=prefix, digest=checksum, status=204)
    file_id, = db.execute("SELECT id FROM rf_files WHERE kind='asset' AND key='split.bin' AND digest IS NULL").fetchone()
    blobs = root / "blobs"
    destination = blobs / f"object-{file_id}"
    check(not (blobs / str(file_id)).exists() and not destination.exists(), "Named partial upload")
    request(partial, release, status=404)
    request(status_url, automation, status=403)
    check(json.loads(request(status_url, release)) == {
        "offset": split, "size": len(payload), "sha256": checksum
    }, "Wrong resumable state")
    request(partial, release, payload[:split], fields=prefix, digest=checksum, status=409)
    request(partial, release, payload[split:], fields=suffix, digest="f" * 64, status=409)
    request(partial, release, payload[split:], fields=suffix, digest=checksum, status=204)
    request(status_url, release, status=404)
    result = destination.stat()
    check(stat.S_IMODE(result.st_mode) == 0o400 and result.st_nlink == 1, "Invalid published file mode")
    held = root / "pinned-blobs"
    blobs.rename(held)
    blobs.mkdir(mode=0o700)
    try:
        check(request(partial, release) == payload, "Resumed file or pinned root differs")
    finally:
        blobs.rmdir()
        held.rename(blobs)
    broken = partial.replace("split.bin", "corrupt.bin")
    request(broken, release, payload[:split], fields=prefix, digest=checksum, status=204)
    request(broken, release, payload[split:-1] + b"\xff", fields=suffix, digest=checksum, status=422)
    request(broken, release, status=404)

    def start_upload(stack, name, key, status, size=6):
        sock = stack.enter_context(socket.create_connection(ADDRESS, timeout=10))
        reader = stack.enter_context(sock.makefile("rb"))
        uri = f"{files}?release={rid}&name={name}"
        sock.sendall((f"POST {uri} HTTP/1.1\r\nHost: forge.example\r\n"
                      f"Authorization: Bearer {key}\r\nExpect: 100-continue\r\n"
                      f"Content-Length: {size}\r\nConnection: close\r\n\r\n").encode())
        check(reader.readline().split()[1] == str(status).encode(), "Incorrect pre-body admission")
        if status == 100:
            check(reader.readline() == b"\r\n", "Invalid interim response")
        return sock, reader

    with ExitStack() as stack:
        start_upload(stack, "forbidden", automation, 403)
        start_upload(stack, "oversize", release, 413, 2**40 + 1)
        first, final = start_upload(stack, "expect.bin", release, 100)
        second, _ = start_upload(stack, "aborted.bin", release, 100)
        second.sendall(b"ab")
        start_upload(stack, "busy.bin", release, 503)
        request("/api/v1/releases", release)
        first.sendall(b"a")
        first.sendall(b"bcdef")
        check(final.readline().split()[1] == b"204", "Missing final status or repeated 100 Continue")
    # Disconnect cleanup is asynchronous. Do not retry a rejected write.
    for _ in range(100):
        if not db.execute("SELECT id FROM rf_files WHERE digest IS NULL").fetchone():
            break
        time.sleep(0.02)
    else:
        raise AssertionError("Abandoned transfer still holds quota")
    request(f"{files}?release={rid}&name=aborted.bin", release, status=404)
    check(request(f"{files}?release={rid}&name=expect.bin", release) == b"abcdef", "Upload slot not returned")


def large_files(files, rid, release, root, server_pid):
    """Opt-in disposable Linux smoke. Needs sha256sum and over 11 GiB of free space."""
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    import shutil
    import subprocess

    check(shutil.disk_usage(root).free > 11 * 1024**3, "Large file smoke needs 11 GiB free")
    source = root / "sparse-source.bin"

    def rss_kib():
        status = Path(f"/proc/{server_pid}/status").read_text()
        return int(next(line.split()[1] for line in status.splitlines() if line.startswith("VmRSS:")))

    def transfer(index, upload):
        url = f"{files}?release={rid}&name=sample-{mib}-{index}.bin"
        headers = {"Host": "forge.example", "Connection": "close", "Authorization": "Bearer " + release}
        client = HTTPConnection(*ADDRESS, timeout=60, blocksize=256 * 1024)
        try:
            if upload:
                headers.update({"Content-Length": str(size), "X-RF-SHA256": digest})
                with source.open("rb") as stream:
                    client.request("POST", url, body=stream, headers=headers)
                reply = client.getresponse()
                check(reply.status == 204 and not reply.read(), f"Large upload returned {reply.status}")
            else:
                client.request("GET", url, headers=headers)
                reply = client.getresponse()
                check(reply.status == 200 and reply.getheader("Content-Length") == str(size),
                      "Wrong large object length")
                measured = sha256()
                while block := reply.read(256 * 1024):
                    measured.update(block)
                check(measured.hexdigest() == reply.getheader("X-RF-SHA256") == digest, "Large file differs")
        finally:
            client.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        for mib in (100, 5120):
            size = mib * 1024**2
            with source.open("wb") as stream:
                stream.seek(size - 5)
                stream.write(b"\x00tail")
            digest = subprocess.check_output(["sha256sum", source], text=True, timeout=300).split()[0]
            for upload in (True, False):
                baseline = peak = rss_kib()
                start = time.monotonic()
                pair = [pool.submit(transfer, index, upload) for index in range(2)]
                while not all(job.done() for job in pair):
                    peak = max(peak, rss_kib())
                    time.sleep(0.02)
                for job in pair:
                    job.result()
                print(json.dumps({"transfer": "upload" if upload else "download",
                                  "clients": 2, "bytes_each": size, "server_idle_kib": baseline,
                                  "server_peak_kib": peak, "seconds": time.monotonic() - start}), flush=True)


def check_files(owner, member, post_runs, db, root, worker, server_pid):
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
    ranges(first_url, release, text)
    ranges(f"{releases}/files?file={rid}&name=linux.bin", None, text, browser=owner)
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
    transfer_checks(files, rid, release, automation, db, root)
    if os.getenv("RF_SMOKE_LARGE_FILES") == "1":
        large_files(files, rid, release, root, server_pid)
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
    request(shared_asset.replace("releases?", "releases/files?"), browser=member, status=404)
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
    runner_post("job-token" + lease + "&readonly=1", 403, worker)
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
    ranges(artifact, automation, bundle)
    check(request(artifact, automation) == bundle, "Wrong artifact")
    check(request(actions + f"/{build['id']}?artifact=1", browser=owner) == bundle, "UI artifact")
    request(upload + cache, token, status=403)
    runner_post("job-token" + lease, 403, worker)
    deploy = runner_post("claim?pipeline=1", 200, worker)
    check(json.loads(deploy["pipeline"])["downloads"] == [build["id"]], "Missing artifact dependency")
    next_lease = f"?id={deploy['id']}&attempt={deploy['attempt']}"
    download = "/_runner/blob" + next_lease
    runner_post("job-token" + next_lease + "&readonly=1", 403, worker)
    token = runner_post("job-token" + next_lease, 200, worker)["token"]
    request(download + "&kind=artifact&source=1", token, status=403)
    check(request(download + f"&kind=artifact&source={build['id']}", token) == bundle, "Wrong dependency bytes")
    ranges(download + cache, token, bundle)
    check(request(download + cache, token) == bundle, "Cache miss")
    check(request(download + cache.replace("f00d", "") + "&prefix=1", token) == bundle, "Fallback miss")
    request(download + cache.replace("linux", "macos"), token, status=404)
    runner_post("finish" + next_lease + "&success=1", 204, worker)
    tick(db, root)
    request(api, release, {"op": "attach", "release": rid, "run": build["id"], "name": "build.zip"})
    # A tag pipeline grants its approved publisher one release and one input
    # artifact. The unrelated manual build has the same SHA, deliberately.
    post_runners = project_target(PRIVATE + "/runners", str(repo))
    code = readonly_value(owner.request(post_runners, {"action": "invite", "label": "publisher", "slots": "1"}))
    pair = runner_post("register", 200, body={"name": "publish-test", "code": code})
    target, = db.execute("SELECT id FROM rf_runners WHERE repo_id=? AND name='publish-test'", (repo,)).fetchone()
    owner.request(post_runners, {"action": "approve", "id": target, "confirmation": pair["confirmation"]},
                  redirect=PRIVATE + "/runners")
    publisher = pair["token"]
    config = """triggers: {tag: {pattern: 'v*'}}
environments: [prod]
protected_tags: ['v*']
jobs:
  package: {runner: linux, run: build, artifacts: [out]}
  publish:
    needs: [package]
    runner: publisher
    on: [tag]
    environment: prod
    approval: required
    api_scope: release
    import_artifacts: true
    target: %d
    run: "sh publish.sh"
""" % target
    owner.request(post_runs, {"op": "apply", "arg": config}, redirect=actions)
    tick(db, root)
    check("Saved" in owner.request(actions), "Tag pipeline rejected")
    tag = "v1.0.0-test"
    git(root, "push", "origin", f"{tip}:refs/tags/{tag}")
    tick(db, root)
    pipe, state = db.execute("SELECT id,status FROM rf_ci_pipes WHERE repo=? AND event='tag' AND ref=?",
                             (repo, tag)).fetchone()
    if state == "approval":
        owner.request(post_runs, {"op": "approve", "arg": pipe}, redirect=actions)
        tick(db, root)
    package = runner_post("claim?pipeline=1", 200, worker)
    pkg_lease = f"?id={package['id']}&attempt={package['attempt']}"
    runner_post("api-token" + pkg_lease + "&scope=release", 403, worker)
    pkg_token = runner_post("job-token" + pkg_lease, 200, worker)["token"]
    request("/_runner/blob" + pkg_lease + "&kind=artifact", pkg_token, bundle, digest=checksum, status=204)
    runner_post("finish" + pkg_lease + "&success=1", 204, worker)
    tick(db, root)
    runner_post("claim?pipeline=1&api=1", 204, publisher)
    owner.request(post_runs, {"op": "approve", "arg": pipe}, redirect=actions)
    tick(db, root)
    runner_post("claim?pipeline=1", 204, publisher)
    pub = runner_post("claim?pipeline=1&api=1", 200, publisher)
    pub_lease = f"?id={pub['id']}&attempt={pub['attempt']}"
    runner_post("job-token" + pub_lease, 403, publisher)
    read = runner_post("job-token" + pub_lease + "&readonly=1", 200, publisher)["token"]
    dl = "/_runner/blob" + pub_lease + "&kind=artifact"
    request(dl, read, bundle, status=403)
    request(dl + f"&source={build['id']}", read, status=403)
    check(request(dl + f"&source={package['id']}", read) == bundle, "Protected input missing")
    issue = "api-token" + pub_lease + "&scope=release"
    previous = runner_post(issue, 200, publisher)["token"]
    key = runner_post(issue, 200, publisher)["token"]
    request(api, previous, status=403)
    request(api, read, status=403)
    check(json.loads(request(api, key)) == [], "Unrelated releases visible to publisher")
    request(f"{api}?release={rid}", key, status=404)
    request(first_url, key, status=403)
    request(f"{files}?release={rid}&name=extra.bin", key, text, status=403)
    request(api, key, {"op": "publish", "release": rid, "state": "draft"}, status=403)
    request(api, key, {"op": "update", "release": rid, "notes": "other"}, status=403)
    request(api, key, first, status=403)
    create = {"op": "create", "tag": tag, "sha": tip}
    request(api, key, dict(create, sha="a" * 40), status=403)
    request(api, key, dict(create, branch="main"), status=403)
    create_id = json.loads(request(api, key, create))["id"]
    request(api, key, {"op": "update", "release": create_id, "notes": "CI draft"})
    asset = f"{files}?release={create_id}&name=build.bin"
    # A Git client can remove the tag while its pipeline remains live.
    # Neither a metadata write nor a streamed upload may commit at that point.
    git(root, "push", "origin", f":refs/tags/{tag}")
    request(api, key, {"op": "update", "release": create_id, "notes": "stale"}, status=409)
    request(asset, key, text, digest=digest, status=409)
    git(root, "push", "origin", f"{tip}:refs/tags/{tag}")
    current = json.loads(request(f"{api}?release={create_id}", release))
    check(current["notes"] == "CI draft" and not current["files"], "Stale publisher committed data")
    request(asset, key, text, digest=digest, status=204)
    check(request(asset, key) == text, "Publisher upload differs")
    action = {"op": "attach", "release": create_id, "name": "out.zip", "run": package["id"]}
    request(api, key, dict(action, run=build["id"]), status=403)
    request(api, key, dict(action, release=rid), status=403)
    request(api, key, action)
    request(api, key, {"op": "publish", "release": create_id, "state": "latest"})
    index = json.loads(request(api, key))
    check(index == [{"id": create_id, "tag": tag, "sha": tip, "state": "latest"}], "Publisher index scope")
    check(json.loads(request(api + f"?before={create_id}&limit=1", release))[0]["id"] == browser_draft["id"],
          "Release cursor ignored")
    request(api + "?limit=51", release, status=400)
    runner_post("finish" + pub_lease + "&success=1", 204, publisher)
    request(api, key, status=403)
    request(asset, key, status=403)
    runner_post(issue, 403, publisher)
    tick(db, root)
    owner.request(post_runners, {"action": "revoke", "id": target}, redirect=PRIVATE + "/runners")
    refs = readonly_value(owner.request(post_runs, {"op": "key", "event": "refs"}))
    request("/api/v1/tags/delete", refs, {"name": tag, "sha": tip}, status=409)
    owner.request(post_runs, {"op": "revoke", "event": "refs"}, redirect=actions + "?tab=settings")
    with db:
        db.execute("UPDATE rf_files SET expires=0 WHERE repo=?", (repo,))
    collect(db, root)
    request(artifact, automation, status=404)
    check(request(f"{files}?release={rid}&name=build.zip", release) == bundle, "Published artifact expired")
    check(request(first_url, release) == text, "Published release file expired")
    for event in ("automation", "release"):
        owner.request(post_runs, {"op": "revoke", "event": event}, redirect=actions + "?tab=settings")
    request(first_url, release, status=403)


def check_upgrade(root, restart, owner):
    """Exercise all three legacy upgrade states without copying any large files."""
    with closing(sqlite3.connect(root / "forge.db")) as db:
        rows = db.execute("""SELECT f.id,r.release,r.name,f.digest FROM rf_files f
            JOIN rf_release_files r ON r.file=f.id WHERE r.name IN ('linux.bin','windows.exe','split.bin')
            AND f.size<1048576 ORDER BY f.id""").fetchall()
        check(len(rows) == 3, "Missing release upgrade fixtures")
        blobs = root / "blobs"
        inodes = {}
        with db:
            for index, (file_id, *_) in enumerate(rows):
                old = blobs / str(file_id)
                new = blobs / f"object-{file_id}"
                inodes[file_id] = new.stat().st_ino
                db.execute("DELETE FROM rf_blob_layout WHERE file=?", (file_id,))
                if index == 0:
                    new.rename(old)
                    old.chmod(0o600)
                elif index == 1:
                    os.link(new, old)
                # Third file is already linked but its SQL marker did not commit.
        for _ in range(2):
            with restart():
                for file_id, release, name, digest in rows:
                    info = (blobs / f"object-{file_id}").stat()
                    check(not (blobs / str(file_id)).exists() and info.st_nlink == 1 and
                          info.st_ino == inodes[file_id] and stat.S_IMODE(info.st_mode) == 0o400,
                          "Migration did not preserve the original inode")
                    check(db.execute("SELECT published FROM rf_blob_layout WHERE file=?",
                                     (file_id,)).fetchone() == (1,), "Missing publication marker")
                    url = f"{PRIVATE}/releases/files?file={release}&name={name}"
                    check(sha256(request(url, browser=owner)).hexdigest() == digest, "Migrated file differs")
