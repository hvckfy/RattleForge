"""Exercise a disposable Fang loopback listener with a real Linux Git client."""

import base64
import http.client
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile


PROBE = Path(sys.argv[1]).resolve()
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
                assert response.getheader("WWW-Authenticate").startswith("Basic ")
            if status == 200:
                assert "no-store" in response.getheader("Cache-Control")
            return payload
        finally:
            client.close()

    request(FETCH, 401)
    request(FETCH, 401, "Basic !!!")
    request(FETCH, 401, basic("owner", read_token))
    request(FETCH, 401, basic("owner", "local-probe-only"))
    request("/owner/demo/info/refs?service=git-upload-pack", 404, writer)
    request(PROJECT + "/info/refs", 404, reader)
    request(FETCH + "&service=git-receive-pack", 404, writer)
    request(PUSH, 403, reader)
    request(RPC, 403, reader, b"0000", **{"Content-Type": RECEIVE})
    request(RPC, 415, writer, b"0000", **{"Content-Type": "text/plain"})
    request(RPC, 415, writer, b"0000", **{"Content-Type": RECEIVE, "Content-Encoding": "gzip"})
    request(RPC, 413, writer, b"", **{"Content-Type": RECEIVE, "Content-Length": "8388609"})
    assert request(RPC, 200, writer, b"0000", **{"Content-Type": RECEIVE}) == b""
    assert b"version 2\n" in request(FETCH, 200, reader, **{"Git-Protocol": "version=2"})

    work = base / "work"
    git(base, "init", "--initial-branch=main", "--template=", work)
    payload = os.urandom(2 * 1024 * 1024)
    (work / "file.bin").write_bytes(payload)
    git(work, "add", "file.bin")
    git(work, "commit", "-m", "Binary transfer")
    git(work, "push", url, "main", auth=writer)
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

    bare, = (base / "repos").glob("*.git")
    git(bare, "config", "http.uploadpack", "false")
    request(PROJECT + "/git-upload-pack", 403, reader, b"0000",
            **{"Content-Type": "application/x-git-upload-pack-request"})
    git(bare, "config", "--unset", "http.uploadpack")

    server.stdin.write(b"r")
    server.stdin.flush()
    assert message(server) == "revoked"
    request(FETCH, 401, reader)
    git(clone, "fetch", auth=reader, fails=True)
    request(FETCH, 200, writer)

    # Seed a larger pack locally. A buffered clone must fail as a whole.
    (work / "large.bin").write_bytes(os.urandom(7 * 1024 * 1024))
    git(work, "add", "large.bin")
    git(work, "commit", "-m", "Beyond response limit")
    git(work, "push", bare, "main")
    git(base, "clone", url, base / "oversize", auth=writer, fails=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        with subprocess.Popen([PROBE, root], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as server:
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
