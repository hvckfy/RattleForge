"""Linux HTTP smoke test. Run with python3 tests/smoke.py bazel-bin/rattleforge."""

import argparse
from contextlib import contextmanager
from html.parser import HTMLParser
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
from urllib.parse import parse_qs, urlencode, urlsplit


ADDRESS = ("127.0.0.1", 8080)
ORIGIN = "https://forge.example"
PRIVATE = "/alice/Demo.v1"


def check(condition, message):
    if not condition:
        raise AssertionError(message)


class Controls(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.controls = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag in ("input", "button"):
            self.controls.append(dict(attrs))

    def value(self, name):
        matches = [c["value"] for c in self.controls if c.get("name") == name and "value" in c]
        check(len(matches) == 1, f"Expected exactly one {name} field")
        return matches[0]


def invitation(html, route):
    links = [c["value"] for c in Controls(html).controls if "readonly" in c and "value" in c]
    check(len(links) == 1, "Expected a single invitation")
    link = urlsplit(links[0])
    check(links[0].startswith(ORIGIN + "/") and link.path == route, "Bad invitation destination")
    tokens = parse_qs(link.query).get("invite", [])
    check(len(tokens) == 1, "Expected one invitation code")
    return route + "?" + link.query, tokens[0]


def multipart(fields):
    boundary = secrets.token_hex(16)
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n')
    parts.append(f"--{boundary}--\r\n")
    return "".join(parts).encode(), f"multipart/form-data; boundary={boundary}"


class Browser:
    """Emulate the TLS proxy on loopback. Never follow URLs from a response."""

    def __init__(self):
        self.cookie = ""

    def request(self, path, fields=None, *, status=200, redirect=None, origin=ORIGIN, multiline=False):
        headers = {"Host": "forge.example", "Connection": "close"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        method, body = "GET", None
        if fields is not None:
            method = "POST"
            if origin is not None:
                headers["Origin"] = origin
            if multiline:
                body, headers["Content-Type"] = multipart(fields)
            else:
                body = urlencode(fields).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded"
        client = HTTPConnection(*ADDRESS, timeout=15)
        try:
            client.request(method, path, body=body, headers=headers)
            response = client.getresponse()
            html = response.read().decode()
        finally:
            client.close()
        expected = 303 if redirect is not None else status
        # Never put credentials, invitation URLs or response bodies in failure reports.
        route = f"{method} {path.partition('?')[0]}"
        check(response.status == expected, f"{route} gave {response.status}, expected {expected}")
        if redirect is not None:
            check(response.getheader("Location") == redirect, f"Wrong redirect after {route}")
        if path != "/style.css":
            check(response.getheader("Cache-Control") == "private, no-store", f"No cache policy on {route}")
            check(response.getheader("Referrer-Policy") == "no-referrer", f"No referrer policy on {route}")
            check("frame-ancestors 'none'" in response.getheader("Content-Security-Policy", ""),
                  f"No frame policy on {route}")
        cookie = response.getheader("Set-Cookie")
        if cookie is not None:
            parsed = SimpleCookie(cookie)
            check("__Host-rf" in parsed, "Missing session cookie")
            value = parsed["__Host-rf"]
            check(value["secure"] and value["httponly"] and value["path"] == "/" and not value["domain"]
                  and value["samesite"].lower() == "lax", "Wrong session cookie attributes")
            self.cookie = "__Host-rf=" + value.value if value.value else ""
        return html


@contextmanager
def running(binary, root, password):
    # Refuse an occupied port before preparing the disposable instance.
    with socket.socket() as test:
        test.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        test.bind(ADDRESS)
    (root / "repos").mkdir(mode=0o700)
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(root), "RF_DATA": str(root), "RF_ORIGIN": ORIGIN,
        "RF_SESSION_KEY": secrets.token_hex(32), "RF_INVITE_KEY": secrets.token_hex(32),
        "RF_GIT_KEY": secrets.token_hex(32),
    }
    subprocess.run([binary, "bootstrap", "alice"], check=True, timeout=30, cwd=root,
                   env=dict(env, RF_BOOTSTRAP_PASSWORD=password))
    process = subprocess.Popen([binary, "serve"], cwd=root, env=env)
    try:
        deadline = time.monotonic() + 20
        while True:
            check(process.poll() is None, "Server exited at startup")
            try:
                page = Browser().request("/login")
                check(process.poll() is None and "RattleForge" in page, "Unexpected listener")
                break
            except ConnectionRefusedError:
                check(time.monotonic() < deadline, "Server did not start")
                time.sleep(0.05)
        yield
        check(process.poll() is None, "Server exited during the fixture")
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def repository_content(owner, root):
    # Direct local push keeps the web fixture independent of Git HTTP and sshd.
    stores = list((root / "repos").glob("*.git"))
    check(len(stores) == 1 and stores[0].stem.isdigit(), "Expected the first numeric bare repository")
    client = root / "client"
    client.mkdir()
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(root), "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Alice", "GIT_AUTHOR_EMAIL": "alice@example.invalid",
        "GIT_COMMITTER_NAME": "Alice", "GIT_COMMITTER_EMAIL": "alice@example.invalid",
    }

    def git(*args):
        subprocess.run(["git", *args], env=env, cwd=client, check=True, timeout=15,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    git("init", "--initial-branch=main", "--template=")
    (client / "README.md").write_text("# Test <project>\n", encoding="utf-8")
    git("add", "README.md")
    git("commit", "-m", "First revision")
    git("branch", "feature/one")
    (client / "docs").mkdir()
    name = "docs/a+b & 1.txt"
    (client / name).write_text("A < B && B > C\n", encoding="utf-8")
    (client / "two\nlines").touch()
    git("add", "--all")
    git("commit", "-m", "Documentation update")
    git("push", str(stores[0]), "main", "feature/one")

    page = owner.request(PRIVATE)
    check("Test &lt;project&gt;" in page and "управляющим символом" in page, "Tree or README missing")
    check("a+b &amp; 1.txt" in owner.request(PRIVATE + "?path=docs"), "Subdirectory listing missing")
    file = PRIVATE + "/file?" + urlencode({"ref": "main", "path": name})
    page = owner.request(file)
    check("A &lt; B &amp;&amp; B &gt; C" in page, "Escaped source missing")
    check(Controls(page).value("path") == name, "Branch selector lost the file")
    other = PRIVATE + "/file?" + urlencode({"ref": "feature/one", "path": name})
    check("Файл недоступен" in owner.request(other), "Missing file on another branch")
    history = owner.request(PRIVATE + "/commits")
    check(history.index("Documentation update") < history.index("First revision"), "Wrong commit order")


def accounts(password):
    owner, member = Browser(), Browser()
    owner.request("/", redirect="/login")
    check(".board" in owner.request("/style.css"), "Stylesheet missing")
    login = {"name": "alice", "password": password}
    owner.request("/login", login, status=403, origin=None)
    owner.request("/login", login, status=403, origin="https://other.example")
    check(not owner.cookie, "Rejected form must not create a session")
    owner.request("/login", login, redirect="/")
    check(owner.cookie and "Пользователи" in owner.request("/"), "Initial admin login failed")
    link, code = invitation(owner.request("/users", {}), "/register")
    check(Controls(member.request(link)).value("invite") == code, "Registration form lost the invitation")
    member.request(link)
    register = {"name": "bob", "password": secrets.token_hex(18), "invite": code}
    member.request("/register", register, redirect="/")
    check(member.cookie, "Registration did not start a session")
    Browser().request("/register", dict(register, name="carol"), status=403)
    member.request("/users", status=403)
    return owner, member


def projects(owner, member, root):
    new = {"name": "Demo.v1", "visibility": "private"}
    owner.request("/new", new, redirect=PRIVATE)
    owner.request("/new", new, status=409)
    page = owner.request(PRIVATE)
    check(ORIGIN + PRIVATE + ".git" in page and "git@forge.example:alice/Demo.v1.git" in page,
          "Missing clone addresses")
    check("HEAD:main" in page, "Missing first push instructions")
    repository_content(owner, root)
    owner.request("/new", {"name": "shared", "visibility": "internal"}, redirect="/alice/shared")
    listing = member.request("/")
    check(PRIVATE not in listing and "/alice/shared" in listing, "Incorrect initial project visibility")
    check("/alice/shared" not in member.request("/mine"), "Mine includes someone else's project")
    member.request("/alice/shared")
    member.request(PRIVATE, status=404)
    member.request(PRIVATE + "/issues", status=404)
    check(PRIVATE in owner.request("/?q=dEmO"), "Repository search lost a case-insensitive match")
    check(PRIVATE not in owner.request("/?q=shared"), "Search returned an unrelated project")


def join(owner, member, role):
    link, token = invitation(owner.request(PRIVATE + "/members", {"role": role}), "/join")
    check(Controls(member.request(link)).value("invite") == token, "Project invite form lost the code")
    member.request("/join", {"invite": token}, redirect=PRIVATE)
    member.request("/join", {"invite": token}, status=403)
    member.request(PRIVATE + "/members", status=403)


def discussion(owner, member):
    issues = PRIVATE + "/issues"
    item = issues + "/1"
    board = PRIVATE + "/board"
    check("Новая задача" in owner.request(issues), "Writer cannot create issues")
    owner.request(issues, {"title": "Issue <one>", "body": "Первая строка\r\nA & B"},
                  multiline=True, redirect=item)
    page = owner.request(item)
    check("Issue &lt;one&gt;" in page and "Первая строка\r\nA &amp; B" in page,
          "Issue body lost a line break or escaping")
    version = Controls(page).value("version")
    owner.request(item, [("body", "one"), ("body", "two")], status=400)
    draft = owner.request(item, {"body": "я" * 4100 + "</textarea>"}, multiline=True, status=422)
    check("&lt;/textarea&gt;" in draft, "Invalid comment lost its escaped draft")

    join(owner, member, "read")
    check("Новая задача" not in member.request(issues), "Read-only issue list exposes write controls")
    check('name="stage"' not in member.request(board), "Read-only board exposes write controls")
    member.request(issues, {"title": "Denied"}, status=403)
    member.request(item, {"body": "Denied"}, status=403)
    member.request(item, {"version": version, "stage": "done"}, status=403)
    join(owner, member, "write")
    member.request(item, {"body": "Review <tag>\r\nLine two"}, multiline=True, redirect=item)
    page = owner.request(item)
    check("Review &lt;tag&gt;\r\nLine two" in page and "<b>bob</b>" in page, "Missing discussion")
    member.request(item, {"version": version, "stage": "doing"}, redirect=item)
    stale = owner.request(item, {"version": version, "stage": "done"}, status=409)
    check("В работе" in stale, "Conflict did not show the current column")
    latest = Controls(stale).value("version")
    check(latest != version, "Stale retry version")
    owner.request(item + "?board=1", {"version": latest, "stage": "done"}, redirect=board)
    check("Готово" in owner.request(issues), "Board move missing from list")
    page = member.request(board)
    check(page.index("Готово") < page.index("Issue &lt;one&gt;"), "Card in the wrong column")
    member.request(item, {"version": Controls(page).value("version"), "stage": "todo"}, redirect=item)
    check("К работе" in owner.request(issues), "Reopening an issue failed")


def revoke(owner, member):
    owner.request(PRIVATE + "/members", {"remove": "bob"}, redirect=PRIVATE + "/members")
    for path in (PRIVATE, PRIVATE + "/issues", PRIVATE + "/issues/1", PRIVATE + "/board"):
        member.request(path, status=404)
    member.request(PRIVATE + "/issues/1", {"body": "After revocation"}, status=404)
    check(PRIVATE not in member.request("/"), "Revoked repository is still visible")
    member.request("/alice/shared")
    member.request("/logout", {}, redirect="/login")
    check(not member.cookie, "Logout failed to clear the cookie")
    member.request("/", redirect="/login")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    binary = parser.parse_args().binary.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="rattleforge-smoke-") as directory:
        root = Path(directory).resolve()
        password = secrets.token_hex(18)
        with running(binary, root, password):
            owner, member = accounts(password)
            projects(owner, member, root)
            discussion(owner, member)
            revoke(owner, member)
    print("RattleForge web smoke checks passed")


if __name__ == "__main__":
    main()
