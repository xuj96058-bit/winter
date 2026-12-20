"""Retrieve prior negative development evidence, without granting authors any review fields."""
from __future__ import annotations

import json

from . import journal, mandate


def key(plan,snapshot,train):
    fields=("mode","basis","picks","entry","exit","must","code","goal","book","flat_daily",
            "objective","max_dd","symbols","source","draft_hash")
    definition={k:plan[k] for k in fields}
    if plan.get("higher"):
        definition["higher"]=True
    return mandate.fingerprint([definition,snapshot,train])


def read(doc):
    plan = doc["plan"]
    if plan["mode"]=="A":
        return {}
    scope = key(plan,doc["snapshot"],doc["periods"]["train"])
    history = []
    with journal.connection() as db:
        # Only retrieve explicit training fields. A study's fate, winner, validation and final are not projected.
        rows = db.execute("""WITH prior AS (SELECT id,CAST(doc AS TEXT) AS data FROM tasks
                     WHERE mode=? AND id<>? AND rowid<(SELECT rowid FROM tasks WHERE id=?)
                     ORDER BY rowid DESC LIMIT 100)
            SELECT id,json_extract(data,'$.plan') AS settings,json_extract(data,'$.periods.train'),
                   json_extract(data,'$.attempts')
            FROM prior WHERE json_extract(data,'$.snapshot')=? AND json_type(data,'$.shortlist')='array'""",
            (plan["mode"],doc["id"],doc["id"],doc["snapshot"]))
        for rid,raw_plan,period,prior in rows:
            if key(json.loads(raw_plan),doc["snapshot"],json.loads(period))!=scope:
                continue
            for a in json.loads(prior):
                if a["outcome"] not in ("disproved","invalid","duplicate","inconclusive"):
                    continue
                issues = [x["code"] for x in a.get("diagnosis",{}).get("issues",[])]
                history.append(dict(study=rid,index=a["index"],shape=a.get("shape"),behavior=a.get("behavior"),
                         method=a["method"],issues=issues,outcome=a["outcome"]))
    return dict(scope=scope,studies=list(dict.fromkeys(a["study"] for a in history)),
                rejected=list(dict.fromkeys(a["shape"] for a in history
                                  if a.get("shape") and a["outcome"] in ("disproved","duplicate"))),
                behaviors=list(dict.fromkeys(a["behavior"] for a in history if a.get("behavior"))),
                lessons=[dict(method=a["method"],issues=a["issues"],outcome=a["outcome"]) for a in history[:32]])


def revision(lessons,index):
    """Cycle through different labelling horizons, without looking at a held-out return."""
    failures = [x for item in lessons for x in item["issues"]]
    if failures.count("cost") or failures.count("late"):
        return (48,24,72,36,60)[index%5]
    return (24,6,36,18,48)[index%5]
