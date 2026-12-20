"""Plan a bounded research question, before opening market outcomes."""
from __future__ import annotations

from . import catalog, papers
from .. import strategy_library

ROLES={
    "trend":"過濾雜訊後的趨勢能否改善進場時機",
    "regime":"依賴、持續性和結構轉變能否區分有效與失效期",
    "volatility":"不同時間尺度的風險變化是否提供增量資訊",
    "liquidity":"流動性篩選能否降低摩擦後的損失",
    "reversion":"扣除共同行情後的價格偏離是否可逆",
    "learning":"規則化估計能否勝過固定線性對照",
    "event":"尾部事件和結構變點能否預告不穩定期",
    "exposure":"剔除共同風險後還有多少訊號",
}
THEMES={
    "trend":("momentum",),"regime":("volatility","reversal"),"event":("volume","microstructure"),
    "volatility":("volatility",),"liquidity":("liquidity","volume","microstructure"),
    "reversion":("reversal",),"learning":("momentum","reversal","volume"),
    "exposure":("volatility","leverage"),
}
FOCUS={
    "cost":("liquidity","volatility"),"late":("trend","reversion"),
    "short_sample":("trend","event"),"selection_bias":("learning","exposure"),
    "numerical":("exposure","trend"),"simulation":("volatility","event"),
    "redundant":("liquidity","learning"),
    "negative":("reversion","exposure","learning"),"drawdown":("volatility","event"),
    "silent":("event","trend"),"sparse":("trend","learning"),
    "unstable":("regime","exposure"),"stop":("event","volatility"),"missing":("liquidity",),
}


def roles(keys):
    return list(dict.fromkeys(catalog.DEFS[k][1] for k in keys if k in catalog.DEFS))


def theme(topic,goal,ordinal):
    focus=FOCUS.get(topic["focus"],())
    interests=roles(papers.concepts(goal))
    if ordinal%4==0:
        return tuple(ROLES)[(ordinal//4-1)%len(ROLES)]
    if interests and (not focus or ordinal%3==0):
        return interests[(ordinal-1)%len(interests)]
    if focus:
        return focus[(ordinal-1)%len(focus)]
    return tuple(ROLES)[(int(catalog.fingerprint(topic)[:6],16)+ordinal)%len(ROLES)]


def enabled(cfg,selection):
    return bool(cfg["science"] and selection["periods"]["train"]["days"]>=55)


def register(db,topic,cfg,selection,ordinal):
    from . import ledger,calibration,stress
    role=theme(topic,cfg["goal"],ordinal)
    available=selection["periods"]["train"]["days"]
    seed=catalog.fingerprint([ordinal,topic,selection["start"],selection["symbols"]])
    choices=[k for k,(_,r,n,*_) in catalog.DEFS.items() if r==role and n+16<=available]
    prior=ledger.development(db,selection["start"])
    literature=papers.select(db,selection["start"],role,choices,ordinal=ordinal)
    preferred=choices+papers.concepts(cfg["goal"])
    for card in literature["papers"]+literature["notes"]:
        preferred+=card["concepts"]
    # Negative feedback changes the proposed experiment, never the independent approval policy.
    lessons=prior["issues"]
    if lessons:
        problem=max(lessons,key=lambda k:lessons[k])
        preferred.extend(k for k,row in catalog.DEFS.items() if row[1] in FOCUS.get(problem,()))
    preferred=list(dict.fromkeys(k for k in preferred if k in catalog.DEFS))
    ext=dict(total=0,eligible=0,id="",pin=catalog.PIN,disabled=not cfg["zoo_enabled"])
    if cfg["zoo_enabled"]:
        zoo=catalog.zoo()
        inactive=strategy_library.removed("factor")
        usable=sorted(k for k,r in zoo.items() if k not in inactive and catalog.compatible(r,available-1)
                      and k not in catalog.DEFS)
        # Vary the external estimator independently from aggregate historical factor ratings.
        used=set(prior["tested_factors"])
        pool=[k for k in usable if k not in used] or usable
        related=[k for k in pool if set(zoo[k]["theme"]).intersection(THEMES[role])]
        selected=min(related or pool,key=lambda k:catalog.fingerprint([seed,k]),default="")
        if prior["replay"] and ordinal%3==0:
            x=prior["replay"][0].get("factor")
            if x in usable:
                selected=x
        ext.update(total=len(zoo),eligible=len(usable),id=selected,
                   title=zoo[selected]["name_zh"] if selected else "",
                   hash=zoo[selected]["source_sha256"] if selected else "",
                   reason="優先採用符合研究主題且近期未用過的因子。")
        if selected and ordinal%3==1:
            preferred.append(selected)
    return dict(version=catalog.VERSION,environment=catalog.environment(),ordinal=ordinal,
                fit_policy=dict(calibration.POLICY),simulation=stress.policy(seed),
                role=role,question=ROLES[role]+"，在原事件和獨立訊號上分別測試。",
                focus=topic["focus"],preference=preferred,library=ext,reading=literature,
                prior=prior,seed=seed,screen_cap=64,clock="日收市固定，下一交易日輸入五分鐘決策，之後才可成交",
                test="V1 基準、V3 單因子 A、V4 單因子 B、V5 聯合，後續重設或撤回。",
                falsifier="以相同成交規則比較，扣費增量不穩定或不及較簡單版本就撤回該組合。",
                budget=dict(paper_network=bool(cfg["paper_search"]),evolution_depth=3,
                            inputs=6,operators=32,observations=2000))
