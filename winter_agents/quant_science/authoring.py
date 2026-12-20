"""Development-only formula designer. No validation returns, broker or network in this interface."""
from __future__ import annotations

import random

from . import algebra,catalog,discovery
from ..strategy_rsi import author


def diagnosis(history):
    return list(dict.fromkeys(x["code"] for r in reversed(history[-3:])
                              for x in r.get("diagnosis",{}).get("issues",[])))


def _valid(archive,kind=()):
    return sorted([r for r in archive if r["score"]["ok"] and (not kind or r["origin"] in kind)],
                  key=lambda r:(r["priority"],r["identity"]),reverse=True)


def concepts(doc):
    sc=doc["science"]
    plan=doc["assignment"]["science"]
    rows=_valid(sc["search"]["archive"])
    available=set(sc["fields"])-set(sc.get("blocked",[]))
    fields=sorted(available.intersection(catalog.DEFS))
    descriptions={k:[catalog.DEFS[k][1],catalog.DEFS[k][3],catalog.DEFS[k][4]] for k in fields}
    for k in sorted(available-set(fields)):
        descriptions[k]=["factor","daily factor, units may differ","normalize before combining"]
    return dict(question=plan["question"],formula_language=algebra.GUIDE,models=descriptions,
                prior_issues=plan["prior"]["issues"],examples=[dict(expr=x["expression"],evidence=x["score"]["blocks"])
                           for x in rows[:4]],provenance="hypotheses only, gross next-day spread by training block in bp",
                changes=diagnosis(doc["attempts"]),last_formula=next(
                    (a["formula"] for a in reversed(doc["attempts"]) if a.get("model")),""))


def _independent(issues):
    lines=["known = valid(bar.qs_score)","positive = known and bar.qs_score > 0"]
    if "cost" in issues:
        lines+=["enter = positive and bar.day_start and bar.required",
                "leave = known and bar.qs_score < 0 and bar.day_start"]
    elif "late" in issues or "negative" in issues:
        lines+=["enter = positive and bar.day_start and bar.required",
                "leave = bar.last_hour or (known and bar.qs_score < 0)"]
    elif "drawdown" in issues:
        lines+=["enter = positive and bar.ready30 and bar.close > bar.vwap and bar.required",
                "leave = bar.close < bar.vwap or not positive"]
    else:
        lines+=["enter = positive and bar.day_start and bar.required",
                "leave = bar.day_end or (known and bar.qs_score < 0)"]
    lines.append("return enter, leave, 0, bar.position")
    return author._body(*lines)


def _rebuild(sc,history,plan,index):
    # Retain a useful parent, replace a broken one, and change an operator in response to actual errors.
    rows=_valid(sc["search"]["archive"])
    used={a["model"]["shape"] for a in history if a.get("model")}
    rng=random.Random(plan["seed"]+str(index))
    items=sorted([a for a in history if a.get("model") and a.get("train") and not a["duplicate"]],
                 key=lambda a:a["score"],reverse=True)
    reasons=diagnosis(history)
    cause=next((c for c in reasons if c in ("cost","unstable","drawdown","negative","silent","late","stop","sparse")),"")
    best=next((a for a in items if a["model"]["operators"]<15),None)
    primary=best["formula"] if best else rows[0]["expression"]
    parent=best["model"]["identity"] if best else rows[0]["identity"]
    from .mandate import FOCUS
    preferred=FOCUS.get(cause,())
    parents=[r for r in rows if r["operators"]<12 and r["identity"]!=parent]
    targets=[r for r in parents if any(catalog.DEFS.get(k,("",""))[1] in preferred for k in r["inputs"])]
    for k in range(8):
        if not parents:
            break
        second=rng.choice((targets or parents)[:10])
        expr=discovery.mutate(rng,primary,second["expression"],cause if k<4 else "")
        try:
            spec=algebra.describe(expr,sc["fields"])
        except ValueError:
            continue
        if spec["shape"] not in used:
            lineage=(best or {}).get("lineage",{})
            return dict(expression=spec["formula"],identity=spec["identity"],parents=[parent,second["identity"]],
                        origin="redesign",cause=cause,source_ids=sorted(set(second["source_ids"]+lineage.get("source_ids",[]))))
    return next((r for r in rows if r.get("deployed_shape",r["shape"]) not in used),None)


def propose(doc,topic,index):
    sc=doc["science"]
    plan=doc["assignment"]["science"]
    search=sc["search"]
    history=doc["attempts"]
    if index<2 or len(search["orders"])!=3:
        return None
    roles=["A","B","AB"]
    issues=diagnosis(history)
    if index<5:
        kind=roles[index-2]
        row=next(x for x in search["archive"] if x.get("identity")==search["orders"][index-2])
        from ..continuous import design
        raw=design._build(topic,doc["event_terms"],"control")["source"]
        if "state = True" not in raw:
            raise ValueError("原對照程式無法只替換狀態條件。")
        code=raw.replace("state = True","state = valid(bar.qs_score) and bar.qs_score > 0")
        title={"A":"單一模型 A","B":"單一模型 B","AB":"聯合模型 A + B"}[kind]
        description="只改背景篩選，事件、退出、成本和倉位規則沿用 V1。"
    else:
        used={x["model"]["shape"] for x in history if x.get("model")}
        row=None
        if index==5:
            turn=plan.get("ordinal",1)
            # Rotate the reserved investigator slot, retaining one for independent retests.
            order=[("equation",),("paper_test",),("retest",),("paper_relation",)]
            first=order.pop((turn-1)%4)
            for origins in [first,*order,("mutation",)]:
                options=_valid(search["archive"],origins)
                if origins==("equation",):
                    options.sort(key=lambda x:(len(x["formula"]),x["priority"]),reverse=True)
                if origins in (("paper_relation",),("paper_test",)) and options:
                    j=((turn-1)//4)%len(options)
                    options=options[j:]+options[:j]
                row=next((x for x in options if x.get("deployed_shape",x["shape"]) not in used),None)
                if row:
                    break
        elif index==7:
            from .calibration import FIELDS
            variant=next((x for x in _valid(search["archive"],("primitive",))
                          if set(x["inputs"]).intersection(FIELDS)
                          and x.get("deployed_shape",x["shape"]) not in used),None)
            if variant:
                row=dict(variant,origin="calibrated")
        if not row and index in (7,10):
            row=next((x for x in _valid(search["archive"],("mutation","factor","equation","experts"))
                      if x.get("deployed_shape",x["shape"]) not in used),None)
        if not row:
            row=_rebuild(sc,history,plan,index)
        if row is None:
            return None
        kind=row["origin"]
        title={"calibrated":"估計參數後的預測挑戰",
               "equation":"驗證文獻改寫","retest":"新樣本重測舊公式","paper_relation":"測試文獻啟發的組合",
               "paper_test":"從合成測試進入市場回測","experts":"動態預測組合",
               "factor":"外部因子挑戰","mutation":"交叉組合實驗","redesign":"失效後改寫模型"}.get(kind,"新模型")
        description="撤去原事件，直接以昨日模型輸出決定進場。"
        if issues:
            description+="依開發期的 "+ "、".join(issues[:3]) +" 改選變數、平滑或退出規則。"
        code=_independent(issues)
    trial=author.hypothesis("interaction" if kind=="AB" else "regime" if index<5 else "new_theory",
                            title+" · "+plan["role"],description,plan["falsifier"],code)
    trial.update(formula=row["expression"],intervention="model_"+kind,
                 lineage=dict(origin=kind,parents=row.get("parents",[]),proposal=row["identity"],
                              source_ids=row["source_ids"],issues=issues[:4],equation=row.get("equation","")))
    return trial
