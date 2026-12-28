"""Linux, OpenSSL and Git 2.31+. Run with python3 tests/https.py bazel-bin/rattleforge."""

import argparse
import base64
from http.client import HTTPSConnection
from http.cookies import SimpleCookie
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import tempfile
import time
from urllib.parse import urlencode

from smoke import PRIVATE, check, readonly_value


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


def transfer(root, url, token):
    # Keep secrets out of the clone URL, command line and failure diagnostics.
    auth = base64.b64encode(f"alice:{token}".encode("ascii")).decode("ascii")
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(root), "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_SSL_CAINFO": str(root / "ca.pem"), "GIT_ALLOW_PROTOCOL": "https",
        "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": "Authorization: Basic " + auth,
    }

    def git(*args):
        command = ["git", "-c", "http.sslVerify=true", "-c", "http.followRedirects=false", *args]
        return subprocess.run(command, cwd=root, env=env, capture_output=True, check=True,
                              timeout=45).stdout.strip()

    git("init", "--initial-branch=main", "--template=", "work")
    data = secrets.token_bytes(128 * 1024)
    (root / "work/file.bin").write_bytes(data)
    git("-C", "work", "add", "file.bin")
    git("-C", "work", "-c", "user.name=Alice", "-c", "user.email=alice@example.invalid",
        "commit", "-m", "TLS transfer")
    git("-C", "work", "push", url, "main")
    for version in (0, 1, 2):
        client = f"clone-{version}"
        git("-c", f"protocol.version={version}", "clone", "--template=", url, client)
        check(git("-C", client, "rev-parse", "HEAD") == git("-C", "work", "rev-parse", "HEAD"),
              "Cloned a different commit")
        check((root / client / "file.bin").read_bytes() == data, "Binary payload changed")
    git("-C", "work", "-c", "user.name=Alice", "-c", "user.email=alice@example.invalid",
        "commit", "--allow-empty", "-m", "Incremental TLS fetch")
    git("-C", "work", "push", url, "main")
    for version in (0, 1, 2):
        client = f"clone-{version}"
        git("-C", client, "-c", f"protocol.version={version}", "fetch", "origin")
        check(git("-C", client, "rev-parse", "origin/main") == git("-C", "work", "rev-parse", "HEAD"),
              "Incremental fetch did not transfer the new commit")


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
    transfer(root, url, readonly_value(request("/tokens", {})))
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
