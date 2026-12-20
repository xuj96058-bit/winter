"""Local strategy synthesis. The same gated Python interface also accepts cloud hypotheses."""
from __future__ import annotations

import textwrap

from . import mine, machine

METHODS = ("confirm_after","remember_pullback","dual_order","sequence","reclaim","interaction",
           "break_high","regime","rescue","trail","reverse","break_low","momentum","persistence","lower_turnover")


def _body(*pieces):
    src = machine.SIGNATURE+"\n"+textwrap.indent("\n".join(pieces).strip(),"    ")+"\n"
    return machine.describe(src)["source"]


def hypothesis(method, title, change, falsifier, source, *, origin="local",term=None):
    return dict(method=method,title=title,change=change,falsifier=falsifier,source=source,
                origin=origin,term=term)


def baseline(p):
    if p["basis"]=="python":
        return hypothesis("baseline","使用者的原版程式","保留提供的原始控制流程。",
                          "扣成本後失效或違反風險限制。",p["code"],origin="user")
    if p["basis"]=="formula":
        return hypothesis("baseline","使用者指定的進出場","原進出場公式逐根計算。",
                          "樣本不足或扣成本後無法重現。",
                          _body("enter = bar.rule_entry and bar.required",
                                "return enter, bar.rule_exit, 0, 0"), origin="formula")
    if p["basis"]=="chan":
        if p.get("higher") and p.get("cloud") and p["mode"]=="C":
            # The ordinary baseline is a 30m program. Let the authorized author
            # design the very first high-timeframe hypothesis from the draft.
            return None
        clauses = {"1":"bar.buy1","2":"(bar.buy2 and bar.bull5)","3":"(bar.buy3 and bar.bull5)"}
        body = ["enter = bar.required and bar.daily_up and ("+" or ".join(clauses[k] for k in p["picks"])+")",
                "stop = 0"]
        for k in p["picks"]:
            body.append(f"if enter and bar.buy{k} and bar.stop{k} < bar.close:\n    stop = max(stop, bar.stop{k})")
        body.extend(["rank = bar.close / stop if stop > 0 else 0",
                     "return enter, bar.exit and bar.bear5, stop, rank"])
        return hypothesis("baseline","原稿的同窗確認","使用 30 分鐘買點，一買可單獨成立，二、三買須有同日近期的 5 分鐘背馳。",
                          "事件很少重疊，或扣成本後的淨期望不為正。",_body(*body),origin="draft")
    return None


def _chan(p,method):
    picks = p["picks"]
    clauses = [f"bar.buy{k}" for k in picks if k!="1"]
    wait = method in ("confirm_after","dual_order") and bool(clauses)
    pull = method in ("remember_pullback","dual_order") and "3" in picks
    lines = ["enter = False","stop = 0","if bar.day_start:\n    memory.armed = False\n    memory.phase = min(2, memory.phase)"]
    if wait:
        lines += [
            "if memory.armed:",
            "    memory.age = memory.age + 1",
            "    if bar.low < memory.anchor or memory.age > 18 or not bar.daily_up:",
            "        memory.armed = False",
            "    elif bar.bull5_event:",
            "        enter = True",
            "        stop = memory.anchor",
            "        memory.armed = False",
        ]
    if pull:
        lines += [
            "if bar.breakout30:",
            "    memory.phase = 1",
            "    memory.level = bar.center_high",
            "if not bar.breakout30 and memory.phase and bar.low < memory.level:",
            "    memory.phase = 0",
            "if memory.phase == 1 and bar.top30:",
            "    memory.phase = 2",
            "if memory.phase == 2 and bar.bull5_event:",
            "    memory.phase = 3",
            "if bar.buy3:",
            "    if memory.phase == 3 and bar.daily_up and memory.level == bar.stop3:",
            "        enter = True",
            "        stop = max(stop, memory.level)",
            "    memory.phase = 0",
        ]
    if "1" in picks:
        lines += ["if bar.buy1 and bar.daily_up:",
                  "    enter = True","    stop = max(stop, bar.stop1)"]
    for k in picks:
        if k=="1":
            continue
        lines += [f"if bar.buy{k} and bar.daily_up:"]
        if wait:
            if method=="dual_order":
                lines += ["    if bar.bull5:", "        enter = True", f"        stop = max(stop, bar.stop{k})"]
            lines += ["    if not enter:", "        memory.armed = True",
                      "        memory.age = 0",f"        memory.anchor = bar.stop{k}"]
        else:
            lines += ["    if bar.bull5:", "        enter = True",f"        stop = max(stop, bar.stop{k})"]
    lines.extend(["enter = enter and bar.required and bar.close > stop",
                  "rank = stop / bar.close if enter else 0",
                  "return enter, bar.exit and bar.bear5, stop, rank"])
    note = {
        "confirm_after":("買點成立後等新背馳","先鎖定原失效價，最多等同日 18 根，跌破、逾期或換日即放棄。"),
        "remember_pullback":("記住回踩中的背馳","突破後確認頂分型，記住此後的底背馳，待同一中樞三買才進場。"),
        "dual_order":("同窗與前後次序並行","保留原確認，並測試回踩途中、買點成立後兩種次序。")
    }[method]
    return hypothesis(method,*note,"若未增加有效訊號，或新增路徑在成本後惡化，就拒絕此排序假說。",_body(*lines))


def _synthesize(plan,method,term):
    a,b = term["a"],term["b"]
    x,y = mine.render(a),mine.render(b)
    facts = mine.explain(a)+"、"+mine.explain(b)
    body = [f"setup = {x}",f"confirm = {y}", "enter = False", "stop = 0"]
    if method=="reverse":
        body[0] = "setup = "+mine.render([a[0],">" if a[1]=="<" else "<",a[2]])
        facts = "反向檢驗 "+facts
    if method in ("sequence","reclaim","rescue","persistence"):
        trigger = {"sequence":"confirm", "reclaim":"confirm and bar.close > memory.trigger",
                   "rescue":"bar.bottom5 and bar.close > bar.vwap",
                   "persistence":"memory.count >= 2 and bar.close > memory.trigger"}[method]
        body += [
            "if bar.day_start:", "    memory.armed = False",
            "if memory.armed:",
            "    memory.age = memory.age + 1",
            "    memory.count = memory.count + 1 if confirm else 0",
            "    if bar.low < memory.anchor or memory.age > 12:",
            "        memory.armed = False",
            f"    elif {trigger}:",
            "        enter = True",
            "        stop = memory.anchor",
            "        memory.armed = False",
            "if setup and not memory.armed and not enter and valid(bar.atr12):",
            "    memory.armed = True", "    memory.age = 0", "    memory.count = 0",
            "    memory.trigger = bar.high", "    memory.anchor = max(0, bar.low - bar.atr12)",
        ]
    elif method=="lower_turnover":
        cost = 2*(plan["book"]["fee_bps"]+plan["book"]["slip_bps"])/10000
        body += ["if bar.day_start:", "    memory.phase = 0",
                 "if setup and confirm and memory.phase == 0 and valid(bar.atr12):",
                 f"    if 3 * bar.atr12 / bar.close > {cost!r}:",
                 "        enter = True", "        memory.phase = 1"]
    elif method=="break_high":
        body += ["enter = setup and bar.close > lag(bar.high, 1) and bar.pressure > 0"]
    elif method=="break_low":
        body += ["enter = setup and bar.low_break < 0 and bar.lower_wick > bar.upper_wick"]
    elif method=="momentum":
        body += ["enter = setup and confirm and bar.momentum30 > 0 and bar.close > bar.vwap"]
    elif method=="regime":
        body += ["enter = setup and confirm and bar.vol12 < sma(bar.vol12, 24) and not bar.last_hour"]
    elif method=="interaction":
        body += ["enter = setup and confirm"]
    else:
        body += ["enter = setup and confirm and bar.close > bar.open"]
    if plan["mode"]=="B" and plan["basis"]=="chan":
        # Add a learned confirmation, retaining the original direction and entry anchor.
        body += ["enter = bar.required and (enter or (bar.rule_entry and setup))"]
    elif plan["mode"]=="B" and plan["basis"] in ("formula","python","idea"):
        body += ["enter = bar.required and (enter or (setup and bar.roc3 > 0))"]
    else:
        body += ["enter = enter and bar.required"]
    body += ["enter = enter and bar.close > stop",
             "rank = bar.pressure - bar.stretch * 0.1 if valid(bar.pressure) and valid(bar.stretch) else 0"]
    if method in ("trail","reclaim","rescue"):
        body += ["if enter:", "    memory.peak = bar.close", "elif memory.peak > 0:",
                 "    memory.peak = max(memory.peak, bar.close)",
                 "leave = memory.peak > 0 and bar.close < memory.peak - 2 * bar.atr12",
                 "if leave:", "    memory.peak = 0"]
    elif method in ("regime","sequence","persistence","momentum"):
        body += ["leave = bar.top5 and bar.close < bar.vwap or bar.bear5_event"]
    elif method in ("break_low","reverse"):
        body += ["leave = bar.stretch > 1 and bar.position < 0.5"]
    else:
        body += ["leave = bar.close < sma(bar.close, 12) and bar.roc3 < 0 and not enter"]
    body += ["return enter, leave, stop, rank"]
    descriptions = {
        "lower_turnover":("限制重複進場","每天只取首個近期振幅符合成本篩選的配對條件，退出沿用短均線轉弱規則。"),
        "sequence":("分步確認","先記住第一條件，等第二條件首次成立，跌穿錨點即取消。"),
        "reclaim":("收復訊號高位","等第二條件及價格收復前高，改用回落退出。"),
        "rescue":("等待止跌再入場","等底分型與價格重回均價，取消破底情境。"),
        "trail":("獲利回撤退出","條件共振後只在陽線入場，沿訊號後高點追蹤退出。"),
        "reverse":("推翻原方向","反轉先前第一項因子的方向，用反彈衰竭測試退出。"),
        "interaction":("雙因子共振","同時滿足開發資料找到的兩項條件，轉弱退出。"),
        "regime":("低波動環境","只在短期波動收縮時入場，排除尾盤。"),
        "break_high":("突破加買壓","保留第一項條件，改看前一根高位與量價壓力。"),
        "break_low":("破低後收回","保留第一項條件，以低位下影線重新定義反轉。"),
        "momentum":("順勢跟隨","條件共振時要求半小時動能與均價同向。"),
        "persistence":("連續性驗證","等待第二條件連續維持，並且升穿起點。"),
    }
    title,reason = descriptions[method]
    return hypothesis(method,title+" · "+facts,reason,
                      "若不能在多個時段抵銷成本、依賴個別股票或超過回撤限制，則推翻這個版本。",
                      _body(*body),term=term)


def choose(plan, attempts, terms, policy):
    """Failure-dependent branching. A candidate can replace its entire starting hypothesis in C."""
    if not attempts and (base:=baseline(plan)):
        return base
    used = {a["method"] for a in attempts}
    valid = [a for a in attempts if a.get("train")]
    last = valid[-1] if valid else {}
    issues = [item["code"] for item in last.get("diagnosis",{}).get("issues",[])]
    methods = []
    if plan["mode"]=="B" and plan["basis"]=="chan":
        if "timing" in issues or not valid:
            if "2" in plan["picks"] or "3" in plan["picks"]:
                methods.append("confirm_after")
            if "3" in plan["picks"]:
                methods.extend(["remember_pullback","dual_order"])
    if not attempts:
        methods.append("interaction")
    if "silent" in issues or "sparse" in issues:
        methods.extend(["sequence","interaction","persistence"])
    for code,key in (("cost","lower_turnover"),("stop","reclaim"),("late","trail"),("cost","regime"),("drawdown","rescue"),
                     ("negative","reverse"),("benchmark","momentum"),("unstable","break_high")):
        if code in issues:
            methods.append(key)
    methods.extend(["interaction","sequence","reclaim","reverse","regime","break_high","break_low",
                    "momentum","trail","rescue","persistence"])
    available = list(dict.fromkeys(k for k in methods if k not in used))
    if not available:
        available = ["interaction","sequence","regime","reclaim","persistence"]
    preferred = [op for cause in issues for op in policy.get("rules",{}).get(cause,[]) if op in available]
    pick = preferred[0] if preferred else available[0]
    if pick in ("confirm_after","remember_pullback","dual_order"):
        return _chan(plan,pick)
    if not terms:
        raise ValueError("可用開發樣本不足以推導新條件。")
    # Test the opposite of a losing interaction on its original features.
    if pick in ("reverse","lower_turnover","reclaim") and last.get("term"):
        term = last["term"]
    else:
        term = terms[sum(a.get("term") is not None for a in attempts)%len(terms)]
    return _synthesize(plan,pick,term)
