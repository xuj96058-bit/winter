"""Only development evidence enters the strategy-author loop."""
from __future__ import annotations

from collections import Counter, defaultdict

TITLES = {
    "timing":"多週期事件錯開", "silent":"沒有進場", "sparse":"交易樣本少", "cost":"成本侵蝕",
    "stop":"失效位過快觸發", "late":"退出過慢", "crowded":"資金競爭", "drawdown":"回撤超標",
    "unstable":"跨期不穩", "concentration":"依賴單一標的", "negative":"淨期望為負",
    "benchmark":"落後等權持有", "missing":"持倉期間缺資料", "challenge":"尋找反例",
}


def counts(frames):
    result = Counter()
    for f in frames.values():
        for key in ("buy1","buy2","buy3","bull5_event","bear5_event","exit","rule_entry","required","pull"):
            result[key] += int(f[key].sum())
        for prefix in ("h4_", "d1_"):
            if prefix+"ready" in f:
                for event in ("ready","bottom","top","breakout","buy1","buy2","buy3","buy3_close","exit"):
                    result[prefix+event] += int(f[prefix+event].sum())
                result[prefix+"bull_div"] += int((f[prefix+"div"]==1).sum())
                result[prefix+"bear_div"] += int((f[prefix+"div"]==-1).sum())
        for key in ("buy1","buy2","buy3"):
            direct = f[key] & f.daily_up
            result[key+"_daily"] += int(direct.sum())
            result[key+"_sync"] += int((direct & f.bull5).sum())
    return dict(result)


def assess(outcome, outputs, plan, evidence):
    m = outcome["metrics"]
    n = m["trades"]
    by_reason, by_hour = defaultdict(float), defaultdict(float)
    losing = [t for t in outcome["trades"] if t["pnl"]<0]
    for t in outcome["trades"]:
        by_reason[t["reason"]] += t["pnl"]
        by_hour[t["entry_time"][11:13]] += t["pnl"]
    issues = []
    def add(code, info):
        issues.append(dict(code=code,title=TITLES[code],evidence=info))
    if plan["basis"]=="chan":
        picks = [f"buy{i}" for i in plan["picks"] if i in "23"]
        possible = sum(evidence[k+"_daily"] for k in picks)
        sync = sum(evidence[k+"_sync"] for k in picks)
        if possible and sync < .6*possible:
            add("timing",f"通過日線的二、三買 {possible} 次，原確認窗只重疊 {sync} 次。")
    if n==0:
        add("silent",f"進場 {m['signal_count']} 次，成交 0 筆。")
    elif n<24:
        add("sparse",f"只有 {n} 筆，需檢查條件是否互斥。")
    if n and m["gross_pct"]>=0 and m["return_pct"]<=0:
        add("cost",f"未扣成本 {m['gross_pct']:.2f}%，扣成本後 {m['return_pct']:.2f}%。")
    elif n and m["cost_pct"]>max(abs(m["return_pct"]),1):
        add("cost",f"模擬成本佔期初權益 {m['cost_pct']:.2f}%。")
    hits = sum(t["reason"] in ("stop","gap_stop") for t in losing)
    if hits and hits>=.4*len(losing):
        add("stop",f"{len(losing)} 筆虧損中有 {hits} 筆觸及停損。")
    if by_reason.get("timeout",0)<0:
        add("late",f"持倉到期組合計 {by_reason['timeout']:.2f} 美元。")
    missed = sum(m["skipped"].get(k,0) for k in ("slots","cash"))
    if missed>max(1,.1*n):
        add("crowded",f"{missed} 個訊號受共用資金或持倉上限限制。")
    if m["drawdown_pct"]>plan["max_dd"]:
        add("drawdown",f"收盤權益最大回撤 {m['drawdown_pct']:.2f}%。")
    if m["positive_blocks"]<2 and n:
        add("unstable",f"三個時間區塊只有 {m['positive_blocks']} 個為正。")
    if (m["largest_symbol_share"] or 0)>.65 and len(plan["symbols"])>=3:
        add("concentration","單一標的佔獲利標的總利潤超過 65%。")
    if m["return_pct"]<=0 and n:
        add("negative",f"每筆平均淨損益 {m['expectancy']:.2f} 美元。")
    if plan["objective"]=="excess" and m["excess_pct"]<=0:
        add("benchmark",f"落後等權基準 {-m['excess_pct']:.2f} 個百分點。")
    if m.get("overnight_breaches"):
        add("missing",f"缺少收市成交，未能如期平倉 {m['overnight_breaches']} 次。")
    elif m["unresolved"] or m["missing_held"]>max(5,n):
        add("missing",f"持倉期間缺 {m['missing_held']} 根可見價格。")
    if not issues:
        add("challenge","開發樣本未發現上述缺陷，仍須另設反例驗證。")
    return dict(issues=issues, armed=int(sum(a[:,4].sum() for a in outputs.values())),
                cancelled=int(sum(a[:,5].sum() for a in outputs.values())),
                pnl_by_exit={k:round(v,2) for k,v in sorted(by_reason.items())},
                pnl_by_hour={k:round(v,2) for k,v in sorted(by_hour.items())},
                first_loss_count=len(losing))


def utility(m,plan):
    """Common objective, fixed before any trials. Not a probability or future return."""
    if not m["trades"] or m["unresolved"]:
        return -100000.
    penalty = {"robust":.9,"defensive":1.8,"excess":.8}[plan["objective"]]
    base = m["excess_pct"] if plan["objective"]=="excess" else m["return_pct"]
    score = (base - penalty*m["drawdown_pct"] - .5*m["cost_pct"]
             - 4*max(0,m["drawdown_pct"]-plan["max_dd"])
             - max(0,24-m["trades"])*.30 - (3-m["positive_blocks"])*.45
             - 2*max(0,(m["largest_symbol_share"] or 0)-.5))
    return round(score,5)


def falsified(m,plan):
    return bool(m["trades"]>=20 and (m["return_pct"]<=0 or m["drawdown_pct"]>plan["max_dd"]
                or plan["objective"]=="excess" and m["excess_pct"]<=0))
