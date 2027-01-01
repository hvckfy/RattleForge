"""Paired local observations; no credentials, uploads or network downloads here."""
import json
import os
from pathlib import Path
import random
import secrets
import select
import sys
import statistics
import subprocess as sp
import tempfile
import threading
import time
from contextlib import contextmanager
from protocol import PROFILE,SCHEMA,ROSTER,MEM_KEYS,digest,identity,receipt,timed,memory,require,hexid,disk
from kanban_probe import validate_probe

HERE = Path(__file__).resolve().parent
IN = Path(os.environ["RUNNER_TEMP"])/"forge-input"
OUT = Path("bench-output").resolve()
IMAGE = "forge-compare-local"
URL = "https://localhost:8443"
CPU = sorted(os.sched_getaffinity(0))
if len(CPU) < 4: raise SystemExit("Need four isolated logical CPU assignments")
CSV = lambda x: ",".join(map(str,x))
def run(*a, **kw):
    try: return sp.check_output(a, text=True, timeout=kw.pop("timeout",120), stderr=sp.DEVNULL, **kw).strip()
    except (sp.SubprocessError,OSError): raise RuntimeError("Fixed local command failed or timed out") from None
def save(name, value):
    (OUT/name).write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False))
def size(path):
    return {"apparent_bytes":int(run("du","-sb",path).split()[0]),
            "allocated_bytes":int(run("du","-sB1",path).split()[0])}
def safe_env(path, vals):
    path.write_text("".join(k+"="+v+"\n" for k,v in vals.items()))
    path.chmod(0o600)
def parse_cpus(value):
    out=set()
    for part in value.split(","):
        ranges=part.split("-")
        require(len(ranges) in (1,2) and all(t.isascii() and t.isdigit() for t in ranges),"Invalid effective CPUs")
        first,last=int(ranges[0]),int(ranges[-1])
        require(0<=first<=last<=65535,"Invalid CPU range")
        out.update(range(first,last+1))
    return sorted(out)
def cgroup_for(container):
    pid=run("docker","inspect","-f","{{.State.Pid}}",container)
    require(pid.isdigit() and int(pid)>0,"Container process unavailable")
    line=next(l[3:] for l in Path("/proc",pid,"cgroup").read_text().splitlines() if l.startswith("0::"))
    require(line.startswith("/") and line!="/" and ".." not in Path(line).parts,"Missing dedicated cgroup v2")
    path=Path("/sys/fs/cgroup")/line.lstrip("/")
    require(pid in (path/"cgroup.procs").read_text().split(),"Wrong cgroup membership")
    return path,pid
def checked_limits(path,pid,wanted):
    get=lambda f:(path/f).read_text().strip()
    allowed=next(l.partition(":")[2].strip() for l in Path("/proc",pid,"status").read_text().splitlines() if l.startswith("Cpus_allowed_list:"))
    out={"requested_cpu_ids":wanted,"cpuset_effective":parse_cpus(get("cpuset.cpus.effective")),
        "pid_allowed_cpu_ids":parse_cpus(allowed),"cpu_max":get("cpu.max"),"requested_memory_bytes":2**31,
        "memory_max_bytes":int(get("memory.max")),"memory_swap_max_bytes":int(get("memory.swap.max")),
        "pids_max":int(get("pids.max"))}
    require(out["cpuset_effective"]==wanted==out["pid_allowed_cpu_ids"],"Unequal effective CPU affinity")
    require(out["cpu_max"]=="max 100000" or out["cpu_max"].split()[0]=="max","Unexpected CPU quota")
    require(out["memory_max_bytes"]==2**31 and out["memory_swap_max_bytes"]==0 and out["pids_max"]==256,"Wrong effective cgroup bounds")
    return out
def rss_info(cg,server):
    rss=app=git=0
    pids=(cg/"cgroup.procs").read_text().split()
    require(bool(pids),"Empty service cgroup")
    for p in pids:
        try:s=Path("/proc",p,"status").read_text().splitlines()
        except (FileNotFoundError,ProcessLookupError):continue
        row=dict(x.split(":",1) for x in s if ":" in x)
        if row.get("State","").strip().startswith(("Z","X")):continue
        # The cgroup roster may lose a short-lived Git process between reads;
        # never ignore missing or malformed fields for a resident process.
        if p not in (cg/"cgroup.procs").read_text().split():continue
        name=row["Name"].strip()
        n,unit=row["VmRSS"].split()
        require(unit=="kB" and n.isascii() and n.isdigit(),"Incomplete process RSS")
        n=int(n)*1024
        rss+=n
        if name==server:app+=n
        if name=="git" or name.startswith("git-"):git+=n
    require(app>0 and rss>=app,"Service RSS unavailable")
    resident=int((cg/"memory.current").read_text())
    require(resident>0,"Invalid cgroup memory")
    return (rss,app,git,resident)
def cpu(cg):
    d=dict(l.split() for l in (cg/"cpu.stat").read_text().splitlines())
    v=int(d["usage_usec"]);require(v>=0,"Missing CPU usage")
    return v
@contextmanager
def meter(cg,server,allow_short=False):
    sample=lambda:(time.monotonic(),rss_info(cg,server))
    points=[sample()]; errors=[];stop=threading.Event()
    def watch():
        try:
            while not stop.wait(.05):points.append(sample())
        except Exception:
            errors.append("RSS sampler failed")
            stop.set()
    start=cpu(cg)
    t=threading.Thread(target=watch,daemon=True);t.start()
    out={}
    try:yield out
    finally:
        end=cpu(cg)
        stop.set();t.join(timeout=3)
        require(not t.is_alive() and not errors,"RSS sampler failed or stalled")
        points.append(sample())
        require(end>=start,"Invalid CPU counter")
        ticks=[t for t,_ in points]
        out.update(cpu_us=end-start,sample_count=len(points),sample_period_ms=50,
            sample_span_seconds=ticks[-1]-ticks[0],max_sample_gap_seconds=max(b-a for a,b in zip(ticks,ticks[1:])))
        short=allow_short and len(points)==2 and out["sample_span_seconds"]<0.15
        out["rss_status"]="too_short" if short else "sampled"
        for i,k in enumerate(MEM_KEYS):
            out[k+"_median_bytes"]=None if short else statistics.median(p[i] for _,p in points)
            out[k+"_sampled_peak_bytes"]=None if short else max(p[i] for _,p in points)
        memory(out,allow_short=allow_short)
class Client:
    """Bounded handshake messages, no untrusted stderr or raw-body replay."""
    def __init__(self,args,name):
        self.p=sp.Popen(args,stdin=sp.PIPE,stdout=sp.PIPE,stderr=sp.DEVNULL)
        self.name=name;self.buf=bytearray()
    def __enter__(self):return self
    def __exit__(self,*_):
        try:
            if self.p.poll() is None:self.p.kill()
            self.p.wait(timeout=5)
        finally:
            # Remove by the unique name even if the docker CLI was terminated.
            try:sp.run(["docker","rm","-f",self.name],stdout=sp.DEVNULL,stderr=sp.DEVNULL,timeout=15,check=False)
            finally:
                self.p.stdin.close();self.p.stdout.close()
    def read(self,timeout=120):
        deadline=time.monotonic()+timeout
        while b"\n" not in self.buf:
            require(len(self.buf)<=524288,"Oversize benchmark receipt")
            remaining=deadline-time.monotonic()
            require(remaining>0 and bool(select.select([self.p.stdout],[],[],remaining)[0]),"Client receipt timed out")
            b=os.read(self.p.stdout.fileno(),16384)
            require(bool(b),"Incomplete client receipt")
            self.buf.extend(b)
        row,_,rest=self.buf.partition(b"\n");self.buf=bytearray(rest)
        value=json.loads(row)
        if isinstance(value,dict) and value.get("phase")=="failed":
            lines=value.get("lines")
            if isinstance(lines,list) and all(type(n) is int and 0<n<10000 for n in lines):
                print("Driver failure at lines",lines[:8],file=sys.stderr)
            raise RuntimeError("Client stopped")
        return value
    def ack(self):self.p.stdin.write(b"go\n");self.p.stdin.flush()
    def finish(self):
        require(not self.buf and self.p.wait(timeout=15)==0,"Invalid client completion")
        require(not self.p.stdout.read(1),"Unexpected client output after completion")
def block(root, which, idx, cert, facts, identity_hash, rc, profile_limits, kanban_probe):
    inst=root/f"{which}-{idx}"
    state=inst/"state"; client=inst/"client"; local=inst/"config"; inst.mkdir()
    for p in (state,client,local):p.mkdir(mode=0o700)
    pw=secrets.token_urlsafe(27)
    (client/"password").write_text(pw)
    cfg=local/"app.ini"
    args=[]
    if which=="rattleforge":
        # Match the private Git staging directory required by Fang at startup.
        (state/"repos").mkdir(mode=0o700)
        vals={k:secrets.token_hex(32) for k in ("RF_SESSION_KEY","RF_INVITE_KEY","RF_GIT_KEY","RF_RUNNER_KEY","RF_SECRETS_KEY")}
        vals.update(RF_DATA="/state",RF_ORIGIN=URL,RF_TLS_LISTEN="127.0.0.1:8443",RF_TLS_CERT="/tls/cert.pem",RF_TLS_KEY="/tls/key.pem")
        safe_env(local/"env",vals);args=["--env-file",local/"env"]
    else:
        cfg.write_text(f"""APP_NAME = Forgejo
RUN_USER = bench
RUN_MODE = prod
WORK_PATH = /state
[database]
DB_TYPE = sqlite3
PATH = /state/forge.db
[repository]
ROOT = /state/repos
[server]
PROTOCOL = https
DOMAIN = localhost
HTTP_ADDR = 127.0.0.1
HTTP_PORT = 8443
ROOT_URL = {URL}/
CERT_FILE = /tls/cert.pem
KEY_FILE = /tls/key.pem
DISABLE_SSH = true
APP_DATA_PATH = /state/data
[security]
INSTALL_LOCK = true
SECRET_KEY = {secrets.token_hex(32)}
INTERNAL_TOKEN = {secrets.token_hex(32)}
[service]
DISABLE_REGISTRATION = true
[log]
MODE = console
""")
    common=["--cap-drop=ALL","--security-opt=no-new-privileges","--read-only","--tmpfs","/tmp:rw,nosuid,nodev,size=128m",
            "--pids-limit","256","--memory","2g","--memory-swap","2g"]
    mounts=["-v",f"{state}:/state:rw","-v",f"{cert}:/tls:ro","-v",f"{local}:/config:rw",
            "-v",f"{IN/which}:/opt/{which}:ro"]
    server_name="rf-bench-"+secrets.token_hex(12)
    try:
        c=run("docker","run","-d","--name",server_name,"--network","none","--cpuset-cpus",CSV(CPU[:2]),*common,*mounts,*args,
              "-w","/state",IMAGE,"sleep","infinity")
        # Keep provisioning out of CPU accounting and never emit setup pages or token-bearing logs.
        if which=="rattleforge":
            env={**os.environ,"RF_BOOTSTRAP_PASSWORD":pw}
            run("docker","exec","-e","RF_BOOTSTRAP_PASSWORD",c,"/opt/rattleforge","bootstrap","bench",env=env)
            cmd=["/opt/rattleforge","serve-tls"]
        else:
            base=["/opt/forgejo","--work-path","/state","--config","/config/app.ini"]
            run("docker","exec",c,*base,"migrate")
            run("docker","exec",c,*base,"admin","user","create","--username","bench","--email","bench@example.invalid","--password",pw,"--admin","--must-change-password=false")
            cmd=[*base,"web"]
        cg,pid=cgroup_for(c)
        server_limits=checked_limits(cg,pid,CPU[:2])
        actual_image=run("docker","inspect","-f","{{.Image}}",c)
        require(actual_image==facts["common_image_id"],"Server runtime image changed")
        git_identity=run("docker","exec",c,"git","--version")
        require(git_identity==facts["git"],"Server Git identity changed")
        subject_hash=digest(IN/which)
        require(subject_hash==facts["sizes"][which]["sha256"],"Executable digest changed")
        client_name="rf-bench-"+secrets.token_hex(12)
        cli=["docker","run","--rm","-i","--name",client_name,"--network",f"container:{c}","--cpuset-cpus",CSV(CPU[2:4]),*common,
             "-v",f"{client}:/state:rw","-v",f"{cert/'cert.pem'}:/ca.pem:ro","-v",f"{HERE/'driver.py'}:/opt/driver.py:ro",
             "-v",f"{HERE/'kanban_probe.py'}:/opt/kanban_probe.py:ro",
             "-w","/state",IMAGE,"python3","-u","/opt/driver.py",which]
        if kanban_probe:cli.append("kanban-probe")
        with Client(cli,client_name) as proc:
            read,ack=proc.read,proc.ack
            require(read(45).get("phase")=="waiting","No startup barrier")
            client_cg,client_pid=cgroup_for(client_name)
            client_limits=checked_limits(client_cg,client_pid,CPU[2:4])
            require(client_cg!=cg and run("docker","inspect","-f","{{.Image}}",client_name)==actual_image,"Client not isolated on matched runtime")
            limits={"server":server_limits,"client":client_limits}
            if profile_limits:require(limits==profile_limits,"Effective constraints changed between blocks")
            else:profile_limits.update(limits)
            tick=time.monotonic();ack();run("docker","exec","-d",c,*cmd)
            if read(45).get("phase")!="listening": raise ValueError("No login-page readiness receipt")
            startup_ms=1000*(time.monotonic()-tick);ack()
            initial=read(180)
            require(initial.get("phase")=="idle" and initial.get("product")==which and hexid(initial["oid"],40),"Bad fixture receipt")
            if rc and initial["oid"] != rc:raise ValueError("Fixture OIDs differ")
            with meter(cg,which) as idle:time.sleep(5)
            data={"schema":SCHEMA,"identity_sha256":identity_hash,"binary_sha256":subject_hash,"runtime_image":actual_image,"git":git_identity,"limits":limits,"product":which,"block":idx,"fixture_oid":initial["oid"],"idle":idle,"dispatch_to_ready_ms":startup_ms,"seeded_data":size(state),"windows":[]}
            ack()
            for expected in ROSTER:
                ready=read(180);receipt(ready,expected,"ready")
                require(checked_limits(cg,pid,CPU[:2])==server_limits and checked_limits(client_cg,client_pid,CPU[2:4])==client_limits,"Effective constraints drifted")
                with meter(cg,which,allow_short=(expected[2]==8)) as costs:
                    ack(); result=read(180)
                timed(result,expected)
                require(costs["sample_span_seconds"]+0.001>=result["seconds"],"Measurement does not cover operation interval")
                ack()
                verified=read(180);receipt(verified,expected,"verified")
                data["windows"].append({**result,**costs,"postcondition":"verified"})
                ack()
            require(read(15)=={"phase":"complete"},"Unexpected extra or incomplete windows")
            require(digest(IN/which)==subject_hash and checked_limits(cg,pid,CPU[:2])==server_limits,"Server identity or bounds changed")
            data["final_data"]=size(state);disk(data["seeded_data"]);disk(data["final_data"])
            data["complete"]=True
            if kanban_probe:
                # The full timed roster passed; nothing the diagnostic does
                # later enters a timing or size receipt or changes admission.
                try:
                    ack()
                    diagnostic=read(150)
                    require(set(diagnostic)=={"phase","evidence"} and diagnostic["phase"]=="kanban-probe","Invalid optional diagnostic")
                    evidence=validate_probe(which,diagnostic["evidence"])
                    proc.finish()
                    data["kanban_probe"]=evidence
                except Exception:
                    data["kanban_probe"]={"status":"kanban_probe_unavailable","timed":False}
            else:proc.finish()
            save(f"{idx:02d}-{which}.json",data)
            return initial["oid"]
    finally:
        sp.run(["docker","rm","-f",server_name],stdout=sp.DEVNULL,stderr=sp.DEVNULL,timeout=15,check=False)
def main():
    facts=json.loads((OUT/"identity.json").read_text()); identity_hash=digest(OUT/"identity.json")
    identity(facts,os.environ["GITHUB_SHA"],os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_RUN_ATTEMPT"])
    flag=os.environ.get("KANBAN_PROBE","false")
    require(flag in ("true","false"),"Invalid optional diagnostic flag")
    kanban_probe=(flag=="true")
    seed=int(os.environ["GITHUB_RUN_ID"]); orders=[["rattleforge","forgejo"],["forgejo","rattleforge"]]*2
    random.Random(seed).shuffle(orders)
    save("environment.json",{"schema":SCHEMA,"identity_sha256":identity_hash,"workflow_sha":facts["workflow_sha"],"run":facts["run"],"attempt":facts["attempt"],"cpuinfo":run("lscpu","--json"),"kernel":run("uname","-srmo"),"cpus":CPU,"orders":orders,"seed":seed,
        "profile":PROFILE,"kanban_probe":kanban_probe,
        "image_id":run("docker","image","inspect",IMAGE,"-f","{{.Id}}")})
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as d:
        root=Path(d);cert=root/"tls";cert.mkdir()
        run("openssl","req","-newkey","rsa:2048","-nodes","-x509","-days","1","-subj","/CN=localhost","-addext","subjectAltName=DNS:localhost",
            "-addext","basicConstraints=critical,CA:FALSE","-addext","keyUsage=critical,digitalSignature,keyEncipherment",
            "-addext","extendedKeyUsage=serverAuth",
            "-keyout",cert/"key.pem","-out",cert/"cert.pem")
        oid=None;baseline_limits={}
        for i,pair in enumerate(orders):
            for target in pair:oid=block(root,target,i,cert,facts,identity_hash,oid,baseline_limits,kanban_probe)
    run("python3", HERE/"report.py")
if __name__=="__main__":
    try:main()
    except Exception:
        import traceback
        print("Comparison lines", [line.lineno for line in traceback.extract_tb(sys.exc_info()[2])],file=sys.stderr)
        print("Comparison failed: incomplete local measurement or identity receipt; no ranking.",file=sys.stderr)
        raise SystemExit(1) from None
