"""Linux HTTP smoke test. Run with python3 tests/smoke.py bazel-bin/rattleforge."""

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from html import unescape
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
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
        self.links = []
        self.controls = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs).get("href", ""))
        if tag in ("input", "button"):
            self.controls.append(dict(attrs))

    def value(self, name):
        matches = [c["value"] for c in self.controls if c.get("name") == name and "value" in c]
        check(len(matches) == 1, f"Expected exactly one {name} field")
        return matches[0]


def readonly_value(html):
    links = [c["value"] for c in Controls(html).controls if "readonly" in c and "value" in c]
    check(len(links) == 1, "Expected a single readonly value")
    return links[0]


def invitation(html, route):
    destination = readonly_value(html)
    link = urlsplit(destination)
    check(destination.startswith(ORIGIN + "/") and link.path == route, "Bad invitation destination")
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
        if path not in ("/style.css", "/editor.js", "/navigation.js", "/browse.js", "/history.js", "/board.js", "/pipeline.js"):
            check(response.getheader("Cache-Control") == "private, no-store", f"No cache policy on {route}")
            check(response.getheader("Referrer-Policy") == "strict-origin", f"Unexpected referrer policy on {route}")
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


def runner_post(route, expected, token=None, body=b""):
    """Use a separate HTTP client with no browser session or automatic redirects."""
    headers = {"Host": "forge.example", "Connection": "close"}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    if isinstance(body, dict):
        body = urlencode(body).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body:
        headers["Content-Type"] = "text/plain; charset=utf-8"
    client = HTTPConnection(*ADDRESS, timeout=15)
    try:
        client.request("POST", "/_runner/" + route, body=body, headers=headers)
        response = client.getresponse()
        payload = response.read()
    finally:
        client.close()
    check(response.status == expected, f"Runner {route.partition('?')[0]} gave {response.status}, expected {expected}")
    if expected in (200, 204):
        check(response.getheader("Cache-Control") == "no-store", "Runner reply can be cached")
    if expected == 200:
        return json.loads(payload)
    if expected == 204:
        check(not payload, "Unexpected runner response body")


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
        "RF_GIT_KEY": secrets.token_hex(32), "RF_SECRETS_KEY": secrets.token_hex(32),
        "RF_MCP_KEY": secrets.token_hex(32), "RF_VM_TARGETS": str(root / "power.targets"),
    }
    subprocess.run([binary, "bootstrap", "alice"], check=True, timeout=30, cwd=root,
                   env=dict(env, RF_BOOTSTRAP_PASSWORD=password))
    env["RF_RUNNER_KEY"] = secrets.token_hex(32)
    with serving(binary, root, env) as pid:
        yield pid, lambda: serving(binary, root, env)


@contextmanager
def serving(binary, root, env):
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
        yield process.pid
        check(process.poll() is None, "Server exited during the fixture")
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def git(root, *args):
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(root), "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Alice", "GIT_AUTHOR_EMAIL": "alice@example.invalid",
        "GIT_COMMITTER_NAME": "Alice", "GIT_COMMITTER_EMAIL": "alice@example.invalid",
    }
    return subprocess.run(["git", *args], env=env, cwd=root / "client", check=True, timeout=15,
                          capture_output=True).stdout.strip()


def repository_content(owner, root):
    # Direct local push keeps the web fixture independent of Git HTTP and sshd.
    stores = list((root / "repos").glob("*.git"))
    check(len(stores) == 1 and stores[0].stem.isdigit(), "Expected the first numeric bare repository")
    client = root / "client"
    client.mkdir()
    git(root, "init", "--initial-branch=main", "--template=")
    git(root, "remote", "add", "origin", str(stores[0]))
    (client / "README.md").write_text("# Test <project>\n", encoding="utf-8")
    git(root, "add", "README.md")
    git(root, "commit", "-m", "First revision")
    git(root, "branch", "feature/one")
    (client / "docs").mkdir()
    name = "docs/a+b & 1.txt"
    (client / name).write_text("A < B && B > C\n", encoding="utf-8")
    (client / "two\nlines").touch()
    git(root, "add", "--all")
    git(root, "commit", "-m", "Documentation update")
    git(root, "checkout", "-b", "feature/next")
    (client / "review.txt").write_text("Review <file>\n", encoding="utf-8")
    git(root, "add", "review.txt")
    git(root, "commit", "-m", "Ready for review")
    git(root, "push", "origin", "main", "feature/one", "feature/next")

    page = owner.request(PRIVATE)
    check("Test &lt;project&gt;" in page and "управляющим символом" in page, "Tree or README missing")
    check("a+b &amp; 1.txt" in owner.request(PRIVATE + "?path=docs"), "Subdirectory listing missing")
    file = PRIVATE + "/file?" + urlencode({"ref": "main", "path": name})
    page = owner.request(file)
    check("A &lt; B &amp;&amp; B &gt; C" in page, "Escaped source missing")
    check('/editor.js' in page and 'showModal' in owner.request('/editor.js'), "Local editor script missing")
    edit, = [href for href in Controls(page).links if href.startswith(PRIVATE + "/edit?")
             and parse_qs(urlsplit(href).query).get("path") == [name]]
    editor = owner.request(edit)
    check('class="confirm-edit"' in editor and 'name="message"' in editor and '/editor.js' in editor,
          "Editor confirmation missing")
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
    owner.request("/login", login, status=403, origin="null")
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
    home_nav = member.request("/").split("<nav ", 1)[1].split("</nav>", 1)[0]
    check('rf-bell' in home_nav and 'href="/users"' not in home_nav and
          'href="/server-runners"' not in home_nav, "Unexpected account navigation")
    check('href="/settings"' in home_nav and 'rf-gear' in home_nav and
          not any(p in home_nav for p in ("/password", "/tokens", "/mcp-token", "/appearance")),
          "Account settings should have a single sidebar entry")
    check('sessionStorage' in owner.request('/navigation.js'), "Menu script missing")
    profile = owner.request("/profile")
    check('/navigation.js' in profile and '/password' not in profile and 'prefs-form' not in profile,
          "Profile should not duplicate settings")
    for path, field in (("/settings", "key"), ("/tokens", None), ("/mcp-token", "generation"),
                        ("/password", "current"), ("/appearance", "language")):
        page = owner.request(path)
        check('class="settings-tabs"' in page and f'href="{path}" aria-current="page"' in page and
              'href="/settings" aria-current="page"' in page, "Missing active settings tab or section")
        check(f'name="{field}"' in page if field else 'action="/tokens"' in page, "Missing settings control")
    return owner, member


def check_repository_nav(page, owner):
    nav = page.split("<nav ", 1)[1].split("</nav>", 1)[0]
    icons = ["terminal", "notebook", "tag", "issues", "merge", "anvil"]
    if owner:
        icons.append("gear")
    check(nav.count("<a ") == nav.count("<span>") == len(icons) and
          all(nav.count(f'rf-icon rf-{icon}"') == 1 for icon in icons),
          "Each permitted repository section needs a labelled icon")
    check(nav.count('aria-current="page"') == 1, "Missing current repository section")


def projects(owner, member, root):
    new = {"name": "Demo.v1", "visibility": "private"}
    owner.request("/new", dict(new, initial="../invalid"), status=422)
    owner.request("/new", new, redirect=PRIVATE)
    owner.request("/new", new, status=409)
    page = owner.request(PRIVATE)
    check_repository_nav(page, True)
    check(ORIGIN + PRIVATE + ".git" in page and "git@forge.example:alice/Demo.v1.git" in page,
          "Missing clone addresses")
    check("HEAD:main" in page, "Missing first push instructions")
    repository_content(owner, root)
    shared = {"name": "shared", "visibility": "internal", "initial": "stable/current"}
    owner.request("/new", shared, redirect="/alice/shared")
    page = owner.request("/alice/shared")
    check("HEAD:stable/current" in page and "refs/heads/*:refs/heads/*" in page and
          "refs/tags/*:refs/tags/*" in page, "Missing default branch or Forgejo import instructions")
    listing = member.request("/")
    check(PRIVATE not in listing and "/alice/shared" in listing, "Incorrect initial project visibility")
    check("/alice/shared" not in member.request("/mine"), "Mine includes someone else's project")
    member.request("/alice/shared")
    member.request(PRIVATE, status=404)
    member.request(PRIVATE + "/issues", status=404)
    check(PRIVATE in owner.request("/?q=dEmO"), "Repository search lost a case-insensitive match")
    check(PRIVATE not in owner.request("/?q=shared"), "Search returned an unrelated project")


def git_settings(owner, member):
    page = owner.request("/appearance")
    check(page.count('type="radio" name="language"') == 2 and
          page.count('type="radio" name="theme"') == 3, "Missing language or theme switches")
    check('select name="language"' not in page and 'select name="theme"' not in page, "Old preference selects")
    def fixture():
        raw = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + secrets.token_bytes(32)
        return "ssh-ed25519 " + base64.b64encode(raw).decode("ascii")

    form = owner.request("/settings").split('action="/ssh"', 1)[1].split('</form>', 1)[0]
    check(form.index('name="key"') < form.index('class="credential-input"') <
          form.index('name="name"') < form.index('rf-plus'), "SSH key must be above the name and add button")
    one, two = fixture(), fixture()
    owner.request("/ssh", {"name":" ", "key":one}, status=422)
    owner.request("/ssh", {"name":"A <one>", "key":one}, redirect="/settings")
    key_id = Controls(owner.request("/settings")).value("remove")
    owner.request("/ssh", {"name":"Station B", "key":two}, redirect="/settings")
    listing = owner.request("/settings")
    check("A &lt;one&gt;" in listing and "Station B" in listing and one in listing and two in listing,
          "Named SSH keys missing")
    check(listing.count('class="rf-icon rf-trash"') == 2 and 'class="rf-icon rf-plus"' in listing,
          "Key controls must be per row")
    member.request("/ssh", {"remove":key_id}, status=403)
    owner.request("/ssh", {"remove":key_id}, redirect="/settings")
    remaining = owner.request("/settings")
    check(one not in remaining and two in remaining, "Removal affected another SSH key")
    owner.request("/tokens", {"name":" "}, status=422)
    owner.request("/tokens", {"name":"x"*65}, status=422)
    page = owner.request("/tokens", {"name":"Build <team>"})
    secret = readonly_value(page)
    ident = Controls(page).value("remove")
    member.request("/revoke", {"remove":ident}, status=403)
    owner.request("/revoke", {}, status=400)
    owner.request("/revoke", {"remove":ident}, origin=None, status=403)
    listing = owner.request("/tokens")
    check("Build &lt;team&gt;" in listing and secret not in listing, "Expected named, single-display HTTPS token")
    owner.request("/revoke", {"remove":ident}, redirect="/tokens")
    check("Build &lt;team&gt;" not in owner.request("/tokens"), "Named token was not revoked")


def project_generation(owner):
    class MemberForm(HTMLParser):
        def __init__(self):
            super().__init__()
            self.ids = set()

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "form" and attrs.get("method") == "post":
                target = urlsplit(attrs.get("action", ""))
                if target.path == PRIVATE + "/members":
                    ids = parse_qs(target.query).get("repo_id", [])
                    check(len(ids) == 1 and ids[0].isdigit(), "Missing project generation")
                    self.ids.add(ids[0])

    form = MemberForm()
    form.feed(owner.request(PRIVATE + "/members"))
    check(len(form.ids) == 1, "Missing or inconsistent project generation")
    return form.ids.pop()


def project_target(path, generation):
    return path + ("&" if "?" in path else "?") + "repo_id=" + generation


def join(owner, member, role):
    target = project_target(PRIVATE + "/members", project_generation(owner))
    link, token = invitation(owner.request(target, {"role": role}), "/join")
    check(Controls(member.request(link)).value("invite") == token, "Project invite form lost the code")
    member.request("/join", {"invite": token}, redirect=PRIVATE)
    member.request("/join", {"invite": token}, status=403)
    member.request(PRIVATE + "/members", status=403)


def activity(browser, count, email="alice@example.invalid"):
    before = datetime.now(timezone.utc).date()
    page = browser.request("/activity", {"email": email})
    after = datetime.now(timezone.utc).date()
    check(any(f"<p>{day - timedelta(days=83)} — {day} UTC</p>" in page for day in (before, after)),
          "Unexpected 12-week UTC activity interval")
    check(f"<h2>Коммиты · {count}</h2>" in page, "Unexpected visible commit count")
    check("Неполный результат" not in page and page.count('<li class="level') == 84,
          "Incomplete 12-week activity grid")


def start_review(owner, member):
    pulls = PRIVATE + "/pulls"
    item = pulls + "/1"
    target = project_target(pulls, project_generation(owner))
    fields = {"title": "Check <changes>", "head": "feature/next", "base": "main"}
    check('<option value="main" selected>main</option>' in owner.request(pulls), "Wrong default merge target")
    owner.request(target, dict(fields, head="main"), status=409)
    owner.request(target, fields, redirect=item)
    owner.request(target, fields, status=409)
    page = member.request(pulls)
    check("Check &lt;changes&gt;" in page and "Создать запрос" not in page, "Wrong read-only review list")
    page = member.request(item)
    check("+Review &lt;file&gt;" in page and "/merge" not in page and "/comment" not in page,
          "Wrong read-only diff or controls")
    member.request(pulls, fields, status=403)
    member.request(item + "/comment", {"body": "Denied"}, multiline=True, status=403)
    member.request(item + "/merge", {}, status=403)


def discussion(owner, member):
    issues = PRIVATE + "/issues"
    item = issues + "/1"
    board = PRIVATE + "/board"
    issue_index = owner.request(issues)
    check("Новая задача" in issue_index, "Writer cannot create issues")

    class CreateForm(HTMLParser):
        def __init__(self):
            super().__init__()
            self.targets = []
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "form" and attrs.get("method") == "post":
                target = attrs.get("action", "")
                if urlsplit(target).path == issues:
                    self.targets.append(target)

    form = CreateForm()
    form.feed(issue_index)
    check(len(form.targets) == 1, "Missing issue creation form")
    write_issues = form.targets[0]
    ids = parse_qs(urlsplit(write_issues).query).get("repo_id", [])
    check(len(ids) == 1 and ids[0].isdigit(), "Missing project identity")
    write_item = item + "?repo_id=" + ids[0]
    Browser().request(write_issues, {"title": "Anonymous"}, status=403)
    owner.request(write_issues, {"title": "No origin"}, origin=None, status=403)
    owner.request(project_target(issues, str(int(ids[0]) + 1)), {"title": "Stale project"}, status=409)
    owner.request(write_issues, {"title": "Issue <one>", "body": "Первая строка\r\nA & B"},
                  multiline=True, redirect=item)
    page = owner.request(item)
    check("Issue &lt;one&gt;" in page and "Первая строка\r\nA &amp; B" in page,
          "Issue body lost a line break or escaping")
    version = Controls(page).value("version")
    check('class="issue-heading"' in page and 'class="row issue-actions"' in page and
          page.index('rf-trash') < page.index('stage-switch') and 'class="danger-zone"' not in page,
          "Issue controls are not grouped in the header")
    check('aria-label="Удалить задачу"' in page and 'popovertarget="delete-issue"' in page
          and 'popovertargetaction="hide"' in page and Controls(page).value("delete_version") == version,
          "Owner needs a labelled delete control and cancellable confirmation")
    owner.request(write_item, {"delete_version": version, "confirm_number": "2"}, status=422)
    owner.request(write_item, [("body", "one"), ("body", "two")], status=400)
    draft = owner.request(write_item, {"body": "я" * 4100 + "</textarea>"}, multiline=True, status=422)
    check("&lt;/textarea&gt;" in draft, "Invalid comment lost its escaped draft")

    join(owner, member, "read")
    check('class="branch-delete' not in member.request(PRIVATE), "Reader can see branch removal")
    member.request(project_target(PRIVATE + "/explore", ids[0]), {"kind": "delete-branch",
                   "branch": "feature/one", "confirm": "feature/one", "at": "1"*40}, status=403)
    activity(member, 3)
    start_review(owner, member)
    member.request(PRIVATE + "/actions", {"branch": "main", "label": "linux"}, status=403)
    check("Новая задача" not in member.request(issues), "Read-only issue list exposes write controls")
    check('name="stage"' not in member.request(board), "Read-only board exposes write controls")
    read_view = member.request(item)
    check_repository_nav(read_view, False)
    check('name="delete_version"' not in read_view and 'issue-actions' not in read_view,
          "Read-only issue exposes mutation controls")
    member.request(write_issues, {"title": "Denied"}, status=403)
    member.request(write_item, {"body": "Denied"}, status=403)
    member.request(item, {"version": version, "stage": "done"}, status=403)
    join(owner, member, "write")
    writer_view = member.request(item + "?board=1")
    check('issue-actions' in writer_view and 'issue-delete' not in writer_view and
          'name="delete_version"' not in writer_view, "Writer should edit but not delete an issue")
    member.request(write_item, {"delete_version": version, "confirm_number": "1"}, status=403)
    member.request(write_item, {"body": "Review <tag>\r\nLine two"}, multiline=True, redirect=item)
    page = owner.request(item)
    check("Review &lt;tag&gt;\r\nLine two" in page and "<b>bob</b>" in page, "Missing discussion")
    check("Issue &lt;one&gt;" in owner.request("/notifications"), "Missing reply notification")
    check('name="preview"' not in page and 'data-reply="bob"' in page, "Unexpected comment tools")
    stages = [c for c in Controls(page).controls if c.get("name") == "stage"]
    check(len(stages) == 3 and [c["value"] for c in stages if "disabled" in c] == ["todo"], "Stage buttons")
    comment = Controls(page).value("remove_comment")
    member.request(write_item, {"remove_comment": comment}, redirect=item)
    check("Review &lt;tag&gt;" not in owner.request(item), "Comment deletion")
    member.request(write_item, {"version": version, "stage": "doing"}, redirect=item)
    stale = owner.request(write_item, {"version": version, "stage": "done"}, status=409)
    check("В работе" in stale, "Conflict did not show the current column")
    latest = Controls(stale).value("version")
    check(latest != version, "Stale retry version")
    owner.request(write_item + "&board=1", {"version": latest, "stage": "done"}, redirect=board)
    check("Готово" in owner.request(issues), "Board move missing from list")
    page = member.request(board)
    check(page.index("Готово") < page.index("Issue &lt;one&gt;"), "Card in the wrong column")
    member.request(write_item, {"version": Controls(page).value("version"), "stage": "todo"}, redirect=item)
    check("К работе" in owner.request(issues), "Reopening an issue failed")

    version = Controls(owner.request(item)).value("edit_version")
    edit = {"edit_version": version, "title": "Edited <issue>", "body": "New & saved"}
    member.request(write_item, edit, origin="https://other.example", status=403)
    detail = item + "?board=1&before=2&after=0"
    member.request(project_target(detail, ids[0]), edit, multiline=True, redirect=detail)
    draft = owner.request(write_item, dict(edit, body="Stale <draft>"), multiline=True, status=409)
    check("Stale &lt;draft&gt;" in draft and 'name="edit_version"' not in draft, "Unsafe stale issue retry")
    page = owner.request(item)
    check("Edited &lt;issue&gt;" in page and "New &amp; saved" in page and "Stale &lt;draft&gt;" not in page,
          "Issue edit missing or overwritten by a stale submission")


def review(owner, member, root):
    pulls = PRIVATE + "/pulls"
    item = pulls + "/1"
    generation = project_generation(owner)
    base = git(root, "rev-parse", "main").decode()
    head = git(root, "rev-parse", "HEAD").decode()
    page = member.request(item + "?line=1")
    check(base in page and head in page and "/comment?line=1" in page, "Review lost the selected line")
    note = {"body": "Question <diff>\r\nNext line"}
    member.request(project_target(item + "/comment?line=999", generation), note, multiline=True, status=400)
    member.request(project_target(item + "/comment?line=1", generation), note, multiline=True, redirect=item)
    owner.request(project_target(item + "/comment", generation), {"body": "General reply"}, multiline=True, redirect=item)

    (root / "client" / "review.txt").write_text("Changed after review\n", encoding="utf-8")
    (root / "client" / "README.md").write_text("# Revised <project>\n", encoding="utf-8")
    git(root, "commit", "-am", "Revised proposal")
    git(root, "push", "origin", "feature/next")
    latest = git(root, "rev-parse", "HEAD").decode()
    page = owner.request(item)
    check("Строка 1" in page and "Question &lt;diff&gt;\r\nNext line" in page and "General reply" in page,
          "Missing discussion or line reference")
    check(head in page and latest in page and "+Changed after review" in page, "Review did not follow new tip with old context")
    owner.request(project_target(item + "/merge", generation), {}, status=409)
    check(git(root, "ls-remote", "origin", "refs/heads/main").split()[0].decode() == base,
          "Stale merge changed the target")
    updated = pulls + "/2"
    member.request(project_target(pulls, generation), {"title": "Revised", "head": "feature/next", "base": "main"}, redirect=updated)
    check("+Changed after review" in owner.request(updated), "Updated diff missing")
    owner.request(project_target(updated + "/merge", generation), {}, redirect=updated)
    owner.request(project_target(updated + "/merge", generation), {}, redirect=updated)
    check(git(root, "ls-remote", "origin", "refs/heads/main").split()[0].decode() == latest,
          "Target did not fast-forward to the reviewed commit")
    page = owner.request(PRIVATE)
    check("Revised &lt;project&gt;" in page and "Test &lt;project&gt;" not in page, "Stale README after merge")
    snapshot = owner.request(PRIVATE + "?sha=" + base)
    check("Test &lt;project&gt;" in snapshot and "Revised &lt;project&gt;" not in snapshot,
          "Snapshot used the default branch README")
    check("<strong>Влит</strong>" in member.request(updated) and "Revised proposal" in owner.request(PRIVATE + "/commits"),
          "Merged history and review status disagree")
    member.request(project_target(updated + "/comment", generation), note, multiline=True, status=409)
    activity(member, 4)
    git(root, "checkout", "-b", "feature/empty")
    git(root, "commit", "--allow-empty", "-m", "Unchanged tree")
    git(root, "push", "origin", "feature/empty")
    owner.request(project_target(pulls, generation), {"title": "No changes", "head": "feature/empty", "base": "main"}, status=409)


def actions(owner, member, root, server_pid):
    runners = PRIVATE + "/runners"
    runs = PRIVATE + "/actions"
    generation = project_generation(owner)
    post_runners = project_target(runners, generation)
    post_runs = project_target(runs, generation)
    invite = {"action": "invite", "label": "linux", "slots": "1"}
    member.request(runners, status=403)
    member.request(runners, invite, status=403)
    member.request(runs + "?tab=settings", status=403)
    member.request(post_runs, {"op": "explain"}, status=403)
    dashboard = owner.request(runs)
    check("?tab=rules" in dashboard and "?tab=launch" in dashboard and "ci-editor" not in dashboard,
          "Actions dashboard should link to the rule editor")
    check('data-default="main"' in owner.request(runs + "?tab=rules") and
          'name="event"' in owner.request(runs + "?tab=simulate"), "Rules or simulator missing")
    owner.request(post_runs, {"op": "explain"}, redirect=runs + "?tab=settings")
    check('name="enabled" value="1" checked' not in owner.request(runs + "?tab=settings"),
          "Skip explanations stayed enabled")
    owner.request(post_runs, {"op": "explain", "enabled": "1"}, redirect=runs + "?tab=settings")
    check('name="enabled" value="1" checked' in owner.request(runs + "?tab=settings"),
          "Skip explanations stayed disabled")
    enrollment = owner.request(post_runners, invite)
    check('class="primary ci-icon"' in enrollment and 'class="ci-revoke"' in enrollment and
          'value="variable"' not in enrollment, "Runner enrollment or inputs tab missing")
    code = readonly_value(enrollment)
    registration = {"name": "worker-1", "code": code}
    pair = runner_post("register", 200, body=registration)
    token = pair["token"]
    runner_post("register", 403, body=registration)
    runner_post("claim", 403)
    runner_post("claim", 403, token)
    runner_id = Controls(owner.request(runners)).value("id")
    owner.request(post_runners, {"action": "approve", "id": runner_id, "confirmation": token}, status=403)
    owner.request(post_runners, {"action": "approve", "id": runner_id, "confirmation": pair["confirmation"]},
                  redirect=runners)
    from power_cases import check_power, power_cycle
    check_power(owner, member, root, runners, post_runners, runner_id)
    cycle=power_cycle(owner, root, runners, post_runners, runner_id)
    next(cycle)  # idle
    runner_post("claim", 204, token)

    member.request(post_runs, {"branch": "main", "label": "linux"}, redirect=runs + "/1")
    check("В очереди" in owner.request(runs), "Manual run missing from queue")
    next(cycle)  # queued
    job = runner_post("claim", 200, token)
    next(cycle)  # leased
    expected = git(root, "ls-remote", "origin", "refs/heads/main").split()[0].decode()
    check(job == {"id": 1, "attempt": 1, "owner": "alice", "name": "Demo.v1", "branch": "main",
                  "oid": expected, "label": "linux", "env": {}, "secrets": {}}, "Unexpected runner assignment")
    check("Занято 1 из 1" in owner.request(runners), "Runner slot not occupied")
    owner.request(post_runs, {"branch": "main", "label": "linux"}, redirect=runs + "/2")
    runner_post("claim", 204, token)
    owner.request(project_target(runs + "/2", generation), {}, redirect=runs + "/2")
    check("Отменён" in member.request(runs + "/2"), "Second queued run did not stay cancelled")
    lease = "?id=1&attempt=1"
    from live_cases import run_logs, notifications
    notifications(lambda: HTTPConnection(*ADDRESS, timeout=8), owner.cookie, lambda: owner.request(runs))
    run_logs(ADDRESS, owner.cookie, runs, runner_post, token, lease, "Сборка <demo>\n".encode())
    check(next(cycle, "done") == "done", "Controller cycle did not finish")
    runner_post("claim", 204, token)
    page = member.request(runs + "/1")
    check("Успешно" in page and "Сборка &lt;demo&gt;\nDone" in page, "Missing run status or escaped log")
    from scoped_cases import check_scoped
    check_scoped(owner, member, runners, generation, root, post_runs, runner_id, expected)
    owner.request(post_runners, {"action": "variable", "name": "REGION", "value": "lab"}, redirect=runners)
    secret_value = secrets.token_hex(18)
    owner.request(post_runners, {"action": "secret", "name": "DEPLOY", "value": secret_value}, redirect=runners)
    settings = owner.request(runners + "?tab=inputs")
    check(secret_value not in settings and "DEPLOY" in settings, "Secret exposed or absent")
    for database in root.glob("forge.db*"):
        check(secret_value.encode() not in database.read_bytes(), "Plaintext secret reached SQLite")
    secret_id = [c["value"] for c in Controls(settings).controls if c.get("name") == "id"][0]
    form = {"mode": "protected", "revision": expected + ":main", "runner": runner_id, "secret": secret_id}
    member.request(post_runs, form, status=403)
    owner.request(post_runs, dict(form, revision=("0" * 40) + ":main"), status=409)
    owner.request(post_runs, form, redirect=runs + "/3")
    runner_post("claim", 204, token)
    private = runner_post("claim?protected=1", 200, token)
    check(private["id"] == 3 and private["oid"] == expected and private["env"] == {"REGION": "lab"}
          and private["secrets"] == {"DEPLOY": secret_value}, "Protected inputs missing")
    runner_post("log?id=3&attempt=1&offset=0", 409, token, b"forbidden output")
    runner_post("finish?id=3&attempt=1&success=1", 204, token)
    check("forbidden output" not in owner.request(runs + "/3"), "Protected log retained")
    owner.request(post_runners, {"action": "delete", "id": secret_id}, redirect=runners)
    owner.request(post_runs, form, status=409)
    owner.request(post_runners, {"action": "revoke", "id": runner_id}, redirect=runners)
    runner_post("claim", 403, token)

    member.request("/server-runners", status=403)
    for path, number in [("/runners", 4), ("/server-runners", 5)]:
        code = readonly_value(owner.request(path, invite))
        pair = runner_post("register", 200, body={"name": "shared", "code": code})
        worker_id = Controls(owner.request(path)).value("id")
        owner.request(path, {"action": "approve", "id": worker_id, "confirmation": pair["confirmation"]},
                      redirect=path)
        owner.request(post_runs, {"branch": "main", "label": "linux"}, redirect=runs + "/" + str(number))
        if path == "/server-runners":
            runner_post("claim", 204, pair["token"])
            owner.request(post_runners, {"action": "share"}, redirect=runners)
        job = runner_post("claim", 200, pair["token"])
        check(job["id"] == number and job["secrets"] == {} and job["env"] == {"REGION": "lab"},
              "Wrong pool or leaked secret")
        runner_post(f"finish?id={number}&attempt=1&success=1", 204, pair["token"])
        if path == "/server-runners":
            import sys
            import sqlite3
            sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"ci"))
            from scheduler import tick
            db=sqlite3.connect(root/"forge.db")
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            try:
                cfg="triggers: {manual: {}}\njobs: {test: {runner: linux, run: echo}}"
                member.request(post_runs,{"op":"apply","arg":cfg},status=403)
                owner.request(post_runs, {"op": "apply", "arg": ""}, status=422)
                owner.request(post_runs, {"op": "import", "arg": "main\nother"}, status=400)
                owner.request(post_runs, {"op": "apply", "arg": cfg + "\x00"}, status=400)
                owner.request(post_runs, {"op": "apply", "arg": b"invalid\n\xff"}, status=400)
                owner.request(post_runs, [("op", "apply"), ("arg", cfg), ("arg", cfg)], status=400)
                owner.request(post_runs, {"op": "apply", "arg": "x\n" + "x" * 16383}, status=422)
                check(not db.execute("SELECT 1 FROM rf_ci_requests").fetchone(), "Rejected pipeline queued")
                # Browsers submit the textarea first, with CRLF line breaks.
                edited = cfg + "\n# CI + 10% & опции = %0A\n"
                owner.request(post_runs, {"arg": edited.replace("\n", "\r\n"), "op": "apply"}, redirect=runs)
                request = db.execute("SELECT op,arg FROM rf_ci_requests").fetchone()
                check(request and tuple(request) == ("apply", edited), "Multiline editor content changed")
                tick(db, root)
                check("Saved" in owner.request(runs), "Browser pipeline configuration rejected")
                owner.request(post_runs,{"op":"apply","arg":cfg},redirect=runs)
                tick(db,root)
                check("Saved" in owner.request(runs),"Pipeline configuration rejected")
                owner.request(post_runs,{"op":"manual","ref":"main"},redirect=runs)
                tick(db,root)
                runner_post("claim",204,pair["token"])
                assignment=runner_post("claim?pipeline=1",200,pair["token"])
                check(json.loads(assignment["pipeline"])["run"]=="echo","Pipeline assignment missing")
                runner_post(f"finish?id={assignment['id']}&attempt=1&success=1",204,pair["token"])
                tick(db,root)
                check("test success" in owner.request(runs),"Pipeline did not complete")
                from automation_cases import check_automation
                check_automation(owner, post_runs, db, root, pair["token"])
                from files_cases import check_files
                check_files(owner, member, post_runs, db, root, pair["token"], server_pid)
                owner.request(post_runs,{"op":"disable"},redirect=runs)
                tick(db,root)
            finally:
                db.close()
        owner.request(path, {"action": "revoke", "id": worker_id}, redirect=path)


def revoke(owner, member):
    generation = project_generation(owner)
    check("Revised &lt;project&gt;" in member.request(PRIVATE), "Member cannot see updated README")
    owner.request(project_target(PRIVATE + "/members", generation), {"remove": "bob", "confirm_remove": "yes"},
                  redirect=PRIVATE + "/members")
    check("Revised &lt;project&gt;" not in member.request(PRIVATE, status=404), "README leaked after revocation")
    for path in (PRIVATE + "/issues", PRIVATE + "/issues/1", PRIVATE + "/board",
                 PRIVATE + "/pulls", PRIVATE + "/pulls/1", PRIVATE + "/actions/1"):
        member.request(path, status=404)
    member.request(project_target(PRIVATE + "/issues/1", generation), {"body": "After revocation"}, status=404)
    member.request(PRIVATE + "/pulls/1/merge", {}, status=404)
    activity(member, 0)
    check(PRIVATE not in member.request("/"), "Revoked repository is still visible")
    member.request("/alice/shared")
    check(PRIVATE not in member.request("/notifications"), "Revoked event still visible")
    check(PRIVATE not in member.request("/search?q=Demo"), "Search exposed invisible project")
    member.request("/logout", {}, redirect="/login")
    check(not member.cookie, "Logout failed to clear the cookie")
    member.request("/", redirect="/login")


def mcp(owner, member):
    settings = "/mcp-token"
    token = readonly_value(owner.request(settings, {"operation": "issue", "generation": "0"}))
    member_token = readonly_value(member.request(settings, {"operation": "issue", "generation": "0"}))

    def rpc(method, params=None, *, credential=token, expected=200, origin=None):
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if credential:
            headers["Authorization"] = "Bearer " + credential
        if origin is not None:
            headers["Origin"] = origin
        message = {"jsonrpc": "2.0", "id": "test", "method": method}
        if params is not None:
            message["params"] = params
        conn = HTTPConnection(*ADDRESS, timeout=15)
        try:
            conn.request("POST", "/mcp", json.dumps(message), headers)
            reply = conn.getresponse()
            body = reply.read()
            check(reply.status == expected, f"MCP {method}: expected {expected}, got {reply.status}")
            if expected == 200:
                check(reply.getheader("Cache-Control") == "private, no-store", "MCP reply can be cached")
                result = json.loads(body)
                check(result["id"] == "test", "MCP lost the JSON-RPC ID")
                return result["result"]
        finally:
            conn.close()

    rpc("tools/list", credential=None, expected=401)
    rpc("tools/list", origin="https://invalid.example", expected=403)
    hello = rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                               "clientInfo": {"name": "smoke", "version": "1"}})
    check(hello["protocolVersion"] == "2025-11-25", "Wrong MCP version")
    ro = rpc("tools/list")["tools"]
    check({"tree", "pull", "issue", "runs", "manual_help", "board"} <= {t["name"] for t in ro}
          and all(t["annotations"]["readOnlyHint"] for t in ro), "Read-only MCP catalog exposed mutations")
    def call(tool, fields, who=token):
        return rpc("tools/call", {"name":tool, "arguments":fields}, credential=who)
    project = {"owner": "alice", "repo":"Demo.v1"}
    repo = json.loads(call("repository", project)["content"][0]["text"])
    write = dict(project, repo_id=repo["id"])
    check(call("create_issue", dict(write, title="Forbidden")).get("isError"), "Read token mutated the project")
    args = {"owner": "alice", "repo": "Demo.v1", "path": "docs", "branch": "main"}
    listing = rpc("tools/call", {"name": "repositories", "arguments": {}})
    check(any(r["name"] == "Demo.v1" for r in json.loads(listing["content"][0]["text"])["repositories"]),
          "MCP repository listing missing visible repository")
    result = rpc("tools/call", {"name": "tree", "arguments": args})
    check("a+b & 1.txt" in result["content"][0]["text"], "MCP tree read failed")
    prior = rpc("tools/call", {"name": "tree", "arguments": args}, credential=member_token)
    check("a+b & 1.txt" in prior["content"][0]["text"], "MCP did not honor repository membership")
    check("alice/Demo.v1" in call("search", {"query":"Demo"}, member_token)["content"][0]["text"],
          "MCP search missed a visible repository")
    revoke(owner, member)
    after = call("search", {"query":"Demo"}, member_token)
    check(not after["isError"] and "alice/Demo.v1" not in after["content"][0]["text"],
          "MCP search retained a revoked repository")
    denied = rpc("tools/call", {"name": "tree", "arguments": args}, credential=member_token)
    check(denied.get("isError"), "MCP retained access after membership removal")
    current = Controls(owner.request(settings))
    grant = next(c["value"] for c in current.controls if c.get("name") == "generation")
    writer = readonly_value(owner.request(settings, {"operation": "issue_write", "generation": grant}))
    rpc("tools/list", expected=401)
    tools = {t["name"] for t in rpc("tools/list", credential=writer)["tools"]}
    check({"create_issue", "move_issue", "launch_run", "edit_file", "configure_board", "review"} <= tools
          and not any("delete" in name for name in tools), "Unexpected write tools")
    for restricted in ("delete_issue", "delete_repository", "invite_member", "add_user", "get_secret", "remove_runner"):
        blocked = call(restricted, write, writer)
        check(blocked["isError"] and "Скажите" in blocked["content"][0]["text"], "Missing manual instructions")
    picture = {"display":"Alice","bio":"CI profile"}
    for illegal in ("","f","0011","bad!"):
        check(call("update_profile",dict(picture,avatar_hex=illegal),writer)["isError"], "Invalid MCP avatar")
    png = ("89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c02"
           "0000000b4944415478da6364f80f00010501012718e3660000000049454e44ae426082")
    check(not call("update_profile",dict(picture,avatar_hex=png),writer)["isError"], "Profile write")
    check(call("avatar", {"name":"alice"},writer)["content"][0]["text"].lower()==png, "MCP avatar round trip")
    for mode in ("on","off"):
        check(not call("pin_repository",dict(write,mode=mode),writer)["isError"], "MCP pin")
    release = dict(write,name="mcp-test",branch="main",sha=json.loads(result["content"][0]["text"])["commit"],
                   notes="MCP release",filename="build.bin",asset_hex="0100ff")
    check(call("publish_release",dict(release,filename="../file"),writer)["isError"], "Invalid attachment name")
    check(not call("publish_release",release,writer)["isError"], "Publish MCP release")
    asset = call("release_asset",dict(project,name="mcp-test"),writer)
    check(not asset["isError"] and asset["content"][0]["text"].lower()=="0100ff", "MCP attachment round trip")
    bad = dict(write, repo_id=repo["id"]+1, title="Stale")
    check(call("create_issue", bad, writer)["isError"], "Unexpected repository generation accepted")
    new = call("create_issue", dict(write, title="MCP fixture", body="First\nSecond"), writer)
    check(not new["isError"], "Cannot create issue with owner write token")
    num = int(new["content"][0]["text"].lstrip("#"))
    obj = json.loads(call("issue", dict(project,number=num),writer)["content"][0]["text"])
    move = dict(write, number=num, version=obj["version"], stage="doing")
    check(not call("move_issue",move,writer)["isError"], "MCP move")
    check(call("move_issue",move,writer)["isError"], "MCP stale move")
    check(not call("issue_comment",dict(write,number=num,body="Text"),writer)["isError"], "MCP comment")
    for read in ("board","pulls","runs","settings","variables","ci_decisions","releases"):
        check(not call(read,project,writer)["isError"], "MCP read "+read)
    grant = next(c["value"] for c in Controls(owner.request(settings)).controls if c.get("name") == "generation")
    owner.request(settings, {"operation": "revoke", "generation": grant}, redirect=settings)
    rpc("tools/list", credential=writer, expected=401)


def workspace(owner, root):
    generation = project_generation(owner)
    explore = PRIVATE + "/explore"
    def tip(branch):
        return git(root, "ls-remote", "origin", "refs/heads/" + branch).split()[0].decode()
    def change(branch, src, dest, new="", delete=False):
        target = PRIVATE + "/edit?" + urlencode({"ref": branch, "at": tip(branch), "path": src, "repo_id": generation})
        fields = dict(destination=dest, branch=new, content="example: true", message="Edit fixture")
        if delete:
            fields["delete"] = "1"
        return target, fields
    owner.request("/notifications")
    check("README.md" in owner.request(explore + "?mode=files&ref=main&q=README"), "File search")
    check("README.md" in owner.request(explore + "?mode=code&ref=main&q=project"), "Code search")
    check('class="commit-map"' in owner.request(explore+"?mode=graph&ref=main"), "Graph")
    toolbar = owner.request(PRIVATE)
    check(toolbar.count('class="ref-menu" name="repo-tools"') == 2 and
          toolbar.count('class="ref-entry"') == 2, "Branch and tag menus must share one disclosure group")
    check(all(f'rf-icon rf-{icon}"' in toolbar for icon in ("graph", "branch", "new-branch")),
          "Graph, branch picker and branch creation must have distinct icons")
    for kind in ("branch", "tag"):
        dest = "fixture-" + kind
        data = dict(kind=kind, branch="main", at=tip("main"), name=dest)
        owner.request(project_target(explore, generation), data,
                      redirect=PRIVATE + ("/releases" if kind == "tag" else "?ref=" + dest))
        owner.request(project_target(explore, generation), data, status=409)
        ref = ("refs/tags/" if kind == "tag" else "refs/heads/") + dest
        check(git(root, "ls-remote", "origin", ref).split()[0].decode() == data["at"], "Ref target")
    target = project_target(explore, generation)
    name = "fixture-branch"
    old = tip(name)
    remove = dict(kind="delete-branch", branch=name, at=old, confirm=name)
    link, = [url for url in Controls(owner.request(PRIVATE)).links
             if "mode=delete-branch" in url and "ref=" + name + "&" in url]
    check(Controls(owner.request(link)).value("at") == old, "Deletion must bind the displayed tip")
    owner.request(target, dict(remove, confirm="typo"), status=400)
    owner.request(target, dict(remove, branch="main", confirm="main"), status=409)
    owner.request(target, dict(remove, branch="fixture-tag", confirm="fixture-tag"), status=409)
    owner.request(target, remove, status=403, origin=None)
    owner.request(project_target(explore, str(int(generation)+1)), remove, status=403)
    owner.request(target, dict(branch=name, protect="1"), redirect=explore+"?mode=rules")
    check('name="confirm"' not in owner.request(link), "Protected branch must not offer confirmation")
    owner.request(target, remove, status=409)
    owner.request(target, dict(branch=name, protect="0"), redirect=explore+"?mode=rules")
    new = git(root, "commit-tree", "HEAD^{tree}", "-p", old, "-m", "New branch tip").decode()
    git(root, "push", "origin", new + ":refs/heads/" + name)
    owner.request(link, status=409)
    owner.request(target, remove, status=409)
    check(tip(name) == new, "Stale deletion removed a newer commit")
    owner.request(target, dict(remove, at=new), redirect=PRIVATE)
    check(not git(root, "ls-remote", "origin", "refs/heads/" + name) and
          git(root, "ls-remote", "origin", "refs/tags/fixture-tag"), "Wrong ref removed")
    for mode in ("history", "blame"):
        owner.request(explore + "?ref=main&path=README.md&mode=" + mode)
    owner.request(project_target(explore, generation), {"branch":"main", "protect":"1"}, redirect=explore+"?mode=rules")
    owner.request(*change("main", "", "blocked.yml"), multiline=True, status=409)
    owner.request(*change("main", "", "docs/demo.yml", "proposal"), multiline=True, redirect=PRIVATE+"/pulls/3")
    owner.request(project_target(PRIVATE+"/pulls/3/merge", generation), {}, status=409)
    owner.request(*change("proposal", "docs/demo.yml", "renamed.yml"), multiline=True,
                  redirect=PRIVATE + "/file?ref=proposal&path=renamed.yml")
    check(owner.request(explore+"?mode=raw&ref=proposal&path=renamed.yml") == "example: true", "Raw")
    owner.request(*change("proposal", "renamed.yml", "renamed.yml", delete=True), multiline=True,
                  redirect=PRIVATE + "?ref=proposal")
    releases = PRIVATE + "/releases"
    owner.request(project_target(releases,generation), {"tag":"v1.0", "branch":"main:"+tip("main"), "notes":"Fixture release"},
                  multiline=True, redirect=releases)
    check("Fixture release" in owner.request(releases), "Release missing")


def preferences(owner):
    owner.request("/personal", {"display":"A <name>", "bio":"Hello & world"}, multiline=True, redirect="/profile")
    profile = owner.request("/profile")
    check("A &lt;name&gt;" in profile and "Hello &amp; world" in profile, "Profile text lost or not escaped")
    generation = project_generation(owner)
    manage = PRIVATE + "/settings"
    owner.request(manage, {"repo_id":generation, "description":"Project <title>"}, redirect=manage)
    check("Project &lt;title&gt;" in owner.request("/"), "Missing description")
    check(PRIVATE in owner.request("/search?q=Demo"), "Missing search result")
    owner.request(PRIVATE + "/favorite", {"flag":"1","repo_id":generation}, redirect="/")
    check('aria-pressed="true"' in owner.request("/"), "Pin state")
    settings = manage + "/board"
    page = owner.request(settings)
    check('id="board-config"' in page and 'class="settings-tabs repo-tabs"' in page, "Missing board configuration")
    source = unescape(page.split('<textarea name="yaml"',1)[1].split('>',1)[1].split('</textarea>',1)[0])
    current = Controls(page).value("revision")
    data = {"yaml":source, "revision":current}
    owner.request(project_target(settings,generation),data,multiline=True,redirect=settings)
    owner.request(project_target(settings,generation),data,multiline=True,status=409)
    check("fixture-tag" in owner.request(PRIVATE+"/releases?tab=tags"), "Missing tags view")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    binary = parser.parse_args().binary.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="rattleforge-smoke-") as directory:
        root = Path(directory).resolve()
        password = secrets.token_hex(18)
        with running(binary, root, password) as (server_pid, restart):
            owner, member = accounts(password)
            git_settings(owner, member)
            projects(owner, member, root)
            check('name="email"' in owner.request("/activity"), "Activity form missing")
            profile = owner.request("/profile")
            check(365 <= profile.count('<li class="level') <= 371 and 'name="email"' not in profile,
                  "Expected automatic yearly push activity")
            check("По дате отправки через SSH" not in profile and 'class="surface' not in profile,
                  "Profile still contains the legacy panels or SSH notice")
            activity(owner, 3)
            activity(owner, 0, "ALICE@example.invalid")
            activity(member, 0)
            discussion(owner, member)
            review(owner, member, root)
            actions(owner, member, root, server_pid)
            mcp(owner, member)
            workspace(owner, root)
            from history_cases import check_history
            check_history(owner, root)
            preferences(owner)
        from files_cases import check_upgrade
        check_upgrade(root, restart, owner)
    print("RattleForge web smoke checks passed")


if __name__ == "__main__":
    main()
