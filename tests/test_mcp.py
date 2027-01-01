"""MCP account lookup and independent wire checks with synthetic credentials."""
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BINARY = ROOT / "bin/rattleforge"


class McpGrants(unittest.TestCase):
    def test_account_snapshot_and_lifetime(self):
        src = (ROOT / "forge_access/src/mcp_account.rt").read_text()
        verify, check = re.findall(r'query\("([^"]+)"', src.split("pub fn authenticate(", 1)[1]
                                   .split("pub fn writable(", 1)[0])
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE rf_users(id INTEGER PRIMARY KEY);
            CREATE TABLE rf_mcp_account_tokens(id INTEGER PRIMARY KEY, user_id, digest, expires);
            CREATE TABLE rf_mcp_write(credential INTEGER PRIMARY KEY);
            INSERT INTO rf_users VALUES(11),(12);
            INSERT INTO rf_mcp_account_tokens VALUES
              (1,11,'alice',unixepoch()+60),(2,12,'bob',unixepoch()+60);
            INSERT INTO rf_mcp_write VALUES(1);
        """)
        self.assertEqual(db.execute(verify, ("alice",)).fetchall(), [(1, 11, 1)])
        self.assertEqual(db.execute(verify, ("bob",)).fetchall(), [(2, 12, 0)])
        self.assertEqual(db.execute(check, (1, 11)).fetchall(), [(1,)])
        self.assertEqual(db.execute(check, (1, 12)).fetchall(), [])
        db.execute("DELETE FROM rf_mcp_write")
        self.assertEqual(db.execute(verify, ("alice",)).fetchall(), [(1, 11, 0)])
        db.execute("UPDATE rf_mcp_account_tokens SET expires=unixepoch() WHERE id=1")
        db.execute("DELETE FROM rf_mcp_account_tokens WHERE id=2")
        for key, ids in (("alice", (1, 11)), ("bob", (2, 12))):
            self.assertEqual(db.execute(verify, (key,)).fetchall(), [])
            self.assertEqual(db.execute(check, ids).fetchall(), [])


    def test_read_only_snapshot_preserves_scope_and_page_boundary(self):
        src = (ROOT / "forge_access/src/mcp_account.rt").read_text()

        def statement(method):
            return re.search(r'a\.query\("([^"]+)"', src.split("pub fn " + method + "(", 1)[1])[1]

        page, item, writable = map(statement, ("repos", "repo", "writable"))
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE rf_users(id INTEGER PRIMARY KEY);
            CREATE TABLE rf_visible(viewer_id INTEGER, id INTEGER, owner, name, private);
            CREATE TABLE rf_mcp_account_tokens(id INTEGER PRIMARY KEY, user_id, expires);
            CREATE TABLE rf_mcp_write(credential INTEGER PRIMARY KEY);
            INSERT INTO rf_users VALUES(11),(12);
            INSERT INTO rf_mcp_account_tokens VALUES
              (1,11,unixepoch()+60),(2,12,unixepoch()+60);
            INSERT INTO rf_mcp_write VALUES(1);
            INSERT INTO rf_visible VALUES(12,1,'bob','private',1);
        """)
        db.executemany("INSERT INTO rf_visible VALUES(?,?,'alice',?,1)",
                       [(11, n, f"repo{n}") for n in range(2, 54)])
        db.execute("PRAGMA query_only=ON")
        self.assertEqual(db.execute(item, (1, 11, "bob", "private")).fetchall(), [])
        self.assertEqual(db.execute(item, (1, 12, "bob", "private")).fetchall(), [])
        self.assertEqual(db.execute(item, (2, 12, "bob", "private")).fetchall(),
                         [(1, "bob", "private", 1)])
        self.assertEqual(db.execute(writable, (2, 12)).fetchall(), [(0,)])
        self.assertEqual(db.execute(writable, (1, 12)).fetchall(), [])
        first = db.execute(page, (11, 0, 1, 11)).fetchall()
        self.assertEqual([r[0] for r in first], list(range(2, 53)))
        follow = db.execute(page, (11, first[49][0], 1, 11)).fetchall()
        self.assertEqual([r[0] for r in follow], [52, 53])
        self.assertEqual(db.execute(page, (11, 53, 1, 11)).fetchall(), [(None,) * 4])
        self.assertEqual(db.execute(page, (12, 0, 1, 12)).fetchall(), [])
        db.execute("PRAGMA query_only=OFF")
        db.execute("UPDATE rf_mcp_account_tokens SET expires=unixepoch() WHERE id=2")
        self.assertEqual(db.execute(item, (2, 12, "bob", "private")).fetchall(), [])
        self.assertEqual(db.execute(page, (12, 0, 2, 12)).fetchall(), [])
        self.assertEqual(db.execute(writable, (2, 12)).fetchall(), [])


@unittest.skipUnless(sys.platform == "linux" and BINARY.is_file(), "needs the Linux server")
class McpWire(unittest.TestCase):
    def test_negotiation_and_arguments(self):
        from smoke import ADDRESS, Browser, ORIGIN, readonly_value, running

        def post(body, status=200, **extra):
            connection = HTTPConnection(*ADDRESS, timeout=15)
            try:
                payload = body if isinstance(body, str) else json.dumps(body)
                connection.request("POST", "/mcp", payload.encode(), headers={
                    "Authorization": "Bearer " + token, "Content-Type": "application/json",
                    "Origin": ORIGIN, **extra})
                reply = connection.getresponse()
                data = reply.read()
                self.assertEqual(reply.status, status)
                self.assertEqual(reply.getheader("Cache-Control"), "private, no-store")
                if status != 200:
                    self.assertFalse(data)
                    return None
                return json.loads(data)
            finally:
                connection.close()

        password = secrets.token_hex(18)
        with tempfile.TemporaryDirectory() as root, running(BINARY, Path(root).resolve(), password):
            owner = Browser()
            owner.request("/login", {"name": "alice", "password": password}, redirect="/")
            token = readonly_value(owner.request("/mcp-token", {"operation": "issue", "generation": "0"}))
            message = {"jsonrpc": "2.0", "id": -17, "method": "ping"}
            for version in ("2025-03-26", "2025-06-18", "2025-11-25"):
                init = dict(message, method="initialize", params={
                    "clientInfo": {"name": "probe", "version": "1"}, "capabilities": {},
                    "protocolVersion": version})
                hello = post(init)["result"]
                self.assertEqual(hello["protocolVersion"], version)
                self.assertEqual(hello["serverInfo"], {"name": "RattleForge", "version": "0.1.1"})
                post({"jsonrpc": "2.0", "method": "notifications/initialized"}, 202)
                self.assertEqual(post(message, **{"MCP-Protocol-Version": version})["id"], -17)
            for ident in ('тест"\\', "x" * 510, -(2**63), 2**63 - 1):
                self.assertEqual(post(dict(message, id=ident))["id"], ident)
            for ident in (None, True, 2**63, "x" * 511):
                post(dict(message, id=ident), 400)
            post(dict(message, params={"many": [0] * 8193}), 400)
            post(dict(message, params={"deep": json.loads("[" * 33 + "]" * 33)}), 400)
            read = post(dict(message, method="tools/list"))["result"]["tools"]
            self.assertEqual(len(read), 30)
            self.assertTrue(all(tool["inputSchema"]["additionalProperties"] is False for tool in read))
            for invalid in ({"after": "0"}, {"after": None}, {"unexpected": True}, {"after": -1}):
                request = dict(message, method="tools/call", params={"name": "repositories", "arguments": invalid})
                self.assertTrue(post(request)["result"]["isError"])
            duplicate = (r'{"jsonrpc":"2.0","method":"tools/call","id":9,"params":'
                         r'{"name":"repositories","arguments":{"after":0,"\u0061fter":1}}}')
            self.assertTrue(post(duplicate)["result"]["isError"])
            listing = post(dict(message, method="tools/call", params={"name": "repositories"}))["result"]
            self.assertFalse(listing["isError"])
            self.assertEqual(json.loads(listing["content"][0]["text"])["repositories"], [])
