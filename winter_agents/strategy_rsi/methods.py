"""Research RSI over development traces. Adapters cannot modify admission or risk policy."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from ..lab_data_sources import canonical, digest
from . import author, critique, journal

ALLOWED = set(author.METHODS) | {"new_logic","lower_turnover","alternative_exit","new_theory","counterexample"}
DEFAULT = {"rules":{}}


def family(plan):
    return "-".join((plan["mode"],"open" if plan["mode"]=="C" else plan["basis"],plan["objective"],
                     "cloud" if plan["cloud"] else "local"))


def priority(method,issues):
    rules = method.get("rules",{})
    return list(dict.fromkeys(s for cause in issues for s in rules.get(cause,[])))


def active(plan):
    scope = family(plan)
    with journal.connection() as db:
        row = db.execute("SELECT id,weights FROM methods WHERE scope=? AND state='active'",(scope,)).fetchone()
    return dict(id=row[0],**json.loads(row[1])) if row else dict(id="base",rules={})


def _traces(attempts):
    # Explicit allowlist. Do not serialize the job itself, source, validation or holdout.
    result = []
    for item in attempts:
        m = item.get("train") or {}
        result.append(dict(method=item["method"],worked=bool(m) and not item.get("duplicate",False),
                       count=m.get("trades",0),net=m.get("return_pct",0),risk=m.get("drawdown_pct",0),
                       friction=m.get("cost_pct",0),stable=m.get("positive_blocks",0),
                       issues=[x["code"] for x in item.get("diagnosis",{}).get("issues",[])]))
    return result


def _quality(x):
    if not x["worked"] or not x["count"]:
        return -2.
    return round(max(-1,min(1,(x["net"]-x["risk"]-.25*x["friction"])/5))
                 + x["stable"]/3 - max(0,24-x["count"])/24,4)


def _probe(trace,method):
    if len(trace)<2:
        return dict(chosen=[],utility=-2.)
    order = priority(method,trace[0]["issues"])
    candidates = sorted(enumerate(trace[1:]),key=lambda x:
                        (order.index(x[1]["method"]) if x[1]["method"] in order else 999,x[0]))
    first = [item for _,item in candidates[:2]]
    return dict(chosen=[r["method"] for r in first],
                utility=round(sum(_quality(r)/(1+i) for i,r in enumerate(first)),5))


def _improve(trace,current,channel):
    result = {k:list(v) for k,v in current.get("rules",{}).items()}
    causes = trace[0]["issues"]
    pool = [x for x in trace[1:] if x["method"] in ALLOWED and x["worked"]]
    for cause in causes:
        def rank(x):
            coverage = int(cause not in x["issues"]) + min(x["count"]/24,1)
            value = _quality(x)
            if channel=="inv":
                return coverage-.1*len(x["issues"])
            if channel=="dom":
                return value
            return value+.55*coverage
        preferred = [x["method"] for x in sorted(pool,key=rank,reverse=True) if x["count"]>0]
        if preferred:
            result[cause] = list(dict.fromkeys([*preferred,*result.get(cause,[])]))[:3]
    return {"rules":result}


def _tree(method):
    return {"systemprompt.md":"Rank redesign operations after a failed research trial.",
            "tool-guidance.md":"Read only the fixed development trace. No changes to tests, budget, risk or execution.",
            "memory.md":canonical(method).decode()}


def _method(tree):
    base = _tree(DEFAULT)
    if set(tree)!=set(base) or any(tree[k].strip()!=base[k] for k in base if k!="memory.md"):
        raise ValueError("研究方法只能改動診斷與下一步的關聯。")
    obj = json.loads(tree["memory.md"])
    if not isinstance(obj,dict) or set(obj)!={"rules"} or not isinstance(obj["rules"],dict):
        raise ValueError("方法結構錯誤。")
    for cause,op in obj["rules"].items():
        if (cause not in critique.TITLES or not isinstance(op,list) or not 1<=len(op)<=3
                or not all(isinstance(x,str) and x in ALLOWED for x in op) or len(set(op))!=len(op)):
            raise ValueError("未知研究診斷或操作。")
    return obj


class _Adapter:
    def __init__(self, module, folder, trace, current):
        self.mod, self.folder, self.trace, self.current = module,folder,trace,current
        self.substrate = self
        spec = module._upstream("core.spec")
        self.spec = spec.BenchSpec(name="strategy-method",runs_root=folder,install_mode="workspace_config",
            prompts=spec.BenchPrompts(
                work="Replay an ordered policy on local training research traces.",
                domain_word="strategy research",
                inv_levers="Coverage, structural diversity and invalid operations.",
                dom_levers="Net performance, risk and transaction costs on development traces.",
                domain_guidance="Only prioritize recorded interventions. Never change validation rules.",
                deliverable_word="ordered method"),
            channels={role:spec.ChannelSpec(kind="opencode",model="local/trace-ranker") for role in ("proposer","selector")},
            leak_globs=("*holdout*","*validation*","*secret*","*grader*"))

    def surface(self):
        return self.mod.surface()

    def task_prompt(self,task_id):
        return "Which two structural changes should be tried first under an identical research budget?"

    def task_files(self,task_id):
        return None

    def domain_of(self,task_id):
        return "strategy-research"

    def validate_tree(self,tree):
        _method(tree)

    def execute(self,task_id,harness_dir,run_id,*,timeout=None):
        method = self.current
        if harness_dir:
            method = _method(self.mod._upstream("core.tree").read_tree(self.surface(),harness_dir))
        path = self.folder/"probes"/run_id
        path.mkdir(parents=True)
        (path/"trace.json").write_bytes(canonical(self.trace))
        (path/"response.json").write_bytes(canonical(_probe(self.trace,method)))
        return path

    def delivered(self,path):
        return (path/"response.json").is_file()

    def trajectory(self,path,*,obs_trunc=50000):
        return (path/"trace.json").read_text(encoding="utf8")[:obs_trunc]

    def deliverable_text(self,path):
        return (path/"response.json").read_text(encoding="utf8")

    def call(self,mission,context_dir,label,*,harvest,**kwargs):
        # This is a local deterministic proposer. No subprocess, model or file outside its own temporary tree.
        channel = "inv" if label.startswith("inv") else "dom" if label.startswith("dom") else "compose"
        method = _improve(self.trace,self.current,channel)
        if channel=="compose":
            # Compose INV and DOM only after their independent replays. Retain the highest-utility order.
            options = [_improve(self.trace,self.current,k) for k in ("inv","dom")]+[method]
            method = max(options,key=lambda o:_probe(self.trace,o)["utility"])
        where = self.mod._upstream("core.tree").write_tree(self.surface(),_tree(method),
                                                            self.folder/"options"/label)
        return self.mod._upstream("core.proposer").Reply(label=label,ok=True,attempts=1,
                text="<notes>Training-only "+channel+" replay</notes>",workspace=where)


def reflect(attempts,policy):
    """Run the installed, unmodified Harness² recursion core. Its four probes are policy replays."""
    from early_winter.workbench import research_harness2 as core
    trace = _traces(attempts)
    current = {"rules":policy["rules"]}
    if len(trace)<3:
        return dict(status="insufficient",probes=[],candidate=None)
    with TemporaryDirectory(prefix="w-rsi-") as tmp:
        folder = Path(tmp)
        a = _Adapter(core,folder,trace,current)
        run_dir = a.execute("method",None,"base")
        base = core._upstream("core.spec").RunView(label="base",run_id="base",run_dir=run_dir,
                                                  ok=True,delivered=a.delivered(run_dir))
        result = core._upstream("core.recursion").run_mode("seq","method",1,[base],adapter=a,prop=a,
                    work_dir=folder/"work",run_id_of=lambda x:x,base_tree=_tree(current),
                    propose_workers=1,rollout_workers=1)
        if not result.ok or result.fell_back or not all(v.ok and v.delivered for v in result.rollouts.values()):
            raise ValueError("Harness² 研究方法驗證不完整。")
        option = _method(result.trees[result.finals[-1]])
        probes = {label:json.loads(a.deliverable_text(v.run_dir)) for label,v in result.rollouts.items()}
        changed = option!=current and _probe(trace,option)["utility"]>=_probe(trace,current)["utility"]
        return dict(status="challenger" if changed else "no_change",upstream=core.UPSTREAM_COMMIT,
                    probes=probes,stages=result.to_dict()["stages"],candidate=option if changed else None)


def _coverage(doc):
    return dict(symbols=doc["plan"]["symbols"],**doc["periods"]["train"])


def _overlap(one,other):
    return (one["start"]<=other["end"] and other["start"]<=one["end"]
            and bool(set(one["symbols"]) & set(other["symbols"])))


def compare(doc,report):
    """Challenge only on later, non-overlapping development tasks. No promotion from one's own trace."""
    scope = family(doc["plan"])
    trace = _traces(doc["attempts"])
    region = _coverage(doc)
    when = journal.utc()
    parent = doc["policy"]["id"]
    info = dict(scope=scope,parent=parent,registered=None,tests=[],promoted=None)
    with journal.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT id FROM methods WHERE scope=? AND state='active'",(scope,)).fetchone()
        if parent != (row[0] if row else "base"):
            return {**info,"stale":True}
        if len(trace)>=3:
            queued = db.execute("""SELECT id,origin,weights FROM methods WHERE scope=? AND state='testing'
                                AND parent=? AND born<? ORDER BY born,id""",(scope,parent,doc["created"])).fetchall()
            for key,origin,raw in queued:
                origin_doc = json.loads(db.execute("SELECT doc FROM tasks WHERE id=?",(origin,)).fetchone()[0])
                earlier = [json.loads(r[0]) for r in db.execute("SELECT overlap FROM challenges WHERE method=?",(key,))]
                if any(_overlap(region,r) for r in [_coverage(origin_doc),*earlier]):
                    continue
                probe = _probe(trace,json.loads(raw))
                baseline = _probe(trace,doc["policy"])
                if probe["chosen"]==baseline["chosen"]:
                    continue
                difference = round(probe["utility"]-baseline["utility"],6)
                db.execute("INSERT OR IGNORE INTO challenges VALUES(?,?,?,?,?)",
                           (key,doc["id"],difference,canonical(region),when))
                values = [r[0] for r in db.execute("SELECT contrast FROM challenges WHERE method=?",(key,))]
                info["tests"].append(dict(id=key,difference=difference,total=len(values)))
                if len(values)>=3:
                    if sum(values)/len(values)>.1 and sum(v>0 for v in values)*3>=2*len(values):
                        db.execute("UPDATE methods SET state='retired',changed=? WHERE scope=? AND state='active'",(when,scope))
                        db.execute("UPDATE methods SET state='active',changed=? WHERE id=?",(when,key))
                        db.execute("UPDATE methods SET state='stale',changed=? WHERE scope=? AND state='testing'",(when,scope))
                        info["promoted"] = key
                        return info
                    db.execute("UPDATE methods SET state='rejected',changed=? WHERE id=?",(when,key))
        candidate = report.get("candidate")
        if candidate:
            _method(_tree(candidate))
            key = digest(canonical([scope,parent,candidate]))[:20]
            if db.execute("INSERT OR IGNORE INTO methods VALUES(?,?,?,?,'testing',?,?,?)",
                          (key,scope,parent,doc["id"],canonical(candidate),when,when)).rowcount:
                info["registered"] = key
    return info


def registry():
    with journal.connection() as db:
        return [dict(r) for r in db.execute("""SELECT id,scope,parent,origin,state,born,changed,
            (SELECT count(*) FROM challenges c WHERE c.method=m.id) AS tests FROM methods m ORDER BY changed DESC LIMIT 100""")]


def rollback(identifier):
    with journal.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT scope,parent FROM methods WHERE id=? AND state='active'",(identifier,)).fetchone()
        if not row:
            raise ValueError("只能撤回正在使用的研究方法。")
        now = journal.utc()
        db.execute("UPDATE methods SET state='reverted',changed=? WHERE id=?",(now,identifier))
        if row[1]!="base":
            if db.execute("UPDATE methods SET state='active',changed=? WHERE id=? AND scope=? AND state='retired'",
                          (now,row[1],row[0])).rowcount!=1:
                raise ValueError("上一版研究方法不存在。")
        db.execute("UPDATE methods SET state='stale',changed=? WHERE scope=? AND state='testing'",(now,row[0]))
        return row[1]
