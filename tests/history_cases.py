"""Read-only checks on the Git fixtures prepared by tests/smoke.py."""

from http.client import HTTPConnection
from io import BytesIO
from tarfile import open as tar_open
from zipfile import ZipFile


def check_history(owner, root):
    from smoke import ADDRESS, PRIVATE, check, git

    first = git(root, "rev-parse", "feature/one").decode()
    docs = git(root, "rev-parse", "main").decode()
    release = git(root, "ls-remote", "origin", "refs/tags/v1.0").split()[0].decode()
    commits = PRIVATE + "/commits"
    explore = PRIVATE + "/explore"
    pinned = PRIVATE + "?sha=" + first
    history = owner.request(commits + "?ref=main")
    check(commits + "?sha=" + first in history and pinned in history, "Missing snapshot or diff link")
    check(commits + "?sha=" + first in owner.request(explore + "?mode=graph&ref=main"), "Graph has no commit links")

    tree = owner.request(pinned)
    check("?sha=" + first + "&amp;path=README.md" in tree and "review.txt" not in tree, "Snapshot followed a branch")
    check("/edit?" not in tree and "snapshot-branch" in tree, "Immutable snapshot allows editing or cannot branch")
    file = owner.request(PRIVATE + "/file?sha=" + first + "&path=README.md")
    check("/edit?" not in file and "&amp;mode=blame" in file and "data-pin" in file, "Snapshot file tools")
    for mode in ("history", "blame", "line"):
        view = owner.request(explore + "?mode=" + mode + "&path=README.md&sha=" + first + "&q=1")
        check(commits + "?sha=" + first in view, "File history does not link to its commit")
    detail = owner.request(commits + "?sha=" + first)
    check("+# Test &lt;project&gt;" in detail and pinned in detail, "Initial commit diff")
    check("v1.0" in owner.request(commits + "?sha=" + release), "Commit did not link to its release")
    for compare in ("feature/one", first):
        diff = owner.request(commits + "?sha=" + docs + "&base=" + compare)
        check("+A &lt; B &amp;&amp; B &gt; C" in diff and first in diff, "Comparison lost escaped text or base")
    owner.request(commits + "?sha=" + first[:8], status=404)
    owner.request(pinned + "&ref=main", status=400)
    owner.request(explore + "?mode=archive&sha=" + first + "&format=invalid", status=422)
    for oid, cookie, fmt, expected in ((first, "", "zip", 404), (first[:8], owner.cookie, "zip", 404),
                                      (first, owner.cookie, "invalid", 422)):
        client = HTTPConnection(*ADDRESS, timeout=15)
        try:
            headers = {"Host": "forge.example", "Connection": "close"}
            if cookie:
                headers["Cookie"] = cookie
            client.request("GET", PRIVATE + "/archive?sha=" + oid + "&format=" + fmt, headers=headers)
            response = client.getresponse()
            check(response.status == expected and not response.getheader("Content-Disposition"),
                  "Bad session, revision or format reached archive output")
            response.read()
        finally:
            client.close()
    for fmt in ("zip", "tar.gz"):
        target = PRIVATE + "/archive?sha=" + first + "&format=" + fmt
        owner.request(explore + "?mode=archive&sha=" + first + "&format=" + fmt, redirect=target)
        check(f"/archive?format={fmt}&amp;sha={first}" in detail, "Missing direct snapshot link")
        client = HTTPConnection(*ADDRESS, timeout=15)
        try:
            client.request("GET", target,
                           headers={"Host": "forge.example", "Cookie": owner.cookie, "Connection": "close"})
            response = client.getresponse()
            check(response.status == 200 and "attachment" in response.getheader("Content-Disposition", ""),
                  "Archive was not delivered as a download")
            check(response.chunked and response.getheader("Content-Length") is None,
                  "Archive was buffered instead of streamed")
            check("no-store" in response.getheader("Cache-Control", ""), "Missing private cache policy")
            data = BytesIO(response.read())
        finally:
            client.close()
        filename = f"source-{first[:8]}/README.md"
        if fmt == "zip":
            with ZipFile(data) as archive:
                content = archive.read(filename)
        else:
            with tar_open(fileobj=data, mode="r:gz") as archive:
                content = archive.extractfile(filename).read()
        check(content == b"# Test <project>\n", "Archive contents do not match the selected commit")
