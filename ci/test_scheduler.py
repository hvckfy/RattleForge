import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from planner import cron, matches, parse, plan
from scheduler import deployment_grants, parse_grants, pipeline_variables, tick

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

DEPLOY = """
triggers: {tag: {pattern: '**'}}
environments: [prod]
protected_tags: ['v*']
jobs:
  deploy:
    runner: dedicated
    on: [tag]
    environment: prod
    approval: trusted
    secrets: [4,8]
    target: 3
    run: "sh deploy.sh"
"""

PUBLISH = """
triggers: {tag: {pattern: '**'}}
environments: [prod]
protected_tags: ['v*']
jobs:
  package: {runner: builder, run: build, artifacts: [dist]}
  publish:
    needs: [package]
    runner: dedicated
    on: [tag]
    environment: prod
    approval: required
    api_scope: release
    import_artifacts: true
    target: 3
    run: "sh publish.sh"
"""

FLOWS = """
triggers: {manual: {}}
required: [first]
templates:
  make: {runner: linux, run: "sh build.sh", outputs: [BUILD]}
workflows:
  package:
    inputs: [MODE]
    jobs:
      compile: {extends: make}
      pack: {runner: linux, needs: [compile], from: {SOURCE: compile.BUILD}, run: pack, outputs: [FILE]}
    outputs: {NAME: pack.FILE}
jobs:
  prep: {runner: linux, run: prepare}
  first: {uses: package, needs: [prep], with: {MODE: debug}}
  second: {uses: package, with: {MODE: release}}
  deliver: {runner: linux, needs: [first,second], from: {A: first.NAME, B: second.NAME}, run: publish}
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
        CREATE TABLE rf_runners(id INTEGER PRIMARY KEY,digest);
        INSERT INTO rf_runners VALUES(3,'registered');
        CREATE TABLE rf_pulls(repo_id,number,head_ref,base_ref,merged,head_oid,closed DEFAULT 0);
        CREATE TABLE rf_runs(id INTEGER PRIMARY KEY,repo_id,author_id,branch,oid,label,state DEFAULT 'queued',lease_until,secret_id,target,attempt DEFAULT 1,runner_id);
        CREATE TABLE rf_run_attempts(run_id,attempt,runner_id,log,PRIMARY KEY(run_id,attempt));
        CREATE TABLE rf_action_inputs(id INTEGER PRIMARY KEY,repo_id,plain,name TEXT NOT NULL);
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

    def statuses(self, pid=1):
        return dict(self.db.execute("""SELECT j.name,coalesce(q.status, j.status) FROM rf_ci_jobs j
            LEFT JOIN rf_run_state q ON j.run=q.id WHERE j.pipe=?""", (pid,)))

    def start(self, policy, ref="main"):
        self.send("apply", policy)
        self.assertEqual(self.msg(), "Saved")
        self.send("manual", json.dumps({"ref": ref}))
        self.assertEqual(self.msg(), "Queued")

    def test_conditions_approval_and_retry(self):
        self.start("""
        triggers: {manual: {}}
        jobs:
          clean: {runner: linux, needs: [build, report], when: always, run: tidy}
          report: {runner: linux, needs: [compile], when: failure, run: explain}
          build: {runner: linux, needs: [compile], approval: true, run: build}
          compile: {runner: linux, run: test}
        """)
        db = self.db
        db.execute("UPDATE rf_runs SET state='failed'")
        self.step()
        self.assertEqual(self.statuses(), dict(compile="failed", report="queued", build="skipped", clean="waiting"))
        db.execute("UPDATE rf_runs SET state='success' WHERE state='queued'")
        self.step()
        self.assertEqual(self.statuses()["clean"], "queued")
        db.execute("UPDATE rf_runs SET state='success' WHERE state='queued'")
        self.step()
        self.assertEqual(db.execute("SELECT status FROM rf_ci_pipes").fetchone()[0], "failed")
        self.send("retry", 1)
        self.assertEqual(self.statuses(), dict(compile="queued", report="waiting", build="approval", clean="waiting"))
        db.execute("UPDATE rf_runs SET state='success' WHERE state='queued'")
        self.step()
        self.assertEqual(self.statuses()["report"], "skipped")
        self.send("approve", 1)
        self.assertEqual(self.statuses()["build"], "queued")
        self.send("cancel", 1)
        self.assertEqual(self.statuses()["clean"], "cancelled")
        self.step()
        self.assertEqual(db.execute("SELECT count(*) FROM rf_runs WHERE state='queued'").fetchone()[0], 0)

    def test_condition_filter_and_matrix(self):
        policy = """
        required: [build]
        triggers: {manual: {}, pull_request: {}}
        templates:
          common: {runner: "${OS}", run: "echo $RF_PARAM_OS", timeout: 7200, memory: 8192}
        jobs:
          build:
            extends: common
            matrix: {OS: [linux, windows, macos], ARCH: [x64, arm64]}
          pack: {runner: linux, needs: [build], run: package}
          skipped: {runner: linux, if: {ref: "dev/**"}, run: noop}
        """
        self.start(policy)
        db = self.db
        required = db.execute("SELECT required FROM rf_ci").fetchone()[0].split(",")
        self.assertEqual(len(required), 6)
        self.assertEqual(set(self.statuses()) - {"pack"}, set(required))
        self.assertEqual(list(self.statuses().values()).count("queued"), 4)
        build = db.execute("""SELECT r.label, j.spec FROM rf_ci_jobs j JOIN rf_runs r ON r.id=j.run
                                WHERE name='build.windows.arm64'""").fetchone()
        self.assertEqual(build[0], "windows")
        spec = json.loads(build[1])
        self.assertEqual(spec["inputs"], {"OS":"windows", "ARCH":"arm64"})
        self.assertEqual(spec["timeout"], 7200)
        self.assertEqual(spec["memory"], 8192)
        self.assertEqual(spec["run"], "echo $RF_PARAM_OS")
        db.execute("UPDATE rf_runs SET state='success'")
        self.step()
        self.assertEqual(self.statuses()["pack"], "waiting")
        db.execute("UPDATE rf_runs SET state='success'")
        self.step()
        self.assertEqual(self.statuses()["pack"], "queued")
        for bad in (policy.replace("OS: [linux", "OS: [linux, linux"),
                    policy.replace("OS: [linux", "OS: [x, y, z, a, b, c, d, e, f, g, h, i, j, k, linux"),
                    policy.replace("${OS}", "${BAD}"), policy.replace("7200", "86401"),
                    policy.replace("needs: [build]", "needs: [pack]")):
            with self.assertRaises(ValueError):
                parse(bad)

    def test_input_filter(self):
        doc = parse("""
        triggers: {manual: {inputs: [REGION]}}
        jobs:
          sync: {runner: linux, run: go, if: {inputs: {REGION: "eu-*"}}}
        """)
        self.assertEqual(set(plan(doc, "manual", "main", params={"REGION":"eu-2"})[0]), {"sync"})
        self.assertFalse(plan(doc, "manual", "main")[0])
        self.assertFalse(plan(doc, "manual", "main", params={"REGION":"us-1"})[0])

    def test_workflow_instances_are_isolated_and_export_only_named_outputs(self):
        self.start(FLOWS)
        db = self.db
        self.assertEqual(db.execute("SELECT required FROM rf_ci").fetchone()[0],"first.compile,first.pack")
        self.assertEqual(self.statuses()["first.compile"],"waiting")
        def finish(name, inputs, line):
            run, spec = db.execute("SELECT run,spec FROM rf_ci_jobs WHERE name=?",(name,)).fetchone()
            self.assertEqual(json.loads(spec)["inputs"], inputs)
            db.execute("INSERT INTO rf_run_attempts VALUES(?,1,1,?)",(run,line))
            db.execute("UPDATE rf_runs SET state='success' WHERE id=?",(run,))
            self.step()
        finish("second.compile", {"MODE":"release"}, "RF_OUTPUT BUILD=B")
        finish("second.pack", {"MODE":"release","SOURCE":"B"}, "RF_OUTPUT FILE=release.zip")
        self.assertEqual(self.statuses()["deliver"], "waiting")
        finish("prep", {}, "")
        finish("first.compile", {"MODE":"debug"}, "RF_OUTPUT BUILD=A")
        finish("first.pack", {"MODE":"debug","SOURCE":"A"}, "RF_OUTPUT FILE=debug.zip")
        finish("deliver", {"A":"debug.zip","B":"release.zip"}, "")
        self.assertEqual(db.execute("SELECT status FROM rf_ci_pipes").fetchone()[0],"success")
        for before, after in (("first.NAME","first.pack.FILE"), ("first.NAME","first.FILE"),
                              ("MODE: debug","F: debug"), ("uses: package","uses: missing"),
                              ("pack.FILE","pack.UNSET"), ("run: pack","run: pack, uses: package"),
                              ("needs: [prep]","needs: [first]"), ("needs: [compile]","needs: [prep]"),
                              ("runner: linux, run: prepare","runner: linux, run: prepare, needs: [first.pack]")):
            with self.subTest(after=after):
                self.assertRaises(ValueError,parse,FLOWS.replace(before,after))

    def test_concurrency_queue(self):
        self.start("""
        concurrency: {group: build, mode: queue, scope: ref}
        triggers: {manual: {}}
        jobs:
          build: {runner: linux, run: make}
        """)
        self.git("branch", "feature")
        self.send("manual", '{"ref":"main"}')
        self.send("manual", '{"ref":"feature"}')
        self.assertEqual(self.statuses(1), {"build":"queued"})
        self.assertEqual(self.statuses(2), {"build":"waiting"})
        self.assertEqual(self.statuses(3), {"build":"queued"})
        self.db.execute("UPDATE rf_runs SET state='failed' WHERE id=1")
        self.step()
        self.assertEqual(self.statuses(2), {"build":"queued"})
        self.send("retry", 1)
        self.assertIn("group busy", self.msg())

    def test_opt_in_finalizer_survives_cancel_and_filtered_siblings(self):
        source = """
        triggers: {manual: {}}
        concurrency: {group: deploy, mode: cancel}
        jobs:
          build: {runner: linux, run: make}
          check: {runner: linux, run: test, needs: [build]}
          other: {runner: linux, run: other, if: {ref: other}}
          cleanup: {runner: linux, needs: [check, other], when: always, finalize_on_cancel: true, run: tidy}
        """
        self.start(source)
        db = self.db
        self.assertNotIn("other", self.statuses())
        self.send("manual",'{"ref":"main"}')
        self.assertEqual(self.statuses(), {"build":"cancelled","check":"cancelled","cleanup":"queued"})
        self.assertEqual(self.statuses(2)["build"],"waiting")
        db.execute("UPDATE rf_runs SET state='success' WHERE state='queued'")
        self.step()
        self.assertEqual(db.execute("SELECT status FROM rf_ci_pipes WHERE id=1").fetchone()[0],"cancelled")
        self.assertEqual(self.statuses(2)["build"],"queued")
        self.send("cancel",2)
        self.assertEqual(self.statuses(2)["cleanup"],"queued")
        self.send("cancel",2)
        self.assertEqual(self.statuses(2)["cleanup"],"cancelled")
        self.step()
        self.assertEqual(db.execute("SELECT count(*) FROM rf_runs WHERE state='queued'").fetchone()[0],0)
        self.assertRaises(ValueError,parse,source.replace("when: always","when: failure"))
        self.assertRaises(ValueError,parse,source.replace("run: tidy","run: tidy, approval: true"))

    def test_concurrency_cancel(self):
        self.start("""
        concurrency: {group: release, mode: cancel}
        triggers: {manual: {}}
        jobs:
          build: {runner: linux, run: make}
        """)
        self.git("branch", "feature")
        self.send("manual", '{"ref":"feature"}')
        self.assertEqual(self.statuses(1), {"build":"cancelled"})
        self.assertEqual(self.statuses(2), {"build":"queued"})

    def test_outputs_and_artifacts(self):
        db = self.db
        self.start("""
        triggers: {manual: {}}
        jobs:
          build:
            runner: docker
            image: "registry.local/tool:stable"
            cpus: 4
            disk: 8192
            network: true
            run: "build"
            outputs: [VERSION]
            artifacts: [dist]
            cache: {key: cargo, paths: [target], files: [Cargo.lock], restore_keys: [earlier]}
          pack:
            runner: linux
            needs: [build]
            from: {RELEASE: build.VERSION}
            run: "package"
        """)
        spec = json.loads(db.execute("SELECT spec FROM rf_ci_jobs WHERE run=1").fetchone()[0])
        self.assertEqual(spec["cache"]["files"], ["Cargo.lock"])
        self.assertEqual(spec["artifacts"], ["dist"])
        self.assertEqual(spec["image"], "registry.local/tool:stable")
        self.assertEqual(spec["disk"], 8192)
        self.assertEqual(spec["cpus"], 4)
        self.assertIs(spec["network"], True)
        db.execute("UPDATE rf_runs SET state='success',runner_id=2")
        db.execute("INSERT INTO rf_run_attempts VALUES(1,1,2,'RF_OUTPUT VERSION=stale')")
        chunks = ["a"*8192]*10 + ["\nRF_OUT","PUT VERSION=1.2.3\n"]
        offset = 0
        for line in chunks:
            db.execute("INSERT INTO rf_log_chunks(run_id,attempt,offset,data) VALUES(1,1,?,?)", (offset,line))
            offset += len(line)
        self.step()
        spec = json.loads(db.execute("SELECT spec FROM rf_ci_jobs WHERE run=2").fetchone()[0])
        self.assertEqual(spec["inputs"], {"RELEASE":"1.2.3"})
        self.assertEqual(spec["downloads"], [1])
        self.assertEqual([tuple(r) for r in db.execute("SELECT run,source FROM rf_ci_downloads")], [(2,1)])

    def test_missing_outputs_fail_consumer_without_starting_it(self):
        self.start("""
        triggers: {manual: {}}
        jobs:
          a: {runner: linux, run: demo, outputs: [RESULT]}
          b: {runner: linux, run: demo, from: {RESULT: a.RESULT}, needs: [a]}
          c: {runner: linux, run: tidy, needs: [b], when: always}
        """)
        self.db.execute("UPDATE rf_runs SET state='success'")
        self.step()
        self.assertEqual(self.statuses(), {"a":"success","b":"failed","c":"queued"})

    def test_invalid_transfers(self):
        for option in ("cache: {key: x, paths: [../x]}", "artifacts: [/etc]", "network: 1",
                       "image: '-x'", "when: wrong", "from: {A: other.A}"):
            with self.assertRaises(ValueError):
                parse(RULES.replace("run: echo", "run: echo, " + option))

    def test_multiple_secret_generations(self):
        db = self.db
        db.executescript("""
        INSERT INTO rf_action_inputs VALUES(4,1,NULL,'A'),(8,1,NULL,'B'),(9,2,NULL,'C');
        CREATE TABLE rf_targets(id INTEGER PRIMARY KEY,project,label,paused,scope);
        INSERT INTO rf_targets VALUES(3,1,'linux',0,1);
        """)
        source = """
        triggers: {tag: {pattern: '**'}}
        environments: [prod]
        protected_tags: ['v*']
        jobs:
          deploy:
            runner: linux
            on: [tag]
            environment: prod
            secrets: [4,8]
            target: 3
            run: deploy
        """
        for bad in ("[4,4]", "[0]", "[]", "true", "[5,6,7,8,9,10,11,12,13]"):
            with self.assertRaises(ValueError):
                parse(source.replace("[4,8]", bad))
        for bad in ("secret: 2", "cache: {key: cargo, paths: [target]}", "artifacts: [bin]", "outputs: [NAME]"):
            with self.assertRaises(ValueError):
                parse(source.replace("run: deploy", bad + "\n            run: deploy"))
        self.send("apply", source)
        self.git("tag", "unsafe")
        self.step()
        self.assertEqual(self.statuses(), {})
        self.git("tag", "v1")
        self.step()
        self.assertEqual(self.statuses(), {"deploy": "approval"})
        self.send("approve", 1)
        self.assertEqual(tuple(db.execute("SELECT secret_id,target FROM rf_runs").fetchone()), (4,3))
        self.assertEqual(tuple(db.execute("SELECT run,input FROM rf_extra_secrets").fetchone()), (1,8))
        db.execute("DELETE FROM rf_action_inputs WHERE id=8")
        self.assertEqual(self.statuses()["deploy"], "cancelled")
        self.send("apply", source.replace("[4,8]", "[4,9]"))
        self.git("tag", "v2")
        self.step()
        self.send("approve", 2)
        self.assertEqual(self.statuses(2), {"deploy": "failed"})

    def prepare_deploy(self, policy=DEPLOY):
        self.db.executescript("""
        INSERT INTO rf_action_inputs VALUES(4,1,NULL,'A'),(8,1,NULL,'B'),(9,1,'us','REGION');
        CREATE TABLE rf_targets(id INTEGER PRIMARY KEY,project,label,paused,scope);
        INSERT INTO rf_targets VALUES(3,1,'dedicated',0,1);
        """)
        self.send("apply", policy)
        self.assertEqual(self.msg(), "Saved")
        self.git("tag", "-a", "v1", "-m", "release")
        self.step()
        self.assertEqual(self.statuses(), {"deploy": "approval"})
        cfg = self.db.execute("SELECT * FROM rf_ci").fetchone()
        return dict(repo=1, owner=1, revision=cfg["revision"], job="deploy", environment="prod",
                    target=3, runner="dedicated", secrets=[4,8], variables=[9],
                    ref="refs/tags/v1", oid=self.git("rev-parse","HEAD"),
                    policy_sha256=hashlib.sha256(cfg["config"].encode()).hexdigest(),
                    expires=int(time.time()) + 600)

    def grant_step(self, grant):
        with patch("scheduler.deployment_grants", return_value=parse_grants(json.dumps([grant]).encode())):
            self.step()

    def scoped_variables(self):
        self.db.executescript("""
        INSERT INTO rf_action_inputs VALUES
            (10,1,'fr','@:LOCALE'),(11,1,'a','@prod:URL'),(12,1,'b','@dev:URL'),
            (13,2,'other-project','@prod:OTHER'),(14,1,'old-owner','@prod:OLD'),
            (15,1,'orphan','@:ORPHAN'),(16,1,'invalid','@dev:MISMATCH');
        INSERT INTO rf_input_scopes VALUES
            (10,1,'','LOCALE'), (11,1,'prod','URL'), (12,1,'dev','URL'),
            (13,1,'prod','OTHER'), (14,2,'prod','OLD'), (16,1,'prod','MISMATCH');
        """)

    def test_pipeline_env_is_explicit_even_when_empty(self):
        self.scoped_variables()
        self.start("""
        triggers: {manual: {}}
        environments: [dev]
        jobs:
          build: {runner: linux, run: build}
          preview: {runner: linux, run: preview, environment: dev}
        """)
        db = self.db
        cfg = db.execute("SELECT * FROM rf_ci").fetchone()
        self.assertEqual([tuple(r) for r in pipeline_variables(db, cfg, "")], [(10,"LOCALE")])
        self.assertEqual([tuple(r) for r in pipeline_variables(db, cfg, "dev")], [(10,"LOCALE"),(12,"URL")])
        self.assertEqual([tuple(r) for r in pipeline_variables(db, cfg, "DEV")], [(10,"LOCALE")])
        self.assertEqual(dict(db.execute("SELECT run,environment FROM rf_run_env")), {1:""})
        db.execute("UPDATE rf_runs SET state='success'")
        self.step()
        self.send("approve",1)
        self.assertEqual(dict(db.execute("SELECT run,environment FROM rf_run_env")), {1:"",2:"dev"})

    def test_trusted_grants_pin_only_effective_variable_generations(self):
        grant = self.prepare_deploy()
        self.scoped_variables()
        db = self.db
        db.execute("UPDATE rf_action_inputs SET name='@prod:DEPLOY_KEY' WHERE id=4")
        db.execute("UPDATE rf_action_inputs SET name='@:CREDENTIAL' WHERE id=8")
        db.execute("INSERT INTO rf_input_scopes VALUES(4,1,'prod','DEPLOY_KEY'),(8,1,'','CREDENTIAL')")
        for ids in ([9], [9,10], [9,10,11,12], [9,10,11,13], [9,10,11,14]):
            self.grant_step({**grant, "variables":ids})
            self.assertEqual(self.statuses(), {"deploy":"approval"})
        self.grant_step({**grant, "variables":[9,10,11]})
        self.assertEqual(self.statuses(), {"deploy":"queued"})
        self.assertEqual(tuple(db.execute("SELECT run,environment FROM rf_run_env").fetchone()), (1,"prod"))
        db.execute("DELETE FROM rf_action_inputs WHERE id=8")
        self.assertEqual(self.statuses(), {"deploy":"cancelled"})
        self.assertIsNone(db.execute("SELECT * FROM rf_input_scopes WHERE input=8").fetchone())

    def test_scoped_secret_rechecks_at_dispatch(self):
        self.prepare_deploy()
        db = self.db
        db.execute("UPDATE rf_action_inputs SET name='@prod:KEY' WHERE id=4")
        db.execute("UPDATE rf_action_inputs SET name='@:PASSWORD' WHERE id=8")
        db.execute("INSERT INTO rf_input_scopes VALUES(4,1,'prod','KEY'),(8,1,'','PASSWORD')")
        for change in (
            "UPDATE rf_input_scopes SET environment='dev' WHERE input=4; UPDATE rf_action_inputs SET name='@dev:KEY' WHERE id=4",
            "UPDATE rf_input_scopes SET owner=2 WHERE input=8",
            "UPDATE rf_targets SET scope=0",
            "UPDATE rf_targets SET scope=-1",
            "UPDATE rf_action_inputs SET repo_id=2 WHERE id=8",
            "UPDATE rf_input_scopes SET name='REGION' WHERE input=8; UPDATE rf_action_inputs SET name='@:REGION' WHERE id=8",
            "UPDATE rf_input_scopes SET name='KEY' WHERE input=8; UPDATE rf_action_inputs SET name='@:KEY' WHERE id=8",
            "UPDATE rf_action_inputs SET name='@prod:BAD_ALIAS' WHERE id=8",
            "UPDATE rf_targets SET paused=1",
        ):
            with self.subTest(change=change):
                db.executescript(change)
                self.send("approve",1)
                self.assertEqual(self.statuses(), {"deploy":"failed"})
                self.assertEqual(db.execute("SELECT count(*) FROM rf_runs").fetchone()[0],0)
                db.execute("UPDATE rf_input_scopes SET owner=1,environment='prod' WHERE input=4")
                db.execute("UPDATE rf_input_scopes SET owner=1,name='PASSWORD' WHERE input=8")
                db.execute("UPDATE rf_action_inputs SET name='@prod:KEY' WHERE id=4")
                db.execute("UPDATE rf_action_inputs SET name='@:PASSWORD',repo_id=1 WHERE id=8")
                db.execute("UPDATE rf_targets SET scope=1,paused=0")
                self.send("retry",1)
        self.send("approve",1)
        self.assertEqual(self.statuses(), {"deploy":"queued"})

    def prepare_publisher(self, source=PUBLISH):
        db = self.db
        db.executescript("""
        CREATE TABLE rf_targets(id INTEGER PRIMARY KEY,project,label,paused,scope);
        INSERT INTO rf_targets VALUES(3,1,'dedicated',0,1);
        INSERT INTO rf_action_inputs VALUES(4,1,NULL,'KEY');
        """)
        self.send("apply", source)
        self.assertEqual(self.msg(),"Saved")
        self.git("tag","v1")
        self.step()
        self.send("approve",1)
        db.execute("UPDATE rf_runs SET state='success'")
        self.step()
        self.assertEqual(self.statuses(), {"package":"success","publish":"approval"})

    def test_release_requires_manual_approval_and_exact_runner(self):
        self.prepare_publisher()
        db = self.db
        db.execute("UPDATE rf_targets SET scope=-1")
        self.send("approve",1)
        self.assertEqual(self.statuses()["publish"],"failed")
        db.execute("UPDATE rf_targets SET scope=1")
        self.send("retry",1)
        self.send("approve",1)
        self.assertEqual(self.statuses()["publish"],"queued")
        self.assertEqual(tuple(db.execute("SELECT secret_id,target FROM rf_runs WHERE id=2").fetchone()),(None,None))
        self.assertEqual(tuple(db.execute("SELECT run,target FROM rf_release_jobs").fetchone()),(2,3))
        self.assertEqual(tuple(db.execute("SELECT run,source FROM rf_ci_downloads").fetchone()),(2,1))
        spec = json.loads(db.execute("SELECT spec FROM rf_ci_jobs WHERE run=2").fetchone()[0])
        self.assertEqual(spec["api_scope"],"release")
        self.assertEqual(spec["downloads"],[1])
        self.assertNotIn("import_artifacts",spec)

    def test_secret_download_requires_explicit_opt_in(self):
        self.prepare_publisher(PUBLISH.replace("api_scope: release","secret: 4"))
        self.send("approve",1)
        spec = json.loads(self.db.execute("SELECT spec FROM rf_ci_jobs WHERE run=2").fetchone()[0])
        self.assertEqual(spec["downloads"],[1])
        self.assertNotIn("api_scope",spec)
        self.assertEqual(self.db.execute("SELECT count(*) FROM rf_release_jobs").fetchone()[0],0)

    def test_release_without_import_and_invalid_scopes(self):
        for bad in ("secret: 4", "cache: {key: k, paths: [target]}", "artifacts: [bin]",
                    "outputs: [KEY]", "when: always"):
            self.assertRaises(ValueError,parse,PUBLISH.replace("target: 3","target: 3\n    "+bad))
        for before, after in (("approval: required","approval: trusted"),("approval: required",""),
                              ("api_scope: release","api_scope: admin"),("target: 3",""),
                              ("import_artifacts: true","import_artifacts: 1")):
            self.assertRaises(ValueError,parse,PUBLISH.replace(before,after))
        self.assertNotIn("publish",plan(parse(PUBLISH),"tag","other")[0])
        self.prepare_publisher(PUBLISH.replace("import_artifacts: true",""))
        self.send("approve",1)
        spec = json.loads(self.db.execute("SELECT spec FROM rf_ci_jobs WHERE run=2").fetchone()[0])
        self.assertNotIn("downloads",spec)

    def test_unscoped_secrets_keep_existing_approved_target_policy(self):
        self.prepare_deploy()
        self.db.execute("UPDATE rf_targets SET scope=-1")
        self.send("approve",1)
        self.assertEqual(self.statuses(), {"deploy":"queued"})

    def test_owner_transfer_invalidates_pending_deployment(self):
        grant = self.prepare_deploy()
        db = self.db
        db.execute("UPDATE rf_action_inputs SET name='@prod:KEY' WHERE id=4")
        db.execute("INSERT INTO rf_input_scopes VALUES(4,1,'prod','KEY')")
        db.execute("UPDATE rf_repos SET owner_id=2 WHERE id=1")
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {})
        self.assertEqual(db.execute("SELECT count(*) FROM rf_runs").fetchone()[0],0)

    def test_combined_variable_budget(self):
        db = self.db
        db.executemany("INSERT INTO rf_action_inputs VALUES(?,1,'value',?)",
                       [(i, f"ITEM_{i}") for i in range(1,18)])
        db.execute("UPDATE rf_action_inputs SET name='@:EXTRA' WHERE id=17")
        db.execute("INSERT INTO rf_input_scopes VALUES(17,1,'','EXTRA')")
        self.start("triggers: {manual: {}}\njobs: {build: {runner: linux, run: build}}")
        self.assertEqual(self.statuses(), {"build":"failed"})
        db.execute("DELETE FROM rf_action_inputs WHERE id=17")
        self.send("retry",1)
        self.assertEqual(self.statuses(), {"build":"queued"})

    def test_operator_deployment_is_single_use_and_pinned(self):
        grant = self.prepare_deploy()
        db = self.db
        for field, value in (("repo", True), ("owner", 2), ("revision", 1), ("job", "other"),
                             ("environment", "stage"), ("target", 2), ("runner", "shared"),
                             ("secrets", [4]), ("variables", []), ("ref", "refs/tags/v*"),
                             ("ref", "refs/heads/v1"), ("oid", "a"*40), ("policy_sha256","b"*64),
                             ("expires", 1), ("extra", "ignored")):
            with self.subTest(field=field):
                self.grant_step({**grant, field: value})
                self.assertEqual(self.statuses(), {"deploy":"approval"})
        db.execute("UPDATE rf_targets SET scope=0")
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {"deploy":"approval"})
        db.execute("UPDATE rf_targets SET scope=1,paused=1")
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {"deploy":"approval"})
        db.execute("UPDATE rf_targets SET paused=0")
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {"deploy":"queued"})
        self.assertEqual(tuple(db.execute("SELECT secret_id,target,oid FROM rf_runs").fetchone()), (4,3,grant["oid"]))
        self.assertEqual(tuple(db.execute("SELECT run,repo FROM rf_ci_auto_deploy").fetchone()), (1,1))
        db.execute("UPDATE rf_runs SET state='failed'")
        self.step()
        self.send("retry",1)
        self.grant_step({**grant,"expires":grant["expires"]+600})
        self.assertEqual(self.statuses(), {"deploy":"approval"})
        self.git("tag", "-d", "v1")
        self.step()
        self.git("tag", "v1")
        self.grant_step(grant)
        self.assertEqual(self.statuses(2), {"deploy":"approval"})
        self.send("approve",2)
        self.assertEqual(self.statuses(2), {"deploy":"queued"})
        self.assertEqual(db.execute("SELECT count(*) FROM rf_ci_auto_deploy").fetchone()[0],1)

    def test_auto_deployment_uses_current_tag_and_variable_generations(self):
        grant = self.prepare_deploy()
        self.git("commit", "--allow-empty", "-qm", "different")
        self.git("tag", "-f", "v1")
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {"deploy":"approval"})
        self.assertEqual(self.statuses(2), {"deploy":"approval"})
        grant["oid"] = self.git("rev-parse","HEAD")
        self.grant_step(grant)
        self.assertEqual(self.statuses(2), {"deploy":"queued"})
        self.db.execute("DELETE FROM rf_action_inputs WHERE id=9")
        self.assertEqual(self.statuses(2), {"deploy":"cancelled"})

    def test_operator_grant_does_not_override_explicit_manual_gate(self):
        grant = self.prepare_deploy(DEPLOY.replace("pattern: '**'", "pattern: '**', approval: true"))
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {"deploy":"approval"})
        self.send("approve",1)
        self.assertEqual(self.statuses(), {"deploy":"queued"})
        self.assertRaises(ValueError,parse,RULES.replace("approval: required","approval: trusted"))
        self.assertRaises(ValueError,parse,DEPLOY.replace("target: 3","target: 3\n    when: always"))

    def test_deployment_grants_reject_repository_control_and_bad_records(self):
        with self.assertRaises(ValueError):
            parse_grants(b'[{"expires":1,"expires":2}]')
        with self.assertRaises(ValueError):
            parse_grants(b'[{"expires":true}]')
        with self.assertRaises(ValueError):
            parse_grants(b" "*65537)
        file = self.root / "grants.json"
        file.write_text('[{"expires":9999999999}]')
        with patch.dict(os.environ, RF_CI_DEPLOY_GRANTS=str(file)), patch("scheduler.sys.stderr"):
            self.assertEqual(deployment_grants(self.root), {})
            file.unlink()
            self.assertEqual(deployment_grants(self.root), {})

    def test_operator_file_permissions(self):
        file = (self.root / "grants.json").resolve()
        grant = self.prepare_deploy()
        file.write_text(json.dumps([grant]))
        directory = SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o755)
        regular = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o440, st_nlink=1, st_size=file.stat().st_size)
        with patch.dict(os.environ, RF_CI_DEPLOY_GRANTS=str(file)), patch("scheduler.sys.stderr"), \
                patch.object(Path, "stat", return_value=directory), patch("os.fstat", return_value=regular):
            for meta, field, setting in ((regular,"st_uid",501), (regular,"st_nlink",2),
                                         (regular,"st_mode",stat.S_IFREG | 0o640),
                                         (directory,"st_mode",stat.S_IFDIR | 0o775)):
                with patch.object(meta, field, setting):
                    self.assertFalse(deployment_grants(self.repo))
            self.assertTrue(deployment_grants(self.repo))

    def signing_setup(self, branch=True):
        if not shutil.which("ssh-keygen"):
            self.skipTest("SSH signing tests need ssh-keygen")
        key = self.root / "signing"
        subprocess.check_call(["ssh-keygen","-q","-t","ed25519","-N","","-f",str(key)])
        self.git("config","gpg.format","ssh")
        self.git("config","user.signingkey",str(key))
        signers = self.root / "signers"
        signers.write_text("test@example.invalid " + key.with_suffix(".pub").read_text())
        self.git("config","receive.hideRefs","refs/heads/main")
        if branch:
            policy = DEPLOY.replace("tag: {pattern: '**'}","push: {branches: [main]}").replace(
                "on: [tag]", "on: [push]\n    if: {ref: main}")
        else:
            policy = DEPLOY
        self.db.executescript("""
        INSERT INTO rf_action_inputs VALUES(4,1,NULL,'A'),(8,1,NULL,'B');
        CREATE TABLE rf_targets(id INTEGER PRIMARY KEY,project,label,paused,scope);
        INSERT INTO rf_targets VALUES(3,1,'dedicated',0,1);
        """)
        self.send("apply",policy)
        self.assertEqual(self.msg(),"Saved")
        cfg = self.db.execute("SELECT * FROM rf_ci").fetchone()
        # Exercise real Git verification with a temporary operator-owned key
        # while avoiding installation into the machine's /etc directory.
        mock = patch("scheduler.operator_file", side_effect=lambda data,path:Path(path).read_bytes())
        mock.start()
        self.addCleanup(mock.stop)
        return dict(repo=1,owner=1,revision=cfg["revision"],job="deploy",environment="prod",
                    target=3,runner="dedicated",secrets=[4,8],variables=[],
                    ref="refs/heads/main" if branch else "refs/tags/v1",
                    policy_sha256=hashlib.sha256(cfg["config"].encode()).hexdigest(),
                    expires=int(time.time())+600,mode="signed",protected_branch="refs/heads/main",signers=str(signers))

    def test_signed_branch_and_guard_revocation(self):
        grant = self.signing_setup()
        self.git("commit","--allow-empty","-qm","unsigned")
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {"deploy":"approval"})
        self.git("commit","-S","--allow-empty","-qm","release")
        self.grant_step(grant)
        self.assertEqual(self.statuses(2), {"deploy":"queued"})
        db = self.db
        db.execute("UPDATE rf_deploy_guard SET until_epoch=0")
        self.grant_step(grant)
        self.assertGreater(db.execute("SELECT until_epoch FROM rf_deploy_guard").fetchone()[0],time.time())
        self.git("config","--unset-all","receive.hideRefs")
        self.grant_step(grant)
        self.assertEqual(self.statuses(2), {"deploy":"cancelled"})

    def test_signed_tag_bound_to_protected_tip_and_tag_name(self):
        grant = self.signing_setup(branch=False)
        self.git("tag","-s","other","-m","release")
        self.git("update-ref","refs/tags/v1",self.git("rev-parse","other"))
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {"deploy":"approval"})
        self.git("tag","-s","-f","v1","-m","release")
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {"deploy":"queued"})
        self.git("commit","--allow-empty","-qm","new tip")
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {"deploy":"cancelled"})

    def test_signed_deployment_rejects_another_key_and_rechecks_policy(self):
        grant = self.signing_setup()
        trusted = Path(grant["signers"])
        original = trusted.read_bytes()
        other = self.root / "other"
        subprocess.check_call(["ssh-keygen","-q","-t","ed25519","-N","","-f",str(other)])
        trusted.write_text("test@example.invalid " + other.with_suffix(".pub").read_text())
        self.git("commit","-S","--allow-empty","-qm","release")
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {"deploy":"approval"})
        trusted.write_bytes(original)
        self.grant_step({**grant, "protected_branch":"refs/heads/another"})
        self.assertEqual(self.statuses(), {"deploy":"approval"})
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {"deploy":"queued"})
        self.grant_step({**grant,"policy_sha256":"a"*64})
        self.assertEqual(self.statuses(), {"deploy":"cancelled"})

    def test_branch_secrets_require_declared_protected_branch_and_dedicated_target(self):
        grant = self.signing_setup()
        cfg = self.db.execute("SELECT config FROM rf_ci").fetchone()[0]
        for field, value in (("if",{"ref":"**"}),("on",["manual"]),("approval",False)):
            doc = json.loads(cfg)
            doc["jobs"]["deploy"][field] = value
            self.assertRaises(ValueError,parse,json.dumps(doc))
        self.git("config","--unset-all","receive.hideRefs")
        self.git("commit","-S","--allow-empty","-qm","release")
        self.grant_step(grant)
        self.assertEqual(self.statuses(), {"deploy":"approval"})
        self.send("approve",1)
        self.assertEqual(self.statuses(), {"deploy":"failed"})
        self.git("config","receive.hideRefs","refs/heads/main")
        self.db.execute("UPDATE rf_targets SET scope=-1")
        self.send("retry",1)
        self.send("approve",1)
        self.assertEqual(self.statuses(), {"deploy":"failed"})

    def test_large_benchmark_log_final_record_across_chunks(self):
        self.start("""
        triggers: {manual: {}}
        jobs:
          speed: {runner: linux, run: bench}
        benchmarks:
          baseline: main
          results: test.json
          metrics: {rss: {better: lower}}
        """)
        db = self.db
        db.execute("INSERT INTO rf_run_attempts VALUES(1,1,1,'truncated')")
        db.execute("UPDATE rf_runs SET state='success',runner_id=1")
        ctx = dict(model="Test", arch="x86_64", kernel="test", match="d"*64, cpu=180, memory=512, cpus=4)
        chunks = ["x"*8192]*10 + ['\nRF_SAMPLE {"rss":3}\nRF_CON', 'TEXT ' + json.dumps(ctx)]
        db.executemany("INSERT INTO rf_log_chunks VALUES(1,1,?,?)",
                       [(8192*i, chunk) for i,chunk in enumerate(chunks)])
        self.step()
        self.assertEqual(self.statuses(), {"speed":"success"})
        self.assertEqual(db.execute("SELECT verdict FROM rf_bench_reports").fetchone()[0], "first")
