"""Develop safe hypotheses from scientific *structures* before a market panel is available.

With no credible role mapping the paper remains bibliographic. Null probes are mathematical
quality checks. Neither success nor failure on them is financial evidence.
"""
from __future__ import annotations

import random
import numpy as np
import pandas as pd
from . import algebra,catalog,discovery


def _probe(expr):
    spec=algebra.describe(expr,catalog.DEFS)
    checks=algebra.challenge(spec["formula"],tuple(spec["inputs"]))
    rng=np.random.default_rng(5309)
    pulse=np.r_[np.zeros(178),np.ones(112),np.zeros(90)]
    normal={k:pd.DataFrame(rng.normal(size=(380,4))) for k in spec["inputs"]}
    shifted={k:f.add(pulse*2.,axis=0) for k,f in normal.items()}
    x=algebra.compute(expr,normal)
    y=algebra.compute(expr,shifted)
    if not np.allclose(x.iloc[:178],y.iloc[:178],equal_nan=True,atol=1e-8,rtol=1e-7):
        raise ValueError("結構變動發生前有反應。")
    diff=(y-x).abs().iloc[178:206].to_numpy()
    change=float(np.nanmean(diff)) if np.isfinite(diff).any() else None
    noise=x.to_numpy()
    finite=noise[np.isfinite(noise)]
    amplitude=float(np.quantile(np.abs(finite),.99)) if len(finite) else None
    variation=float(np.nanstd(noise))
    approved=bool(amplitude is not None and amplitude<=10 and variation>1e-6 and x.notna().sum().sum()>=156)
    reasons=[]
    if not approved:
        reasons.append("輸出過大、近常數或有效資料不足")
    return dict(**spec,probe=checks,coverage=round(len(finite)/noise.size,5),
                pulse_change=round(change,6) if change is not None else None,
                q99_abs=round(amplitude,6) if amplitude is not None else None,
                passed=approved,reasons=reasons)


def synthesize(card):
    """Use an accepted mathematical graph, or co-occurrence plus a measured operator."""
    seed=catalog.fingerprint([card["id"],card["date"],card.get("pdf_hash","")])
    rng=random.Random(seed)
    candidates=[e for e in card.get("math",[]) if e.get("formula")]
    direct=max(candidates,key=lambda x:len(x["formula"]),default=None)
    names=[k for k in card["concepts"] if k in catalog.DEFS]
    mappings=[r.split() for r in card.get("relations",[]) if set(r.split())<=set(names) and len(r.split())==2]
    ops=card.get("operators",[])
    origin="式子改寫"
    if direct:
        parent=direct["formula"]
    elif names and (ops or len(names)>=2):
        first,second=mappings[0] if mappings else (names[0],names[1] if len(names)>1 else "ret")
        origin="方法啟發"
        parent=discovery.mutate(rng,discovery.base(first),discovery.base(second),rng.choice(ops or [""]))
    else:
        return dict(stage="待辨識",tests=[],seed=seed,attempts=0,reason="方法或變數映射不足。")
    tests=[]
    for generation in range(2):
        try:
            candidate=_probe(parent)
        except (ArithmeticError,ValueError,TypeError):
            candidate=dict(formula=parent[:480],passed=False,reasons=["無法重現、缺少變異或算式超界"])
        candidate.update(generation=generation+1,relation=origin)
        tests.append(candidate)
        if not generation:
            if candidate["passed"]:
                # An independent structural challenger. Numerically identical rewrites are not entered.
                new_input=next((k for k in names if k not in candidate["inputs"]),"rv")
                parent=discovery.mutate(rng,parent,discovery.base(new_input),rng.choice(ops or ["state","kernel"]))
                origin="替代結構"
            else:
                parent="tanh("+parent+")" if candidate.get("q99_abs",0) else discovery.base(names[0] if names else "rv")
                origin="合成失敗後重設"
    return dict(stage="可待市場檢驗" if any(t["passed"] for t in tests) else "隔離",
                tests=tests,attempts=len(tests),seed=seed,
                reason="只用人工噪音、缺值與脈衝檢查時序、變異和數值穩定性。模型尚須市場驗證。")
