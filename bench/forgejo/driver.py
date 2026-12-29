"""Anonymous CI runner client with self-generated, disposable local identities only."""
import base64
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from http.client import HTTPSConnection
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import resource
import ssl
import subprocess as sp
import sys
import time
from threading import RLock
from urllib.parse import urlencode, urlsplit

RF=False
ORIGIN="https://localhost:8443"; RP="/bench/example"; REMOTE=ORIGIN+RP+".git"
CTX={"cookies":{}}
LOCK=RLock()

def check(condition, message):
    if not condition:raise RuntimeError(message)
def emit(**v):print(json.dumps(v,allow_nan=False),flush=True)
def barrier():
    if sys.stdin.readline().strip()!="go": raise RuntimeError("Host stopped")
class Form(HTMLParser):
    def __init__(self,body):
        super().__init__();self.inputs=[];self.forms=[];self.stack=[];self.templates=0;self.feed(body.decode());self.close()
    def handle_starttag(self,tag,attrs):
        # Forgejo renders additional controls inside the issue page. Keep
        # independent forms separate, including their CSRF inputs.
        if tag=="template":self.templates+=1
        if self.templates:return
        attrs=dict(attrs)
        if tag=="form":
            self.stack.append({"attrs":attrs,"controls":[]})
        elif tag in ("input","textarea","button"):
            if tag=="input":self.inputs.append(attrs)
            if self.stack:self.stack[-1]["controls"].append((tag,attrs))
    def handle_endtag(self,tag):
        if tag=="template" and self.templates:self.templates-=1
        if not self.templates and tag=="form" and self.stack:
            self.forms.append(self.stack.pop())
def issue_form(page, expected, creation):
    """Choose one rendered form for the fixture issue action, never a URL from arbitrary content."""
    textkey="body" if RF else "content"
    possible=[]
    for f in Form(page).forms:
        attrs,controls=f["attrs"],f["controls"]
        if (attrs.get("method") or "").lower()!="post":continue
        names=[a.get("name") for t,a in controls]
        if not any(t=="textarea" and a.get("name")==textkey for t,a in controls):continue
        if ("title" in names)!=creation or "edit_version" in names or ("status" in names and RF):continue
        target=attrs.get("action","")
        # Require a current form with the exact fixture path. No base tag, relative
        # path resolution, redirect following, encoded paths or external authority.
        if not isinstance(target,str) or not target or target.startswith("//") or "\\" in target or any(ord(c)<33 or ord(c)>126 for c in target):continue
        try:u=urlsplit(target)
        except ValueError:continue
        if "#" in target or u.fragment or u.path!=expected or (u.scheme or u.netloc) and (u.scheme!="https" or u.netloc!="localhost:8443"):continue
        if not target.startswith("/") and not target.startswith(ORIGIN+"/"):continue
        if RF:
            if u.query:
                # The current RattleForge form must carry exactly one positive
                # repository generation. Earlier tags have no query at all.
                if not u.query.startswith("repo_id="):continue
                val=u.query[len("repo_id="):]
                if not val.isascii() or not val.isdigit() or val.startswith("0") or len(val)>19 or int(val)>9223372036854775807:continue
                generation=int(val)
            else:
                if "?" in target:continue
                generation=None
        else:
            if "?" in target:continue
            generation=None
        tokens=[a.get("value") for t,a in controls if t=="input" and a.get("name")=="_csrf"]
        check(len(tokens)<=1 and all(isinstance(v,str) and v for v in tokens),"Malformed fixture CSRF input")
        possible.append((u.path+("?" + u.query if u.query else ""),{"_csrf":tokens[0]} if tokens else {},generation))
    check(len(possible)==1,"No unique rendered fixture issue form")
    action,token,generation=possible[0]
    if RF:
        if "repo_generation" in CTX:
            check(generation==CTX["repo_generation"],"Fixture repository generation changed")
        else:CTX["repo_generation"]=generation
    return action,token
def discover_issue_form(get_path,expected,creation):
    st,html=req("GET",get_path);check(st==200,"Fixture issue form unavailable")
    return issue_form(html,expected,creation)
def forgejo_redirect(body, expected):
    # Forgejo 17 NewIssuePost and NewComment use JSONRedirect. Treat its
    # value only as a receipt. The later GET always uses the fixture path.
    data=json.loads(body)
    check(isinstance(data,dict) and not data.get("error"),"Fixture mutation failed")
    dest=data.get("redirect")
    check(isinstance(dest,str) and dest.partition("#")[0] in (expected,ORIGIN+expected),
          "Unexpected fixture issue destination")

def submit_issue(spec,fields,expected):
    action,token=spec
    st,body=post(action,{**token,**fields})
    if not RF and st==200:
        return forgejo_redirect(body,expected)
    check(st in ((303,) if RF else (302,303)),"Fixture form mutation did not redirect")

def req(method,path,body=None,ctype=None,auth=None):
    with LOCK: hd={"Origin":ORIGIN,"Cookie":"; ".join(k+"="+v for k,v in CTX["cookies"].items()),"Connection":"close"}
    if ctype:hd["Content-Type"]=ctype
    if auth:hd["Authorization"]=auth
    conn=HTTPSConnection("localhost",8443,timeout=8,context=SSL)
    try:
        conn.request(method,path,body,hd)
        r=conn.getresponse();b=r.read(8*1024*1024+1)
        check(len(b)<=8*1024*1024,"Unexpected response size")
        for k,v in r.getheaders():
            if k.lower()=="set-cookie":
                cookies=SimpleCookie();cookies.load(v)
                with LOCK: CTX["cookies"].update({n:m.value for n,m in cookies.items()})
        return r.status,b
    finally:conn.close()
def post(path,values):
    return req("POST",path,urlencode(values),"application/x-www-form-urlencoded")
def basic(secret):return "Basic "+base64.b64encode(("bench:"+secret).encode()).decode()
def api(path,values):
    status,b=req("POST",path,json.dumps(values),"application/json",basic(PW))
    check(status==201,"Fixture API creation failed: "+str(status))
    return json.loads(b)
def wait_ready():
    path="/login" if RF else "/user/login"
    until=time.monotonic()+35
    while True:
        try:
            status,page=req("GET",path)
            if status==200:break
        except (OSError,ConnectionError):pass
        if time.monotonic()>until:raise RuntimeError("Timed out waiting for the local login form")
        time.sleep(.05)
    return path,page
def ready():
    emit(phase="waiting");barrier();path,page=wait_ready();emit(phase="listening");barrier()
    if RF:
        check(post(path,{"name":"bench","password":PW})[0]==303,"RattleForge login failed")
        check(post("/new",{"name":"example","visibility":"private","initial":"main"})[0]==303,"RattleForge fixture repository failed")
        st,b=post("/tokens",{"name":"Benchmark"});check(st==200,"RattleForge Git token failed")
        values=[x["value"] for x in Form(b).inputs if "readonly" in x and x.get("value")]
        check(len(values)==1,"Ambiguous Git token")
        token=values[0]
    else:
        vals=[x["value"] for x in Form(page).inputs if x.get("name")=="_csrf"]
        check(len(vals)<=1,"Ambiguous Forgejo login form")
        form={"user_name":"bench","password":PW}
        if vals:form["_csrf"]=vals[0]
        check(post(path,form)[0] in (302,303),"Forgejo login failed")
        api("/api/v1/user/repos",{"name":"example","private":True,"auto_init":False,"default_branch":"main"})
        token=api("/api/v1/users/bench/tokens",{"name":"local-bench","scopes":["write:repository"]})["sha1"]
    # Credentials only in client memory; no token in URLs, logs or metrics.
    CTX["git_env"]={**os.environ,"GIT_CONFIG_COUNT":"2","GIT_CONFIG_KEY_0":"http.extraHeader","GIT_CONFIG_VALUE_0":"Authorization: "+basic(token),
        "GIT_CONFIG_KEY_1":"http.version","GIT_CONFIG_VALUE_1":"HTTP/1.1","GIT_SSL_CAINFO":"/ca.pem","GIT_TERMINAL_PROMPT":"0",
        "GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null","GIT_AUTHOR_NAME":"Fixture","GIT_COMMITTER_NAME":"Fixture",
        "GIT_AUTHOR_EMAIL":"bench@example.invalid","GIT_COMMITTER_EMAIL":"bench@example.invalid",
        "GIT_AUTHOR_DATE":"2001-02-03T04:05:06Z","GIT_COMMITTER_DATE":"2001-02-03T04:05:06Z"}
def git(*args,cwd=Path(".")):
    p=sp.run(["git","-C",str(cwd),*map(str,args)],env=CTX["git_env"],capture_output=True,timeout=45)
    check(p.returncode==0,"Local Git operation failed ("+str(args[0])+")")
    return p.stdout.decode().strip()
def seed():
    w=Path("seed");w.mkdir();git("init","-b","main",cwd=w)
    (w/"src").mkdir(); (w/"README.md").write_text("# Bench Fixture\n")
    for i in range(32):
        (w/"src"/f"file{i:02}.txt").write_text(("fixture-line-%02d\n"%i)*64)
    for i in range(12):
        (w/"sample.txt").write_text("forge-fixture-blob-%02d\n"%i)
        git("add","-A",cwd=w);git("commit","-qm","fixture-history-%02d"%i,cwd=w)
    oid=git("rev-parse","HEAD",cwd=w);git("push",REMOTE,"HEAD:refs/heads/main",cwd=w)
    check(git("ls-remote",REMOTE,"refs/heads/main").split()[0]==oid,"Bad seeded ref")
    if RF:
        route=RP+"/issues"
        submit_issue(discover_issue_form(route,route,True),{"title":"fixture-issue","body":"fixture-issue-body"},route+"/1")
    else:api("/api/v1/repos/bench/example/issues",{"title":"fixture-issue","body":"fixture-issue-body"})
    return w,oid
def window(name,n,concurrency,action,verifier):
    emit(phase="ready",scenario=name,count=n,concurrency=concurrency);barrier()
    def one(i):
        start=time.perf_counter_ns()
        value=action(i)
        return (time.perf_counter_ns()-start)/1e6,value
    def client_time():
        rows=[resource.getrusage(k) for k in (resource.RUSAGE_SELF,resource.RUSAGE_CHILDREN)]
        return sum(x.ru_stime+x.ru_utime for x in rows)
    t0=client_time()
    start=time.perf_counter_ns()
    if concurrency==1:out=[one(i) for i in range(n)]
    else:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:out=list(pool.map(one,range(n)))
    elapsed=(time.perf_counter_ns()-start)/1e9
    samples=[p[0] for p in out]
    emit(phase="done",scenario=name,count=n,concurrency=concurrency,n=n,seconds=elapsed,client_cpu_fraction=(client_time()-t0)/(2*elapsed),ops_per_second=n/elapsed,latencies_ms=samples)
    barrier();verifier([p[1] for p in out]);emit(phase="verified",scenario=name,count=n,concurrency=concurrency);barrier()
def browse(w,oid):
    paths={"tree":(RP if RF else RP+"/src/branch/main",b"sample.txt"),
        "blob":(RP+"/file?ref=main&path=sample.txt" if RF else RP+"/src/branch/main/sample.txt",b"forge-fixture-blob-11"),
        "history":(RP+"/commits" if RF else RP+"/commits/branch/main",b"fixture-history-11"),
        "issues":(RP+"/issues",b"fixture-issue")}
    cookie="; ".join(k+"="+v for k,v in CTX["cookies"].items())
    def get(path,marker):
        c=HTTPSConnection("localhost",8443,context=SSL,timeout=10)
        try:
            c.request("GET",path,headers={"Cookie":cookie,"Connection":"close","Accept-Encoding":"identity"})
            r=c.getresponse(); b=r.read(8*1024*1024+1)
            check(r.status==200 and len(b)<=8*1024*1024 and marker in b,"UI result does not match fixture")
            return len(b)
        finally:c.close()
    for name,(path,marker) in paths.items():
        for _ in range(4):get(path,marker)
        for concurrency in (1,8):
            window(name,1024,concurrency,lambda i:get(path,marker),lambda sizes:check(all(x>0 for x in sizes),"Empty UI page"))
    # This list is deterministic by operation number, not by thread completion order.
    return lambda n:get(*[paths[x] for x in ("tree","blob","tree","history","issues","blob","tree","issues")][n%8])
def issue_work():
    issues=RP+"/issues"
    create=issues if RF else issues+"/new"
    textkey="body" if RF else "content"
    b=discover_issue_form(create,create,True)
    def create_one(i):
        title="fixture-ticket-%02d"%i
        submit_issue(b,{"title":title,textkey:"fixture-body-%02d"%i},issues+"/"+str(2+i))
        return i
    def verify_issues(ids):
        for i in ids:
            st,page=req("GET",issues+"/"+str(2+i))
            check(st==200 and ("fixture-ticket-%02d"%i).encode() in page and ("fixture-body-%02d"%i).encode() in page,"Issue title/body not stored")
    window("create-issue",8,1,create_one,verify_issues)
    details=[issues+"/"+str(i+2) for i in range(8)]
    def comment_forms():
        return [discover_issue_form(p,p if RF else p+"/comments",False) for p in details]
    specs=comment_forms()
    def comment(i,text):
        at=i%8
        submit_issue(specs[at],{textkey:text},details[at])
        return (at,text)
    def verify_comments(rows):
        for i,text in rows:
            st,page=req("GET",details[i]);check(st==200 and text.encode() in page,"Comment missing from its issue")
    window("add-issue-comment",8,1,lambda i:comment(i,"fixture-first-comment-%02d"%i),verify_comments)
    def refresh():
        nonlocal specs
        specs=comment_forms()
    return comment,verify_comments,refresh
def mixed_reads_and_writes(get,comment,verify,refresh):
    for load in (1,8,16,32):
        refresh()
        def op(i):
            if i%128==127:
                n=i//128; return comment(n,"fixture-mixed-comment-%02d-%02d"%(load,n))
            return get(i)
        def done(rows):
            comments=[v for v in rows if isinstance(v,tuple)]
            check(len(comments)==8,"Mixed write count mismatch");verify(comments)
        window("mixed-private-read-and-comment",1024,load,op,done)
def transfers(w,base):
    n=8
    for i in range(n):
        git("clone","-q","--no-checkout","--single-branch","-b","main",REMOTE,f"fetch{i}")
    refs=[];oids=[]
    for i in range(n):
        ref=f"bench-{i}"
        git("checkout","-q","-B",ref,base,cwd=w)
        (w/"delta.txt").write_text(f"small incremental change {i}\n")
        git("add","delta.txt",cwd=w); git("commit","-qm",f"delta {i}",cwd=w)
        refs.append(ref);oids.append(git("rev-parse","HEAD",cwd=w))
    def clones(i):
        git("clone","-q","--single-branch","-b","main",REMOTE,f"clone{i}");return i
    def verify_clones(ids):
        for i in ids:
            check(git("rev-parse","HEAD",cwd=Path(f"clone{i}"))==base and Path(f"clone{i}/sample.txt").read_text().strip()=="forge-fixture-blob-11","Bad clone result")
    window("fresh-clone",n,1,clones,verify_clones)
    def push(i):git("push",REMOTE,refs[i]+":refs/heads/"+refs[i],cwd=w);return i
    def verify_push(ids):
        for i in ids:check(git("ls-remote",REMOTE,"refs/heads/"+refs[i]).split()[0]==oids[i],"Bad pushed ref")
    window("one-commit-push",n,1,push,verify_push)
    def fetch(i):git("fetch","-q",REMOTE,"refs/heads/"+refs[i],cwd=Path(f"fetch{i}"));return i
    def verify_fetch(ids):
        for i in ids:check(git("rev-parse","FETCH_HEAD",cwd=Path(f"fetch{i}"))==oids[i],"Bad fetched tip")
    window("one-commit-fetch",n,1,fetch,verify_fetch)
def main():
    global KIND, RF, SSL, PW
    KIND=sys.argv[1]
    if KIND not in ("rattleforge","forgejo"): raise SystemExit(2)
    RF=KIND=="rattleforge"
    SSL=ssl.create_default_context(cafile="/ca.pem")
    PW=Path("password").read_text()
    ready();w,oid=seed()
    time.sleep(3);emit(phase="idle",oid=oid,product=KIND);barrier()
    get=browse(w,oid)
    comment,verify,refresh=issue_work()
    mixed_reads_and_writes(get,comment,verify,refresh)
    transfers(w,oid)
    # Baseline is complete before optional diagnostics. Host snapshots its disk
    # footprint before sending go; a probe cannot change the measured workload.
    emit(phase="complete")
    if len(sys.argv)==3 and sys.argv[2]=="kanban-probe":
        barrier()
        from kanban_probe import probe
        emit(phase="kanban-probe",evidence=probe(KIND,req,post,Form,CTX.get("repo_generation")))
if __name__=="__main__":
    try:main()
    except Exception:
        import traceback
        emit(phase="failed",lines=[f.lineno for f in traceback.extract_tb(sys.exc_info()[2]) if f.filename==__file__])
        print("Local fixture client failed: readiness, semantic parity, or bounded request.",file=sys.stderr)
        raise SystemExit(1) from None
