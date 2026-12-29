"""Run with python3 -B ci/test_board.py. No server, worker or deployment needed."""
from pathlib import Path
import re
import sqlite3
import unittest

import board


class BoardTests(unittest.TestCase):
    def setUp(self):
        db = self.db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE rf_users(id INTEGER PRIMARY KEY);
        CREATE TABLE rf_repos(id INTEGER PRIMARY KEY,ready INTEGER);
        CREATE TABLE rf_pulls(repo_id,number,head_ref,merged,closed);
        CREATE TABLE rf_issues(repo_id INTEGER,number INTEGER,version INTEGER,PRIMARY KEY(repo_id,number));
        CREATE TABLE rf_ci(repo,revision,config);
        CREATE TABLE rf_ci_pipes(id INTEGER PRIMARY KEY,repo,revision,event,ref,oid,pr,plan,status);
        CREATE TABLE rf_ci_jobs(pipe,run);
        CREATE TABLE rf_run_state(id INTEGER PRIMARY KEY,repo_id,branch,oid,status);
        INSERT INTO rf_repos VALUES(11,1);
        INSERT INTO rf_issues VALUES(11,1,1);
        INSERT INTO rf_ci VALUES(11,1,'active');
        """)
        src = (Path(__file__).parent.parent / "forge_work/src/schema.rt").read_text()
        for sql in re.findall(r'"(CREATE TABLE rf_(?:board_\w+|issue_state)[^"]+)"', src):
            db.execute(sql)
        db.executescript("""
        INSERT INTO rf_issue_state(repo_id,number,stage) VALUES(11,1,'todo');
        INSERT INTO rf_board_config(repo,revision) VALUES(11,1);
        INSERT INTO rf_board_stages VALUES(11,0,'todo','',0),(11,1,'doing','',0),
            (11,2,'check','CI',0),(11,3,'review','Review',0),(11,4,'done','',1);
        INSERT INTO rf_board_links(repo,issue,branch,pr,oid,run_floor,pipe_floor)
            VALUES(11,1,'topic/task',0,'a',5,9);
        """)
        self.tip = "a"
        self.calls = 0

    def git(self,path,*args):
        self.calls += 1
        self.assertEqual(path, Path("/data/repos/11.git"))
        return f"refs/heads/topic/task {self.tip}\n".encode() if self.tip else b""

    def rule(self,event,target,source="any"):
        self.db.execute("""INSERT INTO rf_board_rules
            VALUES(11,(SELECT count(*) FROM rf_board_rules),?,?,?)""",(event,source,target))

    def step(self,stage,version):
        self.db.commit()
        board.tick(self.db, Path("/data"), self.git)
        actual = self.db.execute("""SELECT s.stage,i.version FROM rf_issues i
            JOIN rf_issue_state s USING(repo_id,number)""").fetchone()
        self.assertEqual(tuple(actual), (stage,version))

    def link_pr(self):
        self.db.execute("INSERT INTO rf_pulls VALUES(11,2,'topic/task',0,0)")
        self.db.execute("UPDATE rf_board_links SET pr=2")

    def test_idle_push_and_closed_wildcard(self):
        self.step("todo",1)
        self.assertEqual(self.calls,0)
        self.rule("push","check")
        self.rule("push","doing","todo")
        self.step("todo",1)
        self.tip="b"
        self.step("doing",2)
        self.step("doing",2)
        self.tip="c"
        self.step("check",3)
        self.db.execute("UPDATE rf_issue_state SET stage='done'")
        self.tip="d"
        self.step("done",3)
        self.tip=""
        self.step("done",3)
        self.db.execute("UPDATE rf_issue_state SET stage='todo'")
        self.tip="e"
        self.step("todo",3)

    def test_link_then_merge_or_close_is_terminal(self):
        self.link_pr()
        self.rule("pr_opened","review")
        self.rule("pr_merged","done")
        self.rule("pr_closed","todo")
        self.step("review",2)
        self.step("review",2)
        self.db.execute("UPDATE rf_pulls SET merged=1")
        self.tip=""
        self.step("done",3)
        self.db.execute("UPDATE rf_issue_state SET stage='todo'")
        self.step("todo",3)
        self.assertEqual(self.calls,0)

    def test_enabling_automation_keeps_existing_cards_in_place(self):
        self.link_pr()
        self.rule("pr_opened","review")
        self.rule("push","check")
        self.rule("pr_merged","done")
        self.db.execute("UPDATE rf_board_links SET linked=2")
        self.tip="b"
        self.step("todo",1)
        self.step("todo",1)
        self.tip="c"
        self.step("check",2)
        self.db.execute("UPDATE rf_pulls SET merged=1")
        self.step("done",3)

    def test_closed_pr_does_not_emit_merge(self):
        self.link_pr()
        self.rule("pr_merged","done")
        self.rule("pr_closed","doing")
        self.db.execute("UPDATE rf_pulls SET closed=1")
        self.step("doing",2)

    def test_short_run_can_start_and_finish_in_one_poll(self):
        self.rule("ci_started","check")
        self.rule("ci_success","review","check")
        self.db.execute("INSERT INTO rf_run_state VALUES(6,11,'topic/task','a','queued')")
        self.step("todo",1)
        self.db.execute("UPDATE rf_run_state SET status='success'")
        self.step("review",2)
        self.step("review",2)

    def test_edges_match_current_revision_head_and_full_pipeline(self):
        self.link_pr()
        self.rule("push","doing")
        self.rule("ci_started","check")
        self.rule("ci_success","review","check")
        self.rule("ci_failed","todo")
        self.rule("pr_merged","done")
        self.db.executescript("""
        INSERT INTO rf_run_state VALUES(5,11,'topic/task','a','success'),
            (6,11,'topic/task','old','success'),(7,12,'topic/task','a','success');
        INSERT INTO rf_ci_pipes VALUES(9,11,1,'push','topic/task','a',0,'{}','success'),
            (10,11,1,'pull_request','topic/task','a',3,'{}','success'),
            (11,11,0,'push','topic/task','a',0,'{}','success'),
            (12,11,1,'manual','topic/task','a',0,'{"historical":true}','success');
        """)
        self.step("todo",1)
        self.db.executescript("""
        INSERT INTO rf_run_state VALUES(8,11,'topic/task','a','success');
        INSERT INTO rf_ci_jobs VALUES(13,8);
        INSERT INTO rf_ci_pipes VALUES(13,11,1,'pull_request','topic/task','a',2,'{}','active');
        """)
        self.step("check",2)
        self.step("check",2)
        self.db.execute("UPDATE rf_ci_pipes SET status='success' WHERE id=13")
        self.step("review",3)
        self.tip="b"
        self.step("doing",4)
        self.tip="a"
        self.step("doing",4)
        self.db.execute("INSERT INTO rf_run_state VALUES(9,11,'topic/task','a','failed')")
        self.step("todo",5)
        self.db.execute("INSERT INTO rf_run_state VALUES(10,11,'topic/task','a','success')")
        self.step("review",6)
        self.db.execute("UPDATE rf_pulls SET merged=1")
        self.tip=""
        self.step("done",7)
        self.step("done",7)


if __name__ == "__main__":
    unittest.main()
