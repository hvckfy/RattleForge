"""Pure rules shared by the scheduler and the Actions simulator."""
import itertools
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
    check(isinstance(name, str) and name in jobs and "target" not in jobs[name],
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


# A matrix is expanded after loading a reviewed policy. Never interpolate
# event inputs or matrix values into shell commands.
AXIS = re.compile(r"\$\{([A-Z][A-Z0-9_]{0,47})\}")
JOB_KEYS = {
    "run", "runner", "needs", "on", "approval", "environment", "secret", "secrets", "target", "paths",
    "cpu", "memory", "timeout", "cpus", "disk", "network", "image", "if", "when",
    "matrix", "outputs", "from", "artifacts", "cache", "api_scope", "import_artifacts", "finalize_on_cancel",
}
MAXIMUM = {"cpu": 604800, "memory": 1048576, "timeout": 86400, "cpus": 1024, "disk": 16777216}


def file_list(items):
    return isinstance(items, list) and 1 <= len(items) <= 16 and all(
        isinstance(path, str) and 1 <= len(path) <= 256
        and all(not part.endswith(".") and part.lower() not in (".git", ".rf-artifacts") and re.fullmatch(r"[a-zA-Z0-9._-]+", part)
                for part in path.split("/")) for path in items)


def validate_job(job, name):
    check(set(job) <= JOB_KEYS, name)
    check(job.get("when", "success") in ("success", "failure", "always"), "when")
    check(job.get("when") != "failure" or job.get("needs"), "failure requires needs")
    if "finalize_on_cancel" in job:
        check(job["finalize_on_cancel"] is True and job.get("when") == "always"
              and job.get("needs") and not job.get("approval")
              and not {"target", "environment", "from", "outputs", "cache", "artifacts"} & job.keys(),
              "cancel cleanup requires an unprivileged always job with dependencies")
    condition = job.get("if", {})
    check(isinstance(condition, dict) and set(condition) <= {"ref", "target", "action", "inputs"}, "if")
    for field in ("ref", "target", "action"):
        if field in condition:
            check(isinstance(condition[field], str) and 0 < len(condition[field]) <= 200, "if." + field)
    check(isinstance(condition.get("inputs", {}), dict) and all(
        isinstance(key, str) and PARAM.fullmatch(key) and isinstance(value, str) and len(value) <= 128
        for key, value in condition.get("inputs", {}).items()), "if.inputs")
    for key, cap in MAXIMUM.items():
        check(type(job.get(key, cap)) is int and 1 <= job.get(key, cap) <= cap, key)
    check(type(job.get("network", False)) is bool, "network")
    if "image" in job:
        image = job["image"]
        check(isinstance(image, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./_:@-]{0,511}", image), "image")
    if "artifacts" in job:
        check(file_list(job["artifacts"]), "artifacts")
    if "cache" in job:
        cache = job["cache"]
        check(isinstance(cache, dict) and set(cache) <= {"key", "paths", "files", "restore_keys"}
              and names([cache.get("key")]) and file_list(cache.get("paths"))
              and ("files" not in cache or file_list(cache["files"]))
              and names(cache.get("restore_keys", [])) and len(cache.get("restore_keys", [])) <= 8, "cache")
    outputs = job.get("outputs", [])
    check(names(outputs) and len(outputs) <= 8 and len(set(outputs)) == len(outputs)
          and all(PARAM.fullmatch(k) for k in outputs), "outputs")
    sources = job.get("from", {})
    check(isinstance(sources, dict) and len(sources) <= 8 and all(
        isinstance(k, str) and PARAM.fullmatch(k) and isinstance(v, str) for k, v in sources.items()), "from")
    if "secrets" in job:
        ids = job["secrets"]
        check("secret" not in job and isinstance(ids, list) and 1 <= len(ids) <= 8
              and all(type(v) is int and 0 < v < 2**63 for v in ids)
              and len(ids) == len(set(ids)), "secrets")
        job["secret"] = ids[0]
    if "api_scope" in job:
        check(job["api_scope"] == "release" and "secret" not in job
              and job.get("approval") == "required" and job.get("when","success") == "success",
              "release jobs require explicit approval and no secrets")
    if "import_artifacts" in job:
        check(job["import_artifacts"] is True and job.get("needs") and "target" in job
              and job.get("approval") != "trusted", "protected downloads require manual approval and needs")
    if "secret" in job or "api_scope" in job:
        check(not {"matrix", "outputs", "from", "artifacts", "cache"} & job.keys(),
              "protected jobs cannot use a matrix, outputs, artifact exports or cache")


def workflow_jobs(doc):
    """Inline reviewed multi-job workflows before expanding matrix axes."""
    definitions = doc.get("workflows", {})
    check(isinstance(definitions, dict) and len(definitions) <= 16 and names(list(definitions)), "workflows")
    for flow in definitions.values():
        check(isinstance(flow, dict) and set(flow) <= {"inputs", "jobs", "outputs"}, "workflow")
        steps = flow.get("jobs")
        check(isinstance(steps, dict) and 1 <= len(steps) <= 32 and names(list(steps)), "workflow jobs")
        for step in steps.values():
            check(isinstance(step, dict) and set(step) <= JOB_KEYS | {"extends"}, "nested workflow")
            check(names(step.get("needs", [])) and set(step.get("needs", [])) <= steps.keys(), "workflow needs")
        fields = flow.get("inputs", [])
        check(names(fields) and len(fields) == len(set(fields)) <= 8 and
              all(PARAM.fullmatch(k) for k in fields), "workflow inputs")
        exports = flow.get("outputs", {})
        check(isinstance(exports, dict) and len(exports) <= 8 and names(list(exports)), "workflow outputs")
        for key, source in exports.items():
            check(PARAM.fullmatch(key) and isinstance(source, str), "workflow output")
            producer, _, field = source.rpartition(".")
            check(producer in steps and PARAM.fullmatch(field), "workflow output")

    calls = {}
    for name, spec in doc["jobs"].items():
        check(isinstance(spec, dict), name)
        if "uses" in spec:
            check(set(spec) <= {"uses", "with", "on", "needs"} and isinstance(spec["uses"], str)
                  and spec["uses"] in definitions, "unknown or invalid workflow call")
            flow = definitions[spec["uses"]]
            values = spec.get("with", {})
            check(isinstance(values, dict) and set(values) == set(flow.get("inputs", [])) and
                  all(isinstance(v, str) and len(v.encode()) <= 128 and "\0" not in v for v in values.values()),
                  "workflow arguments")
            calls[name] = flow
    if not calls:
        return doc["jobs"], {}, doc.get("required", [])

    def dependencies(items):
        check(names(items) and set(items) <= doc["jobs"].keys(), "workflow dependencies")
        return [name + "." + step if step else name for name in items
                for step in (calls[name]["jobs"] if name in calls else [""])]

    flat, bindings = {}, {}
    for name, raw in doc["jobs"].items():
        if name in calls:
            flow = calls[name]
            after = dependencies(raw.get("needs", []))
            for step, spec in flow["jobs"].items():
                key = name + "." + step
                check(NAME.fullmatch(key) and key not in flat and key not in doc["jobs"], "workflow name collision")
                item = job_template(spec, doc.get("templates", {}))
                check(not {"secret", "secrets", "target", "api_scope", "environment"} & item.keys(),
                      "keep privileged jobs outside reusable workflows")
                needs = item.get("needs", [])
                check(names(needs) and set(needs) <= flow["jobs"].keys(), "workflow needs")
                item["needs"] = [name + "." + need for need in needs] or after
                if "from" in item:
                    check(isinstance(item["from"], dict) and all(isinstance(v,str) for v in item["from"].values()),
                          "workflow source")
                    item["from"] = {k:name+"."+v for k,v in item["from"].items()}
                if "on" in raw:
                    check(names(raw["on"]) and set(raw["on"]) <= doc["triggers"].keys(), "workflow events")
                    check(names(item.get("on", [])) and set(item.get("on", [])) <= doc["triggers"].keys(), "workflow events")
                    item["on"] = [event for event in raw["on"] if event in item.get("on", raw["on"])]
                flat[key], bindings[key] = item, raw.get("with", {})
            for source in flow.get("outputs", {}).values():
                producer, _, field = source.rpartition(".")
                item = flat[name + "." + producer]
                check(not item.get("matrix") and field in item.get("outputs", []), "workflow output not declared")
        else:
            item = job_template(raw, doc.get("templates", {}))
            needs = item.get("needs", [])
            item["needs"] = dependencies(needs)
            if "from" in item:
                check(isinstance(item["from"], dict), "from")
                translated = {}
                for k, source in item["from"].items():
                    check(isinstance(source,str), "from")
                    producer, _, field = source.rpartition(".")
                    if producer in calls:
                        mapping = calls[producer].get("outputs", {})
                        check(producer in needs and field in mapping, "workflow output not exposed")
                        source = producer + "." + mapping[field]
                    else:
                        check(not any(producer.startswith(call+".") for call in calls), "private workflow output")
                    translated[k] = source
                item["from"] = translated
            flat[name] = item
        check(len(flat) <= 32, "more than 32 workflow jobs")
    return flat, bindings, dependencies(doc.get("required", []))


def job_template(raw, templates):
    job = dict(raw)
    if "extends" in job:
        key = job.pop("extends")
        check(isinstance(key, str) and key in templates, "unknown job template")
        job = {**templates[key], **job}
    return job


def expand(doc):
    """Expand explicit axes and fan-in edges without persisting an enlarged policy."""
    templates = doc.get("templates", {})
    check(isinstance(templates, dict) and names(list(templates)) and len(templates) <= 32
          and all(isinstance(t, dict) and set(t) <= JOB_KEYS for t in templates.values()), "templates")
    jobs, groups = {}, {}
    expanded, bindings, required = workflow_jobs(doc)
    for name, raw in expanded.items():
        check(isinstance(raw, dict), name)
        job = job_template(raw, templates)
        validate_job(job, name)
        matrix = job.pop("matrix", {})
        check(isinstance(matrix, dict) and len(matrix) <= 8, "matrix")
        for key, values in matrix.items():
            check(isinstance(key, str) and PARAM.fullmatch(key) and names(values)
                  and values and len(set(values)) == len(values), "matrix axis")
        check(math.prod(map(len, matrix.values())) + len(jobs) <= 32, "more than 32 expanded jobs")
        check(isinstance(job.get("runner"), str), "runner")
        groups[name] = []
        for row in itertools.product(*matrix.values()):
            params = dict(zip(matrix, row))
            label = AXIS.sub(lambda m: params.get(m[1], ""), job["runner"])
            check(all(k in params for k in AXIS.findall(job["runner"])) and NAME.fullmatch(label), "runner")
            identifier = ".".join((name,) + row)
            check(NAME.fullmatch(identifier) and identifier not in jobs, "duplicate or invalid expanded name")
            values = bindings.get(name, {})
            check(not values.keys() & params.keys(), "workflow argument collides with matrix")
            groups[name].append(identifier)
            jobs[identifier] = {**job, "runner": label, "params": {**values, **params}}
    for job in jobs.values():
        check(names(job.get("on", [])), "on")
        needs = job.get("needs", [])
        check(names(needs) and set(needs) <= groups.keys(), "needs")
        job["needs"] = [part for key in dict.fromkeys(needs) for part in groups[key]]
        for ref in job.get("from", {}).values():
            producer, _, key = ref.rpartition(".")
            check(producer in job["needs"] and key in jobs[producer].get("outputs", []), "unknown output")
        params = set(job["params"])
        sources = set(job.get("from", {}))
        check(not params & sources, "parameter collision")
        for event, rule in doc["triggers"].items():
            if event in job.get("on", [event]):
                declared = set(rule.get("inputs", []))
                check(not declared & (params | sources), "parameter collision")
                check(len(params | sources) + min(8, len(declared)) <= 8, "too many job inputs")
    required = [part for key in required for part in groups[key]]
    return jobs, required


def condition_matches(condition, ref, target, action, params):
    for field, value in (("ref", ref), ("target", target), ("action", action)):
        if field in condition and not matches(condition[field], value):
            return False
    return all(key in params and matches(pattern, params[key])
               for key, pattern in condition.get("inputs", {}).items())


def parse(source, templates=None):
    check(len(source.encode()) <= 16384, "configuration too large")
    doc = yaml.load(source, Loader=Strict)
    check(isinstance(doc,dict), "expected mapping")
    if "extends" in doc:
        key = doc.pop("extends")
        check(isinstance(key,str) and key in (templates or {}), "unknown template")
        doc = {**templates[key], **doc}
    check(set(doc) <= {"triggers","jobs","required","parallel","cancel_stale","prefer_pr","protected_tags","environments","benchmarks","templates","workflows","concurrency"}, "unknown setting")
    if "concurrency" in doc:
        c = doc["concurrency"]
        check(isinstance(c, dict) and set(c) <= {"group", "mode", "scope"} and names([c.get("group")])
              and c.get("mode", "queue") in ("queue", "cancel")
              and c.get("scope", "repo") in ("repo", "ref"), "concurrency")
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
    jobs, _ = expand(doc)
    done=set()
    for name,job in jobs.items():
        check(NAME.fullmatch(job["runner"]) and isinstance(job.get("run"),str) and 0<len(job["run"].encode())<=512 and "\0" not in job["run"],name)
        check(names(job.get("on",[])) and set(job.get("on",[]))<=rules.keys(),"on")
        check(type(job.get("approval",False)) is bool or job["approval"] in ("required","trusted"),"approval")
        if job.get("approval") == "trusted":
            check("secret" in job and job.get("when","success") == "success",
                  "trusted requires a success-only deployment with a secret and target")
        check(isinstance(job.get("paths",[]),list) and all(isinstance(v,str) for v in job.get("paths",[])),"paths")
        if "environment" in job:
            check(job["environment"] in doc.get("environments",[]),"unknown environment")
        if "secret" in job or "target" in job or "api_scope" in job:
            branch = (job.get("on") == ["push"] and "secret" in job and
                      job.get("approval") in ("required","trusted") and not job.get("import_artifacts")
                      and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./_-]{0,199}", job.get("if", {}).get("ref","")))
            check("environment" in job and (branch or (job.get("on")==["tag"] and doc.get("protected_tags"))),
                  "protected job requires exact approved branch or protected tag and environment")
            keys = ("target",) if "api_scope" in job else ("secret", "target")
            check(all(type(job.get(k)) is int and 0 < job[k] < 2**63 for k in keys),"secret/target")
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
    for name,j in expand(doc)[0].items():
        if event not in j.get("on",[event]) or not changed(j):
            why.append(name+": event/path filter")
        elif not condition_matches(j.get("if", {}), ref, target, action, {**params, **j["params"]}):
            why.append(name+": condition not met")
        elif "target" in j and event != "push" and not protected:
            why.append(name+": unprotected tag")
        else:
            # A trusted candidate is still gated. Only the scheduler can
            # authorize dispatch, and a manual trigger gate takes precedence.
            gate = rule.get("approval") or j.get("approval") or "environment" in j or protected
            selected[name]={**j,"approval":"trusted" if gate == "trusted" else bool(gate)}
    while True:
        skip=[n for n,j in selected.items() if not set(j.get("needs",[]))<=selected.keys()
              and not (j.get("finalize_on_cancel") and selected.keys() & set(j["needs"]))]
        if not skip:
            break
        for n in skip:
            del selected[n]
            why.append(n+": dependency skipped")
    for j in selected.values():
        if j.get("finalize_on_cancel"):
            j["needs"] = [n for n in j["needs"] if n in selected]
    return selected,why
