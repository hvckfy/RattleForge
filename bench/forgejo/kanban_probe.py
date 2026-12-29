"""Optional, untimed proof-of-fixture and pinned-schema discovery. No Forgejo writes."""
from html.parser import HTMLParser
from urllib.parse import urlsplit, parse_qsl
import hashlib
import json
import re

ROOT="/bench/example"
STAGES=("todo","doing","done")
TITLES={1:"fixture-issue",**{i+2:f"fixture-ticket-{i:02d}" for i in range(8)}}
BOARD=ROOT+"/board"
PIN="17.0.5"

def require(ok):
    if not ok: raise ValueError("Board fixture contract refused")
def positive(value):
    return isinstance(value,str) and re.fullmatch(r"[1-9][0-9]{0,18}",value) and int(value)<=2**63-1

def fixture_query(value,generation):
    """Only the currently reviewed RattleForge board route; no fallback guessing."""
    expected=[("board","1"),("before","0"),("after","0"),("repo_id",str(generation))]
    return value==expected

class Board(HTMLParser):
    def __init__(self,body):
        super().__init__()
        self.stages=[];self.cards={};self.column=None;self.card=None;self.depth=0;self.anchor=None
        self.title_parts=[];self.title_depth=0
        self.feed(body.decode("utf-8"));self.close()
        require(self.column is None and self.card is None and self.anchor is None)
        require(tuple(self.stages)==STAGES and set(self.cards)==set(TITLES))
    def handle_starttag(self,tag,attrs):
        a=dict(attrs);classes=(a.get("class") or "").split()
        if tag=="section" and "board-column" in classes:
            require(self.column is None and self.card is None)
            self.column=a.get("data-stage")
            require(self.column in STAGES and self.column not in self.stages)
            self.stages.append(self.column)
        if self.column is None:return
        if tag=="div":
            if self.card is not None:self.depth+=1
            if "board-card" in classes:
                require(self.card is None)
                self.card={"id":None,"title":None}
                self.depth=1
        if self.card is None:return
        if tag=="a":
            href=a.get("href") or ""
            # Issue detail links rendered for a card are source-proven.
            match=re.fullmatch(re.escape(ROOT)+r"/issues/([1-9][0-9]*)\?board=1&before=0&after=0",href)
            if match:
                require(self.anchor is None and self.card["id"] is None)
                n=int(match.group(1));require(n in TITLES)
                self.anchor=n;self.title_parts=[]
        if tag=="b" and self.anchor is not None:self.title_depth+=1
    def handle_data(self,data):
        if self.anchor is not None and self.title_depth:self.title_parts.append(data)
    def handle_endtag(self,tag):
        if self.column is None:return
        if self.card is not None:
            if tag=="b" and self.anchor is not None:
                require(self.title_depth>0);self.title_depth-=1
            if tag=="a" and self.anchor is not None:
                require(self.title_depth==0 and "".join(self.title_parts).strip()==TITLES[self.anchor])
                self.card["id"]=self.anchor;self.card["title"]=TITLES[self.anchor];self.anchor=None
            if tag=="div":
                self.depth-=1;require(self.depth>=0)
                if self.depth==0:
                    n=self.card["id"];require(n in TITLES and n not in self.cards)
                    require(self.card["title"]==TITLES[n])
                    self.cards[n]=self.column
                    self.card=None
        if tag=="section":
            require(self.card is None);self.column=None

def rattleforge(req,post,Form,generation):
    # This epoch is intentionally stricter than the compatible issue benchmark.
    require(type(generation) is int and generation>0)
    def read_board():
        st,body=req("GET",BOARD);require(st==200)
        return Board(body).cards,body
    def move(n,target,before):
        # Both card identity and mutation form must be fresh. No user/remote URL,
        # no guessed route, no stale version retry, no modifications beyond this fixture.
        current,html=read_board();require(current==before and current[n]!=target)
        matches=[]
        for f in Form(html).forms:
            attr,controls=f["attrs"],f["controls"]
            if (attr.get("method") or "").lower()!="post":continue
            action=attr.get("action") or ""
            if not action.startswith(ROOT+"/issues/"+str(n)+"?"):continue
            split=urlsplit(action)
            if split.scheme or split.netloc or split.fragment or split.path!=ROOT+"/issues/"+str(n):continue
            if not fixture_query(parse_qsl(split.query,strict_parsing=True),generation):continue
            versions=[a.get("value") for t,a in controls if t=="input" and a.get("name")=="version" and a.get("type")=="hidden"]
            if len(versions)!=1 or not positive(versions[0]):continue
            # Earlier releases render only the two destinations. The icon
            # switch also renders the current stage as a disabled button.
            stages=[a for t,a in controls if t=="button" and a.get("name")=="stage"]
            disabled=[a for a in stages if "disabled" in a]
            if disabled:
                if len(disabled)!=1 or disabled[0].get("value")!=current[n]:continue
                if any(a.get("aria-pressed")!=("true" if "disabled" in a else "false") for a in stages):continue
            buttons=[a.get("value") for a in stages if "disabled" not in a]
            if set(buttons)!=set(STAGES)-{current[n]} or len(buttons)!=2 or target not in buttons:continue
            # This is the ordinary HTML form; retain its exact repository/generation/issue/version.
            matches.append((action,{"version":versions[0],"stage":target}))
        require(len(matches)==1)
        st,_=post(*matches[0]);require(st==303)
        after=dict(before);after[n]=target
        observed,_=read_board();require(observed==after)
        return observed
    state,_=read_board()
    require(all(v=="todo" for v in state.values()))
    for n in (4,5,6):state=move(n,"doing",state)
    for n in (7,8,9):state=move(n,"done",state)
    expected={n:STAGES[(n-1)//3] for n in TITLES};require(state==expected)
    moved=move(1,"doing",state)
    require(moved=={**expected,1:"doing"})
    restored=move(1,"todo",moved);require(restored==expected)
    return {"status":"rf_board_contract_observed","cards":9,"columns":[3,3,3],"roundtrip":"todo-doing-todo","timed":False}

# The official Projects screenshot shows these two navigation labels. They
# identify rendered links, not hardcoded request URLs.
PROJECT_ROOT=ROOT+"/projects"
FIELD_NAMES={"title","name","content","description","board_type","card_type",
    "project_id","project","issue_id","board_id","column_id","status","_csrf"}
CONTROL_TYPES={"input","textarea","select","button"}
OPTION_LABELS={"basic kanban","basic","to do","in progress","done","uncategorized"}
UI_STATES={"navigation_missing","creation_link_missing","creation_form_missing",
           "creation_form_candidate_observed","ui_unavailable"}
def normalized(text):return " ".join(text.split()).lower()
def fixture_ui_path(value,project_only=True):
    """Recognize canonical paths in the disposable repository; never follow
    external links, query strings, encoded paths or general page data URLs."""
    if not isinstance(value,str) or not value.startswith("/") or value.startswith("//") or "\\" in value:return None
    if not re.fullmatch(r"/[A-Za-z0-9_/-]+",value):return None
    path=value.rstrip("/")
    if project_only:
        return path if path in {PROJECT_ROOT,PROJECT_ROOT+"/new"} else None
    # Metadata from project-related controls on the known issue page:
    # allow only symbolic local project path families for review, never execute.
    if not path.startswith(ROOT+"/"):return None
    tail=path[len(ROOT)+1:]
    if not re.fullmatch(r"(?:issues(?:/[1-9][0-9]{0,8})?/projects?|projects?(?:/(?:[1-9][0-9]{0,8}|new|edit|board|boards|card|cards|column|columns|move|issues?|assign)){0,4})",tail):return None
    return path

class ProjectUI(HTMLParser):
    def __init__(self,body):
        super().__init__();self.links=[];self.forms=[];self.data_paths=set()
        self.anchor=None;self.parts=[];self.current=None;self.option=None
        self.feed(body.decode("utf-8"));self.close()
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=="a" and self.anchor is None:
            self.anchor=a.get("href","");self.parts=[]
        if tag=="form":
            if self.current is None:
                self.current={"attrs":a,"controls":set(),"recognized_options":set(),"field_types":set()}
        elif tag in CONTROL_TYPES and self.current is not None:
            name=a.get("name")
            if name in FIELD_NAMES:
                self.current["controls"].add(name);self.current["field_types"].add((name,tag))
        if tag=="option" and self.current is not None:self.option=[]
        # Observe only restricted fixture project metadata. Do not process any
        # javascript, event handlers, hidden values or token-bearing query.
        for key in ("data-url","data-post-url","data-project-url"):
            if key in a:
                path=fixture_ui_path(a[key],project_only=False)
                if path:self.data_paths.add(path)
    def handle_data(self,text):
        if self.anchor is not None:self.parts.append(text)
        if self.option is not None:self.option.append(text)
    def handle_endtag(self,tag):
        if tag=="a" and self.anchor is not None:
            self.links.append((normalized(" ".join(self.parts)),self.anchor));self.anchor=None
        if tag=="option" and self.option is not None:
            label=normalized(" ".join(self.option))
            if self.current is not None and label in OPTION_LABELS:self.current["recognized_options"].add(label)
            self.option=None
        if tag=="form" and self.current is not None:
            self.forms.append(self.current);self.current=None
    def nav(self,label,allowed):
        choices=set()
        for text,href in self.links:
            if text!=label and not (label=="projects" and re.fullmatch(r"projects [0-9]+",text)):continue
            local=fixture_ui_path(href)
            if local==allowed:choices.add(local)
        require(len(choices)<=1)
        return next(iter(choices),None)

def inspect_project_ui(req):
    out={"status":"ui_unavailable","project_navigation":False,"creation_link":False,
         "candidate_form":None,"issue_project_control_paths":[]}
    try:
        # Private fixture code page was already successfully read under the
        # ordinary authenticated roster; only actual recognized hyperlinks
        # are traversed. No candidate action is submitted.
        st,body=req("GET",ROOT+"/src/branch/main");require(st==200)
        page=ProjectUI(body);project_path=page.nav("projects",PROJECT_ROOT)
        if project_path is None:
            out["status"]="navigation_missing";return out
        out["project_navigation"]=True
        st,body=req("GET",project_path);require(st==200)
        project_page=ProjectUI(body);create_path=project_page.nav("new project board",PROJECT_ROOT+"/new")
        if create_path is None:
            out["status"]="creation_link_missing";return out
        out["creation_link"]=True
        st,body=req("GET",create_path);require(st==200)
        create_page=ProjectUI(body)
        candidates=[]
        for f in create_page.forms:
            a=f["attrs"];method=(a.get("method") or "").lower()
            action=fixture_ui_path(a.get("action") or create_path)
            if method!="post" or action not in (PROJECT_ROOT,PROJECT_ROOT+"/new"):continue
            names=f["controls"]
            if not ({"title","name"} & names):continue
            candidates.append({"action":action,"method":"post",
                               "recognized_fields":sorted(names),
                               "recognized_board_options":sorted(f["recognized_options"])})
        if len(candidates)!=1:
            out["status"]="creation_form_missing";return out
        out["candidate_form"]=candidates[0];out["status"]="creation_form_candidate_observed"
        # Issue pages likewise belong to the already checked nine-card fixture.
        # Collect only local project control action shapes; no POST/PATCH.
        paths=set()
        for n in (1,4):
            st,body=req("GET",ROOT+"/issues/"+str(n));require(st==200)
            issue=ProjectUI(body);paths.update(issue.data_paths)
            for form in issue.forms:
                if not ({"project_id","project","board_id","column_id"} & form["controls"]):continue
                action=fixture_ui_path(form["attrs"].get("action"),project_only=False)
                if action:paths.add(action)
        require(len(paths)<=32);out["issue_project_control_paths"]=sorted(paths)
        return out
    except Exception:
        return {"status":"ui_unavailable","project_navigation":False,"creation_link":False,
                "candidate_form":None,"issue_project_control_paths":[]}

def validate_ui(doc):
    require(type(doc) is dict and set(doc)=={"status","project_navigation","creation_link","candidate_form","issue_project_control_paths"})
    require(doc["status"] in UI_STATES and type(doc["project_navigation"]) is bool and type(doc["creation_link"]) is bool)
    form=doc["candidate_form"]
    if form is not None:
        require(doc["status"]=="creation_form_candidate_observed" and doc["project_navigation"] and doc["creation_link"])
        require(type(form) is dict and set(form)=={"action","method","recognized_fields","recognized_board_options"})
        require(form["action"] in (PROJECT_ROOT,PROJECT_ROOT+"/new") and form["method"]=="post")
        fields=form["recognized_fields"];opts=form["recognized_board_options"]
        require(type(fields) is list and set(fields)<=FIELD_NAMES and bool({"name","title"} & set(fields)) and len(fields)==len(set(fields)))
        require(type(opts) is list and set(opts)<=OPTION_LABELS and len(opts)==len(set(opts)))
    elif doc["status"]=="creation_form_candidate_observed":require(False)
    paths=doc["issue_project_control_paths"]
    require(type(paths) is list and len(paths)<=32 and all(fixture_ui_path(p,project_only=False)==p for p in paths))
    require(len(paths)==len(set(paths)))
    return doc

def forgejo(req):
    # Authenticate in the existing private fixture. All requests are either
    # official local API discovery or recognized fixture navigation GETs.
    status,body=req("GET","/api/v1/version")
    require(status==200)
    version=json.loads(body).get("version")
    require(version==PIN)
    ui=inspect_project_ui(req);validate_ui(ui)
    status,body=req("GET","/swagger.v1.json")
    if status!=200:
        return {"status":"forgejo_schema_unavailable_ui_discovery","version":PIN,"schema_sha256":None,"candidate_operations":[],"ui":ui,"timed":False}
    try:
        doc=json.loads(body);paths=doc.get("paths")
        require(type(paths) is dict and 0<len(paths)<=10000)
    except Exception:
        return {"status":"forgejo_schema_unavailable_ui_discovery","version":PIN,"schema_sha256":None,"candidate_operations":[],"ui":ui,"timed":False}
    # This is discovery metadata only, never executable instructions. Whitelist
    # symbolic repository API templates and standard HTTP verbs; never retain
    # OpenAPI bodies, examples, URL servers or secret parameters.
    operations=[]
    for path,entries in paths.items():
        if not isinstance(path,str) or len(path)>180 or not re.fullmatch(r"/repos/\{owner\}/\{repo\}(?:/(?:[A-Za-z0-9_-]+|\{[A-Za-z0-9_-]+\})){1,8}",path):continue
        if not any(seg in ("project","projects","board","boards","kanban","columns") for seg in path.split("/")):continue
        if type(entries) is not dict:continue
        for method in ("get","post","put","patch","delete"):
            if method in entries and type(entries[method]) is dict:
                operations.append({"path_template":path,"method":method})
    require(len(operations)<=128)
    return {"status":"forgejo_schema_observed_not_executed","version":PIN,
            "schema_sha256":hashlib.sha256(body).hexdigest(),
            "candidate_operations":sorted(operations,key=lambda v:(v["path_template"],v["method"])),"ui":ui,"timed":False}

def probe(kind,req,post,Form,generation):
    try:
        if kind=="rattleforge":return rattleforge(req,post,Form,generation)
        if kind=="forgejo":return forgejo(req)
    except Exception:pass
    return {"status":"kanban_probe_unavailable","timed":False}

def validate_probe(kind,doc):
    """Strictly bound diagnostic artifact schema; no arbitrary data or claims."""
    require(type(doc) is dict and doc.get("timed") is False)
    stat=doc.get("status")
    if stat=="kanban_probe_unavailable":
        require(set(doc)=={"status","timed"});return doc
    if kind=="rattleforge":
        require(doc=={"status":"rf_board_contract_observed","cards":9,"columns":[3,3,3],"roundtrip":"todo-doing-todo","timed":False})
        return doc
    require(kind=="forgejo" and set(doc)=={"status","version","schema_sha256","candidate_operations","ui","timed"})
    require(doc["version"]==PIN);validate_ui(doc["ui"])
    if stat=="forgejo_schema_unavailable_ui_discovery":
        require(doc["schema_sha256"] is None and doc["candidate_operations"]==[]);return doc
    require(stat=="forgejo_schema_observed_not_executed" and isinstance(doc["schema_sha256"],str) and re.fullmatch(r"[a-f0-9]{64}",doc["schema_sha256"]))
    ops=doc["candidate_operations"];require(type(ops) is list and len(ops)<=128)
    seen=set()
    for op in ops:
        require(type(op) is dict and set(op)=={"method","path_template"})
        path,method=op["path_template"],op["method"]
        require(method in ("get","post","put","patch","delete") and isinstance(path,str) and len(path)<=180 and re.fullmatch(r"/repos/\{owner\}/\{repo\}(?:/(?:[A-Za-z0-9_-]+|\{[A-Za-z0-9_-]+\})){1,8}",path))
        require(any(seg in ("project","projects","board","boards","kanban","columns") for seg in path.split("/")))
        require((path,method) not in seen);seen.add((path,method))
    return doc
