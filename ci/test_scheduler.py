import datetime
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import unittest
from planner import cron, matches, parse, plan
from scheduler import tick

RULES="""
triggers:
  push: {branches: [main, "dev/**"]}
  pull_request: {target: main}
  manual: {inputs: [REGION]}
  tag: {pattern: "v*"}
  pipeline: {after: tag}
required: [test]
parallel: 2
jobs:
  test: {runner: linux, run: echo}
  lint: {runner: linux, run: lint}
  build: {runner: docker, needs: [test,lint], run: build}
  deploy: {runner: linux, needs: [build], on: [tag], approval: required, run: deploy}
"""


class Cases(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.db=db=sqlite3.connect(":memory:")
        db.row_factory=sqlite3.Row
        self.addCleanup(db.close)
        db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE rf_repos(id INTEGER PRIMARY KEY,owner_id,ready);
        INSERT INTO rf_repos VALUES(1,1,1);
        CREATE TABLE rf_pulls(repo_id,number,head_ref,base_ref,merged,head_oid,closed DEFAULT 0);
        CREATE TABLE rf_runs(id INTEGER PRIMARY KEY,repo_id,author_id,branch,oid,label,state DEFAULT 'queued',lease_until,secret_id,target,attempt DEFAULT 1,runner_id);
        CREATE TABLE rf_run_attempts(run_id,attempt,runner_id,log);
        CREATE VIEW rf_run_state AS SELECT *,state AS status FROM rf_runs;
        """)
        src=(Path(__file__).parent.parent/"forge_actions/src/pipelines.rt").read_text()
        for sql in re.findall('"([ ]*CREATE [^"]+)"',src):
            db.execute(sql)
        self.repo=self.root/"repos/1.git"
        self.repo.mkdir(parents=True)
        self.git("init","-q","-b","main")
        self.git("commit","--allow-empty","-qm","start")
        self.send("apply",RULES)
        self.assertEqual(self.msg(),"Saved")

    def git(self,*args):
        return subprocess.check_output(["git","--git-dir=.","--work-tree=.","-c","user.name=test","-c","user.email=t@example.org",*args],cwd=self.repo).decode().strip()

    def msg(self):
        return self.db.execute("SELECT message FROM rf_ci").fetchone()[0]

    def send(self,op,arg):
        self.db.execute("INSERT INTO rf_ci_requests(repo,owner,op,arg) VALUES(1,1,?,?)",(op,str(arg)))
        self.step()

    def step(self):
        self.db.commit()
        tick(self.db,self.root)

    def test_rules(self):
        self.assertTrue(matches("**/*.rt","main.rt"))
        self.assertFalse(matches("dev/*","dev/a/b"))
        self.assertTrue(cron("*/5 1 * * 1",datetime.datetime(2025,1,6,1,5)))
        self.assertFalse(plan(parse(RULES),"push","main",open_pr=True)[0])
        self.assertRaises(ValueError,parse,RULES.replace("run: echo","needs: [build], run: echo"))
        self.assertRaises(ValueError,parse,RULES.replace("run: echo","run: echo, run: duplicate"))
        self.send("simulate",json.dumps(dict(event="push",ref="main")))
        self.assertIn("build",self.msg())
        self.assertEqual(self.db.execute("SELECT count(*) FROM rf_runs").fetchone()[0],0)

    def test_retry(self):
        self.send("manual",'{"ref":"main","inputs":{"REGION":"eu"}}')
        db=self.db
        self.assertEqual(db.execute("SELECT count(*) FROM rf_runs").fetchone()[0],2)
        db.execute("UPDATE rf_runs SET state=CASE WHEN id=1 THEN 'failed' ELSE 'success' END")
        self.step()
        self.send("retry",1)
        self.assertEqual(db.execute("SELECT count(*) FROM rf_runs").fetchone()[0],3)
        db.execute("UPDATE rf_runs SET state='success'")
        self.step()
        self.assertEqual(db.execute("SELECT label FROM rf_runs WHERE id=4").fetchone()[0],"docker")
        self.send("cancel",1)
        self.assertEqual(db.execute("SELECT state FROM rf_runs WHERE id=4").fetchone()[0],"cancelled")

    def test_pr(self):
        self.git("switch","-qc","dev/a")
        self.git("commit","--allow-empty","-qm","change")
        db=self.db
        db.execute("INSERT INTO rf_pulls VALUES(1,1,'dev/a','main',0,?,0)",(self.git("rev-parse","HEAD"),))
        self.step()
        self.assertEqual([x[0] for x in db.execute("SELECT event FROM rf_ci_pipes")],["pull_request"])
        self.git("commit","--allow-empty","-qm","change again")
        self.step()
        self.assertEqual(db.execute("SELECT count(*) FROM rf_runs WHERE state='cancelled'").fetchone()[0],2)

    def test_skip(self):
        self.git("branch","wip")
        self.step()
        db=self.db
        self.assertEqual(db.execute("SELECT reason FROM rf_ci_decisions").fetchone()[0],"ref does not match")
        db.execute("INSERT INTO rf_ci_preferences VALUES(1,0)")
        db.execute("INSERT INTO rf_pulls VALUES(1,1,'wip','main',0,?,1)",(self.git("rev-parse","HEAD"),))
        self.git("branch","wip2")
        self.step()
        self.assertEqual(db.execute("SELECT count(*) FROM rf_ci_decisions").fetchone()[0],1)
        self.assertEqual(db.execute("SELECT count(*) FROM rf_runs").fetchone()[0],0)

    def test_benchmarks(self):
        cfg="""
        triggers: {manual: {}}
        jobs:
          speed: {runner: linux, run: ./measure}
          next: {runner: linux, run: build, needs: [speed]}
        benchmarks:
          job: speed
          baseline: main
          repeats: 3
          results: test.json
          on_regression: fail
          metrics: {rps: {better: higher, tolerance: 2%}}
        """
        for bad in ["../test.json","/file.json","a.txt"]:
            self.assertRaises(ValueError,parse,cfg.replace("test.json",bad))
        self.send("apply",cfg)
        self.assertEqual(self.msg(),"Saved")
        self.git("branch","feature")
        db=self.db
        def finish(branch,runner,values,outcome,verdict):
            self.send("manual",json.dumps({"ref":branch}))
            rid=db.execute("SELECT max(run) FROM rf_bench_pending").fetchone()[0]
            self.assertIsNotNone(rid)
            ctx=dict(model="Test",arch="x86_64",kernel="test",match="a"*64,cpu=180,memory=512,cpus=4)
            log="".join("RF_SAMPLE "+json.dumps(dict(rps=x))+"\n" for x in values)+"RF_CONTEXT "+json.dumps(ctx)+"\n"
            db.execute("INSERT INTO rf_run_attempts VALUES(?,1,?,?)",(rid,runner,log))
            db.execute("UPDATE rf_runs SET state='success',runner_id=? WHERE id=?",(runner,rid))
            self.step()
            self.assertEqual(db.execute("SELECT state FROM rf_runs WHERE id=?",(rid,)).fetchone()[0],outcome)
            self.assertEqual(db.execute("SELECT verdict FROM rf_bench_reports WHERE run=?",(rid,)).fetchone()[0],verdict)
            self.assertEqual(db.execute("SELECT count(*) FROM rf_bench_pending").fetchone()[0],0)
            if outcome=="failed":
                self.assertEqual(db.execute("SELECT max(id) FROM rf_runs").fetchone()[0],rid)
            db.execute("UPDATE rf_runs SET state='success' WHERE state='queued'")
            self.step()
        finish("main",1,[90,100,999],"success","first")
        finish("feature",1,[98,98,98],"success","ok")
        finish("feature",1,[97,97,999],"failed","fail")
        finish("feature",2,[1,1,1],"success","different")
        finish("feature",1,[1,1],"failed","invalid")

    def test_tag(self):
        self.git("tag","v1")
        self.step()
        for _ in range(2):
            self.db.execute("UPDATE rf_runs SET state='success'")
            self.step()
        self.assertEqual(self.db.execute("SELECT status FROM rf_ci_pipes").fetchone()[0],"approval")
        self.send("approve",1)
        self.db.execute("UPDATE rf_runs SET state='success'")
        self.step()
        self.assertEqual(self.db.execute("SELECT event FROM rf_ci_pipes WHERE id=2").fetchone()[0],"pipeline")

    def test_import_and_pin(self):
        old=self.git("rev-parse","HEAD")
        # Use a normal work tree for an additional commit in this fixture.
        self.git("commit","--allow-empty","-qm","revision")
        self.send("apply",RULES)
        self.send("manual",json.dumps(dict(ref="main",sha=old)))
        self.assertEqual(self.db.execute("SELECT oid FROM rf_runs").fetchone()[0],old)
        self.send("apply","jobs: {}")
        self.assertIn("Rejected",self.msg())
        self.assertEqual(self.db.execute("SELECT revision FROM rf_ci").fetchone()[0],2)

    def test_template_and_filters(self):
        doc=parse("extends: server/linux\nparallel: 1",{"server/linux":parse(RULES)})
        self.assertEqual(doc["parallel"],1)
        self.assertFalse(plan(doc,"tag","beta")[0])
        doc["triggers"]["push"]["paths"]=["src/**"]
        self.assertFalse(plan(doc,"push","main",["README"])[0])
        self.assertTrue(plan(doc,"push","main",["src/main.rt"])[0])
        self.assertRaises(ValueError,plan,doc,"manual","main",params={"OTHER":"x"})

    def test_secret_requires_approval(self):
        doc=parse("protected_tags: ['v*']\nenvironments: [prod]\n"+RULES.replace(
            "approval: required","environment: prod, secret: 1, target: 3"))
        self.assertTrue(plan(doc,"tag","v1")[0]["deploy"]["approval"])
        doc["triggers"]["tag"]["pattern"]="**"
        self.assertNotIn("deploy",plan(doc,"tag","dev")[0])
