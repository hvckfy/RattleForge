"""Linux, OpenSSL and Git 2.31+. Run with python3 tests/https.py bazel-bin/rattleforge."""

import argparse
import base64
from contextlib import closing
from http.client import HTTPSConnection, parse_headers
from http.cookies import SimpleCookie
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import ssl
import subprocess
import tempfile
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from smoke import PRIVATE, Controls, check, readonly_value


HOST = "127.0.0.1"


def certificates(root):
    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=root, env={"PATH": "/usr/bin:/bin"},
                       capture_output=True, check=True, timeout=30)

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=Temporary forge CA", "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-addext", "subjectKeyIdentifier=hash",
            "-keyout", "ca.key", "-out", "ca.pem")
    openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", "server.key")
    openssl("req", "-new", "-key", "server.key", "-subj", "/CN=localhost", "-out", "server.csr")
    (root / "leaf.ext").write_text(
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
        "extendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n"
        f"subjectAltName=IP:{HOST},DNS:localhost\n")
    openssl("x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
            "-set_serial", "2", "-days", "1", "-extfile", "leaf.ext", "-out", "server.pem")


def transfer(root, url, owner_token, writer_token, db, repo, protect):
    def activity(expected, step):
        # Compare actual object IDs, not totals. A second writer may push
        # objects whose Git author and committer are the repository owner.
        rows = db.execute(
            "SELECT u.name, c.repo_id, c.key_id, c.oid FROM rf_push_commits c "
            "JOIN rf_users u ON u.id=c.user_id ORDER BY u.name,c.oid"
        ).fetchall()
        check(rows == sorted((name, repo, 0, oid) for name, oid in expected),
              f"Incorrect HTTPS push attribution after {step}")

    # Keep secrets out of the clone URL, command line and failure diagnostics.
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(root), "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_SSL_CAINFO": str(root / "ca.pem"), "GIT_ALLOW_PROTOCOL": "https",
        "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
    }

    def git(*args, writer=False, rejected=False, timeout=45):
        user, token = ("bob", writer_token) if writer else ("alice", owner_token)
        auth = base64.b64encode(f"{user}:{token}".encode("ascii")).decode("ascii")
        command = ["git", "-c", "http.sslVerify=true", "-c", "http.followRedirects=false", *args]
        result = subprocess.run(command, cwd=root, env=dict(env, GIT_CONFIG_VALUE_0="Authorization: Basic " + auth),
                                capture_output=True, check=not rejected, timeout=timeout)
        if rejected:
            check(result.returncode != 0 and b"remote rejected" in result.stderr,
                  "Expected receive-pack to reject the protected update")
        return result.stdout.strip()

    activity([], "initialization")
    git("init", "--initial-branch=main", "--template=", "work")
    # The TLS path must exceed the former 8 MiB request and response caps.
    data = secrets.token_bytes(9 * 1024 * 1024)
    (root / "work/file.bin").write_bytes(data)
    git("-C", "work", "add", "file.bin")
    git("-C", "work", "-c", "user.name=Alice", "-c", "user.email=alice@example.invalid",
        "commit", "-m", "TLS transfer")
    first = git("-C", "work", "rev-parse", "HEAD").decode("ascii")
    git("-C", "work", "push", url, "main")
    activity([("alice", first)], "owner push")
    for version in (0, 1, 2):
        client = f"clone-{version}"
        git("-c", f"protocol.version={version}", "clone", "--template=", url, client)
        check(git("-C", client, "rev-parse", "HEAD") == git("-C", "work", "rev-parse", "HEAD"),
              "Cloned a different commit")
        check((root / client / "file.bin").read_bytes() == data, "Binary payload changed")
    activity([("alice", first)], "clone")
    git("-C", "work", "-c", "user.name=Alice", "-c", "user.email=alice@example.invalid",
        "commit", "--allow-empty", "-m", "Incremental TLS fetch")
    second = git("-C", "work", "rev-parse", "HEAD").decode("ascii")
    git("-C", "work", "push", url, "main", writer=True)
    expected = [("alice", first), ("bob", second)]
    activity(expected, "member push with a different author")
    # Creating a second branch forces receive-pack to run even though the
    # commit is already reachable. An up-to-date push alone can skip the RPC.
    git("-C", "work", "push", url, "HEAD:refs/heads/second", writer=True)
    git("-C", "work", "push", url, "main", writer=True)
    activity(expected, "duplicate push")
    for version in (0, 1, 2):
        client = f"clone-{version}"
        git("-C", client, "-c", f"protocol.version={version}", "fetch", "origin")
        check(git("-C", client, "rev-parse", "origin/main") == git("-C", "work", "rev-parse", "HEAD"),
              "Incremental fetch did not transfer the new commit")
    activity(expected, "incremental fetch by owner")
    large = os.getenv("RF_SMOKE_LARGE_GIT") == "1"
    if large:
        # Make both the individual blob and its incompressible pack cross
        # 2^31. Keep the fixture generator bounded independently of Git.
        check(shutil.disk_usage(root).free > 16 * 1024**3, "Large Git smoke needs 16 GiB free")
        payload = root / "work" / "large.bin"
        with payload.open("wb") as target:
            for _ in range(2080):
                target.write(secrets.token_bytes(1024**2))
        git("-C", "work", "-c", "core.compression=0", "add", "large.bin", timeout=600)
        git("-C", "work", "-c", "user.name=Alice", "-c", "user.email=alice@example.invalid",
            "commit", "-m", "TLS transfer above two GiB", timeout=600)
        second = git("-C", "work", "rev-parse", "HEAD").decode("ascii")
        git("-C", "work", "-c", "pack.compression=0", "push", url, "main", timeout=1800)
        expected.append(("alice", second))
        activity(expected, "large push")
        git("clone", "--bare", "--template=", url, "large.git", timeout=1800)
        git("-C", "clone-2", "fetch", "origin", timeout=1800)
        for directory, ref in [("large.git", "HEAD"), ("clone-2", "origin/main")]:
            check(git("-C", directory, "rev-parse", ref).decode() == second, "Large transfer lost its tip")
            check(int(git("-C", directory, "cat-file", "-s", ref + ":large.bin")) == payload.stat().st_size,
                  "Wrong large blob size")
            git("-C", directory, "fsck", "--full", timeout=1800)
        print(f"Git HTTPS push, clone and fetch verified for {payload.stat().st_size} bytes", flush=True)
    protect()
    git("-C", "work", "-c", "user.name=Alice", "-c", "user.email=alice@example.invalid",
        "commit", "--allow-empty", "-m", "Protected update")
    # receive.hideRefs omits the protected tip during negotiation. The
    # client may need to pack and transmit the large blob again before Git
    # reports the rejection. Still require a real remote rejection below.
    git("-C", "work", "push", url, "main", writer=True, rejected=True, timeout=1800 if large else 45)
    check(git("-C", "work", "ls-remote", url, "refs/heads/main").split()[0].decode("ascii") == second,
          "Protected branch moved through HTTPS")
    activity(expected, "rejected update")


def exercise(root, server, origin, port, password):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    headers = {"Connection": "close", "Origin": origin, "Content-Type": "application/x-www-form-urlencoded"}

    def request(path, fields=None, redirect=None):
        client = HTTPSConnection(HOST, port, timeout=15, context=context)
        try:
            body = None if fields is None else urlencode(fields).encode("ascii")
            client.request("GET" if fields is None else "POST", path, body=body, headers=headers)
            reply = client.getresponse()
            page = reply.read().decode("utf-8")
            check(reply.status == (303 if redirect else 200), f"{path} returned {reply.status}")
            if redirect:
                check(reply.getheader("Location") == redirect, f"Unexpected redirect from {path}")
            if reply.getheader("Set-Cookie"):
                cookie = SimpleCookie(reply.getheader("Set-Cookie"))["__Host-rf"]
                check(cookie["secure"] and cookie["httponly"], "Expected a protected login cookie")
                headers["Cookie"] = "__Host-rf=" + cookie.value
            return page
        finally:
            client.close()

    # Start with an empty trust store. The first handshake must fail before
    # we install the temporary CA or send any credentials.
    deadline = time.monotonic() + 20
    while True:
        check(server.poll() is None, "serve-tls exited at startup")
        try:
            request("/login")
            raise AssertionError("Trusted the server without a CA")
        except ssl.SSLCertVerificationError:
            break
        except ConnectionRefusedError:
            check(time.monotonic() < deadline, "serve-tls did not start")
            time.sleep(0.05)
    context.load_verify_locations(cafile=str(root / "ca.pem"))
    check("RattleForge" in request("/login"), "Unexpected login page")
    request("/login", {"name": "alice", "password": password}, redirect="/")
    request("/new", {"name": "Demo.v1", "visibility": "private"}, redirect=PRIVATE)
    url = origin + PRIVATE + ".git"
    check(url in request(PRIVATE), "Incorrect HTTPS clone URL")
    def discovery(token, expected):
        client = HTTPSConnection(HOST, port, timeout=15, context=context)
        try:
            auth = base64.b64encode(("alice:" + token).encode("ascii")).decode("ascii")
            client.request("GET", PRIVATE + ".git/info/refs?service=git-upload-pack",
                           headers={"Authorization":"Basic " + auth, "Connection":"close"})
            reply = client.getresponse()
            reply.read()
            check(reply.status == expected, "Unexpected HTTPS token state")
        finally:
            client.close()

    first = request("/tokens", {"name":"Notebook"})
    spare_token = readonly_value(first)
    spare_id = Controls(first).value("remove")
    second = request("/tokens", {"name":"Workstation"})
    owner_token = readonly_value(second)
    check(spare_token not in second and spare_token != owner_token, "Token not independently issued")
    page = request("/tokens")
    check(all(label in page for label in ("Notebook","Workstation"))
          and owner_token not in page and spare_token not in page, "HTTPS token list exposed a value or lost a label")
    discovery(spare_token, 200)
    discovery(owner_token, 200)
    request("/revoke", {"remove":spare_id}, redirect="/tokens")
    page = request("/tokens")
    check("Notebook" not in page and "Workstation" in page, "Wrong token removed")
    discovery(spare_token, 401)
    discovery(owner_token, 200)

    # HTTPSConnection normally consumes interim responses. Read the wire to
    # check that a revoked token receives a final challenge before any 100.
    for token, first in ((spare_token, 401), (owner_token, 100)):
        auth = base64.b64encode(("alice:" + token).encode("ascii")).decode("ascii")
        head = (f"POST {PRIVATE}.git/git-receive-pack HTTP/1.1\r\nHost: {HOST}:{port}\r\n"
                f"Authorization: Basic {auth}\r\nExpect: 100-continue\r\nConnection: close\r\n"
                "Content-Type: application/x-git-receive-pack-request\r\nContent-Length: 4\r\n\r\n")
        with socket.create_connection((HOST, port), timeout=15) as wire:
            with context.wrap_socket(wire, server_hostname=HOST) as tls, tls.makefile("rb") as source:
                tls.sendall(head.encode("ascii"))
                check(source.readline(1024).startswith(f"HTTP/1.1 {first} ".encode("ascii")),
                      "Wrong TLS admission response")
                fields = parse_headers(source)
                if first == 401:
                    check(fields.get_all("www-authenticate") == ['Basic realm="RattleForge"'],
                          "Revoked TLS credential missing challenge")
                else:
                    tls.sendall(b"0000")
                    check(source.readline(1024).startswith(b"HTTP/1.1 200 "), "Missing final TLS response")

    from live_cases import notifications
    notifications(lambda: HTTPSConnection(HOST, port, timeout=8, context=context),
                  headers["Cookie"], lambda: request(PRIVATE + "/commits"))
    invitation = urlsplit(readonly_value(request("/users", {})))
    check(invitation.path == "/register", "Missing registration link")
    owner_cookie = headers.pop("Cookie")
    request("/register", {"name": "bob", "password": secrets.token_hex(18),
                          "invite": parse_qs(invitation.query)["invite"][0]}, redirect="/")
    writer_token = readonly_value(request("/tokens", {"name":"Laptop"}))
    headers["Cookie"] = owner_cookie
    with closing(sqlite3.connect((root / "forge.db").as_uri() + "?mode=ro", uri=True)) as db:
        repo, = db.execute("SELECT id FROM rf_repos WHERE name='Demo.v1'").fetchone()
        request(f"{PRIVATE}/members?repo_id={repo}", {"action": "add", "member": "bob", "role": "write"},
                redirect=PRIVATE + "/members")

        def protect():
            request(f"{PRIVATE}/explore?repo_id={repo}", {"branch": "main", "protect": "1"},
                    redirect=PRIVATE + "/explore?mode=rules")

        transfer(root, url, owner_token, writer_token, db, repo, protect)
    check("TLS transfer" in request(PRIVATE + "/commits"), "Pushed revision missing from history")
    check(server.poll() is None, "serve-tls exited during transfer")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    binary = parser.parse_args().binary.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="rattleforge-https-") as directory:
        root = Path(directory).resolve()
        certificates(root)
        (root / "repos").mkdir(mode=0o700)
        password = secrets.token_hex(18)
        env = {
            "PATH": "/usr/bin:/bin", "HOME": str(root), "RF_DATA": str(root),
            "RF_SESSION_KEY": secrets.token_hex(32), "RF_INVITE_KEY": secrets.token_hex(32),
            "RF_GIT_KEY": secrets.token_hex(32), "RF_RUNNER_KEY": secrets.token_hex(32),
            "RF_SECRETS_KEY": secrets.token_hex(32),
            "RF_TLS_CERT": str(root / "server.pem"), "RF_TLS_KEY": str(root / "server.key"),
        }
        subprocess.run([binary, "bootstrap", "alice"], cwd=root, env=dict(env, RF_BOOTSTRAP_PASSWORD=password),
                       check=True, timeout=30)
        with socket.socket() as listener:
            listener.bind((HOST, 0))
            port = listener.getsockname()[1]
        env["RF_TLS_LISTEN"] = f"{HOST}:{port}"
        env["RF_ORIGIN"] = "https://" + env["RF_TLS_LISTEN"]
        key = root / "server.key"
        trial = root / "trial.key"
        for data, mode in ((b"", 0o600), (b"not a PEM key", 0o600),
                           (b"x" * 65537, 0o600), (key.read_bytes(), 0o644)):
            trial.write_bytes(data)
            trial.chmod(mode)
            result = subprocess.run([binary, "serve-tls"], cwd=root, env=dict(env, RF_TLS_KEY=str(trial)),
                                    timeout=10, capture_output=True)
            check(result.returncode > 0 and b"PRIVATE KEY" not in result.stdout + result.stderr,
                  "Unacceptable TLS key or unsafe diagnostic")
        trial.unlink()
        key.chmod(0o640)
        server = subprocess.Popen([binary, "serve-tls"], cwd=root, env=env)
        try:
            exercise(root, server, env["RF_ORIGIN"], port, password)
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
    print("RattleForge Git HTTPS checks passed")


if __name__ == "__main__":
    main()
