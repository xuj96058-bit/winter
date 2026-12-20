"""Bind the cash engine's unadjusted quote separately, after development admission."""
from __future__ import annotations

import hashlib
import numpy as np
import pandas as pd

from .. import protocol, study
from ..hub_io import Snapshot


def add_raw_quote(panel, src):
    """Project the raw quote for *these* registered keys only. Never a model feature."""
    if panel.empty or panel.duplicated(["day","symbol"]).any() or "_quote" in panel:
        raise ValueError("成本歷史需要已對齊且唯一的日線面板。")
    days=panel.day
    fields=["day","symbol","available_on","close","valid"]
    raw=src.read("us_history",fields,days.min().date(),days.max().date(),
                 ids=sorted(panel.symbol.unique()))
    if raw.duplicated(["day","symbol"]).any():
        raise ValueError("原始成交額歷史包含重複證券日。")
    keep=(raw.available_on<=raw.day) & raw.valid.eq(True) & np.isfinite(raw.close) & (raw.close>0)
    pos=pd.MultiIndex.from_frame(panel[["day","symbol"]])
    prices=raw.loc[keep].set_index(["day","symbol"]).close.reindex(pos).to_numpy(dtype=float)
    mask=np.isfinite(panel.close.to_numpy(dtype=float)) & (panel.close.to_numpy(dtype=float)>0)
    data=np.where(mask,prices,np.nan)
    panel["_quote"]=data
    return dict(rows=int(np.isfinite(data).sum()), unavailable=int((mask & ~np.isfinite(data)).sum()),
                digest=hashlib.sha256(data.astype("<f8").tobytes()).hexdigest(),
                use="未復權收盤價只作美元成交額及成交對帳，不進入訓練欄位。")


def check_labels(rows, panel, calendar, cfg):
    """Rebuild the openings and maturity from exchange sessions by security, before any fit."""
    h=cfg["horizon"]
    days=pd.DatetimeIndex(calendar)
    if (not days.is_monotonic_increasing or days.has_duplicates or not rows.index.equals(pd.RangeIndex(len(rows)))
            or not rows[["day","symbol"]].equals(panel[["day","symbol"]].reset_index(drop=True))
            or rows.duplicated(["day","symbol"]).any() or len(rows)!=len(days)*rows.symbol.nunique()):
        raise ValueError("事件日線及股票未對齊交易所日曆。")
    loc=days.get_indexer(rows.day)
    if ((loc<0).any() or (np.diff(loc)<0).any()
            or not np.array_equal(rows.clock,loc*100+80)
            or not np.array_equal(rows.entry_step,(loc+1)*100)
            or not np.array_equal(rows.exit_step,(loc+1+h)*100)):
        raise ValueError("訊號、入場及離場時鐘不符合已登記的持有期。")
    end=days.take(np.minimum(loc+1+h,len(days)-1)).to_numpy(dtype="datetime64[D]",copy=True)
    end[loc+h+1>=len(days)]=np.datetime64("NaT","D")
    if not np.array_equal(end,rows.label_end.to_numpy(dtype="datetime64[D]"),equal_nan=True):
        raise ValueError("成熟時間與交易所日曆不符。")
    opening=panel.groupby("symbol",sort=False)["open"]
    for name,offset in (("entry",1),("exit",1+h),("delayed",2)):
        if not np.array_equal(opening.shift(-offset).to_numpy(float),rows[name].to_numpy(float),equal_nan=True):
            raise ValueError("持有期使用了錯誤股票或錯誤日期的開盤價。")
    eligible=(panel.member & (panel.close>0) & (panel.volume>0)).to_numpy()
    fee=cfg["cost_bps"]/20000.
    with np.errstate(invalid="ignore",divide="ignore"):
        gross=rows.exit.to_numpy(float)/rows.entry.to_numpy(float)
        target=np.where(eligible,gross*(1-fee)/(1+fee)-1,np.nan)
    if (not np.array_equal(rows.eligible,eligible) or np.any(np.isinf(target))
            or not np.allclose(target,rows.target.to_numpy(float),rtol=1e-12,atol=1e-13,equal_nan=True)):
        raise ValueError("標籤回報、公式候選資格或費用與開盤價重建結果不同。")
    return dict(verified=True,rows=len(rows),mature=int(np.isfinite(target).sum()),
                outside_horizon=int(np.isnat(end).sum()),entry_offset=1,exit_offset=1+h)


def inputs(root, config, calendar, selection, names, market, tick, source=None):
    panel,usage=study._panel(root,names,calendar,config,selection["protected_from"],market,tick)
    rows,features,basic,coverage=study.prepare(root,panel,config,usage,tick)
    coverage["label_audit"]=check_labels(rows,panel,calendar,config)
    coverage.update(selection)
    if source:
        keys=("event_signature","comparison_signature","selection","protected_from","version")
        if any(coverage[k]!=source["coverage"].get(k) for k in keys):
            raise ValueError("舊期的成分、特徵、決策時間或成熟標籤有變，拒絕冒充原條件。")
    src=Snapshot(root,tick)
    if src.version!=market:
        raise ValueError("原價和復權價的數據版本不一致。")
    coverage["raw_quote"]=add_raw_quote(panel,src)
    if (src.used.get("us_history")!=usage["tables"].get("us_history")
            or "_quote" in rows or "_quote" in features):
        raise ValueError("原價來源或特徵隔離不符。")
    # The complete exchange calendar, including quotes missing in the future, is retained.
    return panel,rows,features,basic,coverage


def precheck(frame, scores, audit, cfg, witnesses):
    """Independent assertion against the *actual* score columns and event provenance."""
    from .. import validation
    from . import ten_verify
    if (audit.get("seed")!=protocol.SEED or audit.get("train_days")!=cfg["train_days"]
            or sorted(witnesses)!=list(audit.get("witness",()))):
        raise ValueError("主種子、初始訓練期或跨股隔離清單不一致。")
    ten_verify.validate_audit(frame,scores,audit)
    matrix=scores.drop(columns="fold")
    if not frame.index.equals(scores.index) or not scores.columns.is_unique:
        raise ValueError("預測列與候選不符。")
    from .design import SEEDS
    permuted=[f"E_{i}" for i in range(len(SEEDS))]
    if (not {"A","B","C","D",*permuted} <= set(matrix)
            or np.isinf(matrix.to_numpy()).any()):
        raise ValueError("預測欄位缺少事前登記的比較或含極端無效值。")
    b,c=scores.B.to_numpy(float),scores.C.to_numpy(float)
    mask=(frame.formula.to_numpy(float)>0) & frame.eligible.to_numpy() & (scores.fold.to_numpy()>0)
    expected=np.where(mask,b,np.nan)
    if not np.array_equal(expected,c,equal_nan=True):
        raise ValueError("C 沒有逐值沿用 B 的預測。")
    eligible=frame.eligible.to_numpy() & (scores.fold.to_numpy()>0)
    if not np.array_equal(np.where(eligible, frame.formula, np.nan),scores.A.to_numpy(float),equal_nan=True):
        raise ValueError("公式組分數變動。")
    if audit["complete"] and not np.all(np.isfinite(matrix[permuted].to_numpy())==np.isfinite(scores.D.to_numpy())[:,None]):
        raise ValueError("同日打亂與 D 組預測範圍不同。")
    if np.isfinite(matrix.to_numpy()[~eligible]).any():
        raise ValueError("訓練期或非合資格位置含預測。")
    allowed=[k for k in matrix if k not in ("A","B")]
    if np.isfinite(matrix[allowed].to_numpy()[~mask]).any():
        raise ValueError("公式子群之外出現子群分數。")
    features=[k for k in frame if k.startswith("f_")]
    cal=validation.calendar(frame,features,[],cfg["train_days"],cfg["folds"],tuple(witnesses))
    if not np.array_equal(cal.fold,scores.fold.to_numpy()) or len(audit["folds"])!=cfg["folds"]:
        raise ValueError("分段計劃和實際預測不一致。")
    folds=[]
    for j,start in enumerate(cal.first,1):
        train,test,_,_=cal.split(j)
        if train.size and (np.any(cal.witness[train]) or np.max(cal.end[train])>=cal.days[start-1]):
            raise ValueError("資料分折越過可見時間。")
        rec=audit["folds"][j-1]
        end=str(cal.end[train].max()) if train.size else None
        if (rec.get("label_end")!=end or rec.get("test_start")!=str(cal.days[start])
                or rec.get("embargo")!=str(cal.days[start-1])):
            raise ValueError("模型登記的訓練邊界未能獨立重建。")
        common=(~cal.witness[test]) & mask[test]
        folds.append(dict(fold=j,train=int(len(train)),pass_train=int((cal.formula[train]>0).sum()),
                          test_start=str(cal.days[start]),last_label=end,embargo=str(cal.days[start-1]),
                          candidates=int((~cal.witness[test]).sum()),passed=int(common.sum()),
                          equal_rows=bool(np.array_equal(np.isfinite(c[test][common]),
                                    np.isfinite(scores.D.to_numpy(float)[test][common])))))
    return dict(verified=True,folds=folds,mask_sha256=protocol.digest([len(mask),hashlib.sha256(mask.tobytes()).hexdigest()]))
