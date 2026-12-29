"""Pure rules shared by the scheduler and the Actions simulator."""
import json
import math
import re
from zoneinfo import ZoneInfo
import yaml

EVENTS = {"push", "pull_request", "tag", "schedule", "manual", "api", "webhook", "pipeline"}
NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")
PARAM = re.compile(r"[A-Z][A-Z0-9_]{0,47}")
REPORT_FILE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}\.json")


def check(ok, message):
    if not ok:
        raise ValueError(message)


class Strict(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        check(len(result) == len(node.value), "duplicate key")
        return result

    def compose_node(self, parent, index):
        check(not self.check_event(yaml.AliasEvent), "aliases disabled")
        return super().compose_node(parent, index)


# YAML 1.2 boolean spelling keeps "on" a string.
Strict.yaml_implicit_resolvers = {
    key: [entry for entry in values if entry[0] != "tag:yaml.org,2002:bool"]
    for key, values in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
Strict.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile("^(true|false)$"), list("tf"))


def names(items):
    return isinstance(items, list) and all(isinstance(v, str) and NAME.fullmatch(v) for v in items)


def matches(pattern, value):
    # '*' is local to one component. '**' spans zero or more components.
    parts = value.split("/")
    reachable = {0}
    for piece in pattern.split("/"):
        if not reachable:
            break
        if piece == "**":
            reachable = set(range(min(reachable), len(parts) + 1))
        else:
            import fnmatch
            reachable = {i+1 for i in reachable if i < len(parts) and fnmatch.fnmatchcase(parts[i], piece)}
    return len(parts) in reachable


def cron(expr, now):
    fields = expr.split()
    check(len(fields) == 5, "expected five cron fields")
    result = []
    for field, low, high, current in zip(fields, (0,0,1,1,0), (59,23,31,12,6),
                                         (now.minute, now.hour, now.day, now.month, now.isoweekday()%7)):
        hits = set()
        for term in field.split(","):
            span, sep, step = term.partition("/")
            stride = int(step) if sep else 1
            start, _, end = span.partition("-")
            a,b = (low,high) if span == "*" else (int(start),int(end or start))
            check(low <= a <= b <= high and stride > 0, "invalid cron range")
            hits.update(range(a,b+1,stride))
        result.append(current in hits)
    day = result[2] and result[4] if "*" in (fields[2], fields[4]) else result[2] or result[4]
    return result[0] and result[1] and day and result[3]


def benchmark_config(bench, jobs):
    check(isinstance(bench, dict) and set(bench) <= {
        "job", "baseline", "results", "repeats", "metrics", "on_regression"
    }, "invalid benchmarks settings")
    if "job" not in bench and len(jobs) == 1:
        bench["job"] = next(iter(jobs))
    name = bench.get("job")
    check(isinstance(name, str) and name in jobs and "secret" not in jobs[name],
          "benchmarks.job must name one unprotected job")
    check(type(bench.get("repeats", 1)) is int and 1 <= bench.get("repeats", 1) <= 15, "benchmarks.repeats")
    check(bench.get("on_regression", "warn") in ("warn", "fail"), "benchmarks.on_regression")
    check(isinstance(bench.get("baseline"), str) and 1 <= len(bench["baseline"]) <= 200
          and not any(ord(c) < 33 for c in bench["baseline"]), "benchmarks.baseline")
    check(isinstance(bench.get("results"), str) and REPORT_FILE.fullmatch(bench["results"]), "benchmarks.results")
    metrics = bench.get("metrics")
    check(isinstance(metrics, dict) and 1 <= len(metrics) <= 16 and names(list(metrics)), "benchmarks.metrics")
    for metric, rule in metrics.items():
        check(isinstance(rule, dict) and set(rule) <= {"better", "tolerance", "unit"}
              and rule.get("better") in ("higher", "lower"), metric)
        check(isinstance(rule.get("unit", ""), str) and len(rule.get("unit", "")) <= 16, metric)
        tolerance = rule.get("tolerance", 0)
        if isinstance(tolerance, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?%", tolerance):
            tolerance = float(tolerance[:-1])
        check(type(tolerance) in (float, int) and 0 <= tolerance <= 100 and math.isfinite(tolerance), metric)
        rule["tolerance"] = tolerance


def parse(source, templates=None):
    check(len(source.encode()) <= 16384, "configuration too large")
    doc = yaml.load(source, Loader=Strict)
    check(isinstance(doc,dict), "expected mapping")
    if "extends" in doc:
        key = doc.pop("extends")
        check(isinstance(key,str) and key in (templates or {}), "unknown template")
        doc = {**templates[key], **doc}
    check(set(doc) <= {"triggers","jobs","required","parallel","cancel_stale","prefer_pr","protected_tags","environments","benchmarks"}, "unknown setting")
    rules, jobs = doc["triggers"], doc["jobs"]
    check(isinstance(rules,dict) and rules and set(rules)<=EVENTS, "invalid triggers")
    check(isinstance(jobs,dict) and 1<=len(jobs)<=32 and names(list(jobs)), "invalid jobs")
    for option in ("cancel_stale","prefer_pr"):
        check(type(doc.get(option,True)) is bool, option)
    check(type(doc.get("parallel",4)) is int and 1<=doc.get("parallel",4)<=16, "parallel")
    for key in ("required","protected_tags","environments"):
        items=doc.get(key,[])
        check(isinstance(items,list) and all(isinstance(v,str) and 0<len(v)<=200 for v in items),key)
    check(set(doc.get("required",[])) <= jobs.keys(), "unknown required job")
    for event,rule in rules.items():
        check(isinstance(rule,dict) and set(rule)<={"branches","target","pattern","paths","actions","enabled","approval","cron","timezone","branch","inputs","after","status"},event)
        for flag in ("enabled","approval"):
            check(type(rule.get(flag,True)) is bool, flag)
        for key in ("branches","paths","actions"):
            check(isinstance(rule.get(key,[]),list) and all(isinstance(v,str) and len(v)<=200 for v in rule.get(key,[])),key)
        for key in ("target","pattern","branch","after","status"):
            check(isinstance(rule.get(key,""),str),key)
        check(isinstance(rule.get("inputs",[]),list) and all(PARAM.fullmatch(v) for v in rule.get("inputs",[])), "inputs")
        if event=="schedule":
            from datetime import datetime
            cron(rule["cron"],datetime.now(ZoneInfo(rule.get("timezone","UTC"))))
        if event=="pipeline":
            check(rule["after"] in EVENTS-{"pipeline"} and rule.get("status","success") in ("success","failed"),"pipeline")
    done=set()
    for name,job in jobs.items():
        check(isinstance(job,dict) and set(job)<={"run","runner","needs","on","approval","cpu","memory","timeout","environment","secret","target","paths"},name)
        check(NAME.fullmatch(job["runner"]) and isinstance(job["run"],str) and 0<len(job["run"].encode())<=512 and "\0" not in job["run"],name)
        check(names(job.get("needs",[])) and set(job.get("needs",[]))<=jobs.keys(),"needs")
        check(names(job.get("on",[])) and set(job.get("on",[]))<=rules.keys(),"on")
        check(type(job.get("approval",False)) is bool or job["approval"]=="required","approval")
        check(isinstance(job.get("paths",[]),list) and all(isinstance(v,str) for v in job.get("paths",[])),"paths")
        for key,cap in (("cpu",180),("memory",512),("timeout",300)):
            check(type(job.get(key,cap)) is int and 1<=job.get(key,cap)<=cap,key)
        if "environment" in job:
            check(job["environment"] in doc.get("environments",[]),"unknown environment")
        if "secret" in job or "target" in job:
            check("environment" in job and job.get("on")==["tag"] and doc.get("protected_tags"),"secret requires protected tag and environment")
            check(all(type(job[k]) is int and job[k]>0 for k in ("secret","target")),"secret/target")
    for _ in jobs:
        done.update(n for n,j in jobs.items() if set(j.get("needs",[]))<=done)
    check(len(done)==len(jobs),"dependency cycle")
    if "benchmarks" in doc:
        benchmark_config(doc["benchmarks"], jobs)
    return doc


def plan(doc,event,ref,files=(),target="",action="",params=None,open_pr=False):
    rule=doc["triggers"].get(event)
    params=params or {}
    check(isinstance(params,dict) and len(params)<=8 and all(PARAM.fullmatch(k) and isinstance(v,str) and len(v.encode())<=128 and "\0" not in v for k,v in params.items()),"invalid inputs")
    if rule is None or not rule.get("enabled",True):
        return {},["trigger disabled"]
    check(set(params)<=set(rule.get("inputs",[])), "undeclared inputs")
    if not any(matches(p,ref) for p in rule.get("branches",["**"])) or not matches(rule.get("pattern","**"),ref):
        return {},["ref does not match"]
    if "target" in rule and not matches(rule["target"],target):
        return {},["target does not match"]
    if "actions" in rule and action not in rule["actions"]:
        return {},["action does not match"]
    if event=="push" and open_pr and doc.get("prefer_pr",True):
        return {},["covered by PR"]
    def changed(spec):
        return "paths" not in spec or any(matches(p,f) for p in spec["paths"] for f in files)
    if not changed(rule):
        return {},["no matching paths"]
    selected,why={},[]
    protected=event=="tag" and any(matches(p,ref) for p in doc.get("protected_tags",[]))
    for name,j in doc["jobs"].items():
        if event not in j.get("on",[event]) or not changed(j):
            why.append(name+": event/path filter")
        elif "secret" in j and not protected:
            why.append(name+": unprotected tag")
        else:
            selected[name]={**j,"approval":bool(rule.get("approval") or j.get("approval") or "environment" in j or protected)}
    while True:
        skip=[n for n,j in selected.items() if not set(j.get("needs",[]))<=selected.keys()]
        if not skip:
            break
        for n in skip:
            del selected[n]
            why.append(n+": dependency skipped")
    return selected,why
