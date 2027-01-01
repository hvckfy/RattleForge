"""Exercise a disposable Fang loopback listener with a real Linux Git client."""

import base64
import http.client
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time


PROBE = Path(sys.argv[1]).resolve()
LIMIT = 16 * 1024 * 1024
PROJECT = "/owner/demo.git"
FETCH = PROJECT + "/info/refs?service=git-upload-pack"
PUSH = PROJECT + "/info/refs?service=git-receive-pack"
RPC = PROJECT + "/git-receive-pack"
RECEIVE = "application/x-git-receive-pack-request"


def basic(user, token):
    pair = f"{user}:{token}".encode("ascii")
    return "Basic " + base64.b64encode(pair).decode("ascii")


def git(cwd, *args, auth=None, version=2, fails=False):
    env = {
        "PATH": "/usr/bin:/bin",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Fixture",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Fixture",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_COUNT": "2" if auth else "1",
        "GIT_CONFIG_KEY_0": "protocol.version",
        "GIT_CONFIG_VALUE_0": str(version),
    }
    if auth:
        env["GIT_CONFIG_KEY_1"] = "http.extraHeader"
        env["GIT_CONFIG_VALUE_1"] = "Authorization: " + auth
    result = subprocess.run(
        ["git", "-C", cwd, *args], env=env, capture_output=True, timeout=60,
    )
    if fails:
        assert result.returncode != 0
    else:
        result.check_returncode()
    return result.stdout.strip()


def message(server):
    if not select.select([server.stdout], [], [], 30)[0]:
        raise TimeoutError("probe control pipe")
    line = server.stdout.readline()
    if not line:
        raise RuntimeError("loopback fixture exited")
    return line.decode("ascii").strip()


def expect(port, credential, first_status, *, size=4, eager=False):
    """Read the very first reply so http.client cannot hide an extra 100."""
    head = [
        f"POST {RPC} HTTP/1.1", "Host: 127.0.0.1", "Connection: close",
        "Expect: 100-continue", f"Content-Length: {size}", f"Content-Type: {RECEIVE}",
    ]
    if credential:
        head.append(f"Authorization: {credential}")
    with socket.create_connection(("127.0.0.1", int(port)), timeout=10) as sock:
        wire = ("\r\n".join(head) + "\r\n\r\n").encode("ascii")
        sock.sendall(wire + (b"0000" if eager else b""))
        with sock.makefile("rb") as source:
            status = source.readline(1024)
            # Fang rejects a transport-level length violation before routing.
            # Its fixed 413 is HTTP/1.0 with Connection: close. Admission
            # decisions and the interim 100 still use the HTTP/1.1 path.
            version = "1.0" if first_status == 413 else "1.1"
            assert status.startswith(f"HTTP/{version} {first_status} ".encode("ascii")), status
            headers = http.client.parse_headers(source)
            if first_status == 413:
                assert headers.get("Connection", "").lower() == "close"
            if first_status == 401:
                assert headers.get_all("www-authenticate") == ['Basic realm="RattleForge"']
            if first_status == 100:
                if not eager:
                    sock.sendall(b"0000")
                status = source.readline(1024)
                assert status.startswith(b"HTTP/1.1 200 "), status
                assert http.client.parse_headers(source)["Content-Type"] == "application/x-git-receive-pack-result"


def exercise(base, server):
    port, write_token, read_token = message(server).split()
    writer = basic("owner", write_token)
    reader = basic("reader", read_token)
    url = f"http://127.0.0.1:{port}{PROJECT}"

    def request(path, status, auth=None, body=None, **headers):
        if auth:
            headers["Authorization"] = auth
        client = http.client.HTTPConnection("127.0.0.1", int(port), timeout=15)
        try:
            client.request("GET" if body is None else "POST", path, body=body, headers=headers)
            response = client.getresponse()
            payload = response.read()
            assert response.status == status, (path, response.status, status)
            if status == 401:
                assert response.getheader("WWW-Authenticate") == 'Basic realm="RattleForge"'
            if status == 200:
                assert "no-store" in response.getheader("Cache-Control")
            return payload
        finally:
            client.close()

    request(FETCH, 401)
    for bad in ("Basic !!!", "Bearer dTpw", "Basic dTp", "Basic dT=p", "Basic dTpw!AAA",
                "Basic dTpwdx==", "Basic dTpwd3h=", "Basic dTpwdw==AAAA", "Basic " + "A" * 132,
                writer.replace(" ", "  ")):
        request(FETCH, 401, bad)
    request(FETCH, 401, writer, authorization=writer)
    request(FETCH, 200, writer.replace("Basic", "basic"))
    request(FETCH, 401, basic("owner", read_token))
    request(FETCH, 401, basic("owner", "local-probe-only"))
    request("/owner/demo/info/refs?service=git-upload-pack", 404, writer)
    request(PROJECT + "/info/refs", 404, reader)
    request(FETCH + "&service=git-receive-pack", 404, writer)
    request(PUSH, 403, reader)
    request(RPC, 403, reader, b"0000", **{"Content-Type": RECEIVE})
    request(RPC, 415, writer, b"0000", **{"Content-Type": "text/plain"})
    request(RPC, 415, writer, b"0000", **{"Content-Type": RECEIVE, "Content-Encoding": "gzip"})
    request(RPC, 413, writer, b"", **{"Content-Type": RECEIVE, "Content-Length": str(LIMIT + 1)})
    expect(port, None, 401)
    expect(port, reader, 403)
    expect(port, writer, 413, size=LIMIT + 1)
    expect(port, writer, 100)
    expect(port, writer, 100, eager=True)
    assert request(RPC, 200, writer, b"0000", **{"Content-Type": RECEIVE}) == b""
    assert b"version 2\n" in request(FETCH, 200, reader, **{"Git-Protocol": "version=2"})

    work = base / "work"
    git(base, "init", "--initial-branch=main", "--template=", work)
    payload = os.urandom(2 * 1024 * 1024)
    (work / "file.bin").write_bytes(payload)
    git(work, "add", "file.bin")
    git(work, "commit", "-m", "Binary transfer")
    git(work, "push", url, "main", auth=writer)
    bare, = (base / "repos").glob("*.git")
    assert git(bare, "log", "-g", "--format=%ge", "-1", "main").endswith(b"@push.invalid")
    for version in (0, 1, 2):
        clone = base / f"reader{version}"
        git(base, "clone", url, clone, auth=reader, version=version)
        assert (clone / "file.bin").read_bytes() == payload
        assert git(clone, "rev-parse", "HEAD") == git(work, "rev-parse", "HEAD")

    (work / "README.md").write_text("revision two\n")
    git(work, "add", "README.md")
    git(work, "commit", "-m", "Follow-up")
    git(work, "push", url, "main", auth=reader, fails=True)
    git(work, "push", url, "main", auth=writer)
    git(clone, "pull", "--ff-only", auth=reader)
    assert git(clone, "rev-parse", "HEAD") == git(work, "rev-parse", "HEAD")

    git(bare, "config", "http.uploadpack", "false")
    request(PROJECT + "/git-upload-pack", 403, reader, b"0000",
            **{"Content-Type": "application/x-git-upload-pack-request"})
    git(bare, "config", "--unset", "http.uploadpack")

    # A delete-only push has no pack. Its valid Git payload can end before
    # the enclosing HTTP body. An interrupted HTTP request must not apply it.
    branch = "refs/heads/transfer-check"
    oid = git(work, "rev-parse", "HEAD")
    git(work, "push", url, "HEAD:" + branch, auth=writer)
    command = oid + b" " + b"0" * len(oid) + b" " + branch.encode() + b"\0report-status\n"
    delete = f"{len(command) + 4:04x}".encode() + command + b"0000"
    partial = http.client.HTTPConnection("127.0.0.1", int(port), timeout=10)
    try:
        partial.request("POST", RPC, body=delete, headers={
            "Content-Type": RECEIVE, "Authorization": writer, "Content-Length": str(len(delete) + 1),
        })
        partial.sock.shutdown(socket.SHUT_WR)
        try:
            assert partial.getresponse().status >= 400
        except (ConnectionResetError, http.client.RemoteDisconnected):
            pass
    finally:
        partial.close()
    assert git(bare, "rev-parse", branch) == oid
    result = request(RPC, 200, writer, delete, **{"Content-Type": RECEIVE})
    assert b"ok refs/heads/transfer-check" in result
    assert git(bare, "for-each-ref", branch) == b""

    # Hold the only permit while the request body is incomplete. Wait for
    # admission before revoking the credential to exercise reauthorization.
    slow = http.client.HTTPConnection("127.0.0.1", int(port), timeout=15)
    try:
        slow.request("POST", PROJECT + "/git-upload-pack", body=b"0" * 8192, headers={
            "Content-Type": "application/x-git-upload-pack-request",
            "Content-Length": "8193", "Authorization": reader,
        })
        deadline = time.monotonic() + 3
        while True:
            concurrent = http.client.HTTPConnection("127.0.0.1", int(port), timeout=5)
            try:
                concurrent.request("GET", FETCH, headers={"Authorization": writer})
                status = concurrent.getresponse().status
            finally:
                concurrent.close()
            if status == 503:
                break
            assert status == 200 and time.monotonic() < deadline, status
            time.sleep(0.01)
        expect(port, writer, 503)
        server.stdin.write(b"r")
        server.stdin.flush()
        assert message(server) == "revoked"
        slow.send(b"0")
        assert slow.getresponse().status == 401
    finally:
        slow.close()
    assert not list((base / "repos").glob(".rf-git-*"))
    request(FETCH, 401, reader)
    git(clone, "fetch", auth=reader, fails=True)
    request(FETCH, 200, writer)

    # Push and fetch a pack larger than the old in-memory cap. Test the
    # direct upload-pack path and the CGI fallback on the same repository.
    large = os.urandom(9 * 1024 * 1024)
    (work / "large.bin").write_bytes(large)
    git(work, "add", "large.bin")
    git(work, "commit", "-m", "Beyond former response limit")
    git(work, "push", url, "main", auth=writer)
    git(clone, "pull", "--ff-only", auth=writer)
    assert (clone / "large.bin").read_bytes() == large
    for target in ("direct", "cgi"):
        if target == "direct":
            # Only a stock bare configuration selects Fang's direct path.
            git(bare, "config", "--unset", "core.logAllRefUpdates")
        else:
            git(bare, "config", "http.uploadpack", "true")
        git(base, "clone", url, base / target, auth=writer)
        assert (base / target / "large.bin").read_bytes() == large
    assert not list((base / "repos").glob(".rf-git-*"))

    # Two individually valid uploads can make a clone exceed the configured
    # download budget. An incomplete pack must never look successful.
    (work / "extra.bin").write_bytes(os.urandom(6 * 1024 * 1024))
    git(work, "add", "extra.bin")
    git(work, "commit", "-m", "Beyond download budget")
    git(work, "push", url, "main", auth=writer)
    git(base, "clone", url, base / "oversize", auth=writer, fails=True)
    request(FETCH, 200, writer)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        env = dict(os.environ, RF_GIT_MAX_PUSH_BYTES=str(LIMIT), RF_GIT_MAX_DOWNLOAD_BYTES=str(LIMIT),
                   RF_GIT_MAX_ACTIVE="1", RF_GIT_TIMEOUT_SECONDS="60")
        with subprocess.Popen([PROBE, root], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env=env) as server:
            try:
                exercise(root, server)
            finally:
                server.stdin.close()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
                    raise
            assert server.returncode == 0
    print("Git Smart HTTP loopback checks passed")
