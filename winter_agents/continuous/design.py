"""Protocol-driven executable controls, counterfactuals and learned strategy transformations."""
from __future__ import annotations

import numpy as np
from ..strategy_rsi import author, machine, methods, mine, remedy, synthesis
from . import planner


def _criterion(frames, field, side):
    if field in planner.SPECIAL:
        return "bar."+field
    if field not in planner.FEATURES or side not in ("high","low"):
        raise ValueError("研究課題引用了未批准的特徵。")
    data=np.concatenate([f[field].to_numpy(dtype=float) for f in frames.values()])
    data=data[np.isfinite(data)]
    if len(data)<12:
        raise ValueError("可用開發事件不足以估計分組門檻。")
    high=side=="high"
    threshold=round(float(np.quantile(data,.75 if high else .25)),9)
    return f"(valid(bar.{field}) and bar.{field} {'>' if high else '<'} {threshold})"


def terms(frames, topic):
    anchor=topic["anchor"]
    direct=_criterion(frames,anchor,topic["direction"])
    other="low" if topic["direction"]=="high" else "high"
    opposite=(_criterion(frames,"range_break","high") if anchor in planner.SPECIAL
              else _criterion(frames,anchor,other))
    context=_criterion(frames,topic["context"],topic["condition"])
    frequency=("bar.h4_ready" if anchor.startswith("h4_") else
               "bar.d1_ready" if anchor.startswith("d1_") else
               "bar.day_start" if anchor in ("daily_return","gap") else "bar.ready30")
    return dict(event=direct, opposite=opposite, context=context, clock=frequency)


def _build(topic, expressions, kind, issue=None):
    e=expressions
    event=e["opposite"] if kind=="contrast" else e["event"]
    ctx=e["context"]
    test=kind not in ("control","hold","timing","contrast","unfiltered")
    lines=[f"event = {event} and {e['clock']}", f"state = {ctx}" if test else "state = True",
           "setup = event and state","enter = setup and bar.required"]
    leave="bar.close < ema(bar.close, 24) and bar.ready30"
    anchor="0"
    title="單一事件對照組"
    change="只用原始事件，等下一根開盤，價格跌破移動平均時退出。"
    method="baseline"
    if kind=="hold":
        method,title="lower_turnover","延長持倉的單變量對照"
        leave="bar.daily_down and bar.close < bar.prev_day_close and bar.day_end"
        change="保留進場，退出改為前日下跌且今日收市延續跌勢。"
    elif kind=="contrast":
        method,title="counterexample","相反條件對照"
        change=("以一般區間突破替換中樞事件，退出和資金規則不變。" if topic["anchor"] in planner.SPECIAL
                else "切換至同一變量的另一端分組，退出和資金規則不變。")
    elif kind in ("timing","reclaim"):
        method,title="confirm_after","記住事件後等待收復"
        change="不追第一個訊號，等待價格突破事件高點。若先破低點就取消。"
        lines += ["enter = False","if memory.armed:","    memory.age = memory.age + 1",
                  "    if bar.low < memory.anchor or memory.age > 24:","        memory.armed = False",
                  "    elif bar.close > memory.trigger and bar.required:","        enter = True",
                  "        memory.armed = False","if setup and not enter:",
                  "    memory.armed = True","    memory.age = 0","    memory.anchor = bar.low",
                  "    memory.trigger = bar.high"]
        if kind=="reclaim":
            anchor="memory.anchor if enter else 0"
            method,title="reclaim","分組後收復，使用事件低點保護"
            leave="bar.ready30 and bar.close < bar.vwap"
    elif kind=="sequence":
        method,title="sequence","先觀察狀態，再等第二次事件"
        change="事件與條件可錯開，僅在先前狀態成立並重現訊號時進場。"
        lines += ["if bar.day_start:","    memory.count = 0","enter = event and memory.count > 0 and bar.required",
                  "if enter:","    memory.count = 0","elif state and not event:","    memory.count = 1"]
        leave="bar.bear5_event or (bar.day_end and bar.position < 0.4)"
    elif kind=="trail":
        method,title="trail","分組訊號與走勢失效退出"
        change="記錄近期高位，以實際波幅檢驗持續性。"
        lines += ["if bar.day_start or enter:","    memory.peak = bar.close",
                  "memory.peak = max(memory.peak, bar.close)"]
        leave="valid(bar.atr12) and bar.close < memory.peak - bar.atr12 * 2"
    elif kind=="unfiltered":
        method,title="new_theory","挑戰事件限制"
        change="撤回原進場，只檢查背景條件是否已有相同解釋力。"
        lines += [f"enter = {ctx} and {e['clock']} and bar.required"]
    elif kind!="control":
        method,title="regime","加入背景條件作對照"
        change="只增加一個分組條件，維持原始退出及資金規則。"
    lines.append(f"return enter, {leave}, {anchor}, bar.position")
    if issue:
        change="回應「"+issue+"」。"+change
    result=author.hypothesis(method,title+" · "+planner.FEATURES[topic["anchor"]],change,
                         topic["falsifier"],author._body(*lines))
    result["intervention"]=kind
    return result


def paired(t):
    return {"hold":"hold","contrast":"contrast","timing":"timing"}.get(t["family"],"regime")


def propose(doc,topic,frames,index):
    """Keep a registered pair. Later branches respond to actual failures, including a learned tree."""
    expressions = doc["event_terms"]
    if index<2:
        return _build(topic,expressions,"control" if not index else paired(topic))
    if doc.get("science") and index not in (8,11):
        from ..quant_science import authoring
        candidate=authoring.propose(doc,topic,index)
        if candidate:
            return candidate
    history=doc["attempts"]
    last=history[-1]
    issues=[x["code"] for x in last.get("diagnosis",{}).get("issues",[])]
    used={a.get("shape") for a in history}|set(doc.get("cross_avoid",[]))
    def different(proposal):
        return proposal and machine.describe(proposal["source"])["shape"] not in used
    if index>1 and last.get("train"):
        p=remedy.propose(last)
        if different(p):
            return p
    choices=[]
    preferred=methods.priority(doc["policy"],issues)
    for action in preferred:
        if action in ("lower_turnover","confirm_after","reclaim","sequence","trail","regime","counterexample"):
            choices.append({"lower_turnover":"hold","confirm_after":"timing","counterexample":"contrast"}.get(action,action))
    cause={"cost":"hold","late":"trail","silent":"unfiltered","sparse":"sequence","stop":"timing",
           "drawdown":"regime","unstable":"regime","negative":"contrast","missing":"reclaim"}
    choices.extend(cause[x] for x in issues if x in cause)
    # Search entirely new predicates and control flow if a branch is failing, even for a repeated topic.
    if index in (3,6,9,11):
        for extra in range(2):
            revision=index+extra+doc.get("generation",0)
            horizon=48 if "cost" in issues else 24
            item=synthesis.generate(frames,doc["plan"],horizon,revision,
                                    **mine.search_log(doc,"tree",horizon=horizon,revision=revision))
            if different(item):
                return item
    issue=next((x["title"] for x in last.get("diagnosis",{}).get("issues",[])),None)
    for kind in dict.fromkeys(choices+["regime","contrast","timing","hold","sequence","trail","unfiltered","reclaim"]):
        item=_build(topic,expressions,kind,issue)
        if different(item):
            return item
    return None
