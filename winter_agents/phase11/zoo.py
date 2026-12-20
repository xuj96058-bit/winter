"""Only local numeric panels cross the Vibe interpreter boundary. No labels, IDs, signals or outcomes."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import time

import numpy as np
import pandas as pd

from . import factor_book, zoo_worker


def inputs(matrices, facts, mask, train_days):
    idx = pd.MultiIndex.from_product([mask.index, mask.columns])
    if not pd.MultiIndex.from_frame(facts[["day", "symbol"]]).equals(idx):
        raise ValueError("申報順序與行情不一致。")
    if not 1 <= train_days < len(mask.index):
        raise ValueError("快照錨點無效。")
    data = {}
    def get(name):
        return facts["f_"+name].to_numpy(dtype=float, na_value=np.nan).reshape(mask.shape)
    def ratio(num, denom):
        return num / np.where(denom > 0, denom, np.nan)
    for k in ("open", "close", "high", "low", "volume", "vwap", "legal_close"):
        val = matrices[k]
        if not val.columns.equals(mask.columns) or not val.index.equals(mask.index):
            raise ValueError("未對齊的股價或交易量。")
        data[k] = val.to_numpy(float)
    code = {k: float(i) for i, k in enumerate("ABCDEFGHIJ")}
    data["sector"] = facts.sector.map(code).to_numpy(float, na_value=np.nan).reshape(mask.shape)
    for k in ("total_assets", "total_equity", "cash", "net_income", "cfo", "capex", "shares_diluted",
              "operating_income", "revenue"):
        data["fund:"+k] = get(k)
    assets = get("total_assets")
    earnings = get("net_income")
    data["fund:asset_growth"] = get("total_assets_yoy")
    data["fund:earnings_growth"] = get("net_income_yoy")
    data["fund:revenue_growth"] = ratio(get("revenue_change"), get("revenue")-get("revenue_change"))
    data["fund:accruals"] = ratio(earnings-get("cfo"), assets)
    data["fund:gross_profitability"] = ratio(get("gross_profit"), assets)
    data["fund:roa"] = ratio(earnings, assets)
    data["fund:roe"] = ratio(earnings, get("total_equity"))
    data["fund:leverage"] = np.full(mask.shape, np.nan)
    if set(data) != zoo_worker.FIELDS:
        raise ValueError("外部模型收到意外欄位。")
    all_rows = {k: np.where(mask.to_numpy() & np.isfinite(v), v, np.nan) for k, v in data.items()}
    all_rows["days"] = mask.index.to_numpy(dtype="datetime64[D]").astype("int64")
    all_rows["points"] = np.arange(train_days % 10, len(mask), 10, dtype="int64")
    return all_rows


def _compute(data, tick, *, changed=lambda i, n: None):
    from runtime import ROOT
    exe = ROOT / "engine/.venv-vibe/Scripts/python.exe"
    path = Path(zoo_worker.__file__).resolve()
    if not exe.is_file():
        raise ValueError("缺少獨立的 Vibe 本地研究環境。")
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "TMP", "TEMP"}}
    with tempfile.TemporaryDirectory(prefix="winter-lab-") as tmp:
        env.update(HOME=tmp, USERPROFILE=tmp, APPDATA=tmp, LOCALAPPDATA=tmp, OPENBLAS_NUM_THREADS="1",
                   MKL_NUM_THREADS="1", OMP_NUM_THREADS="1", NUMEXPR_MAX_THREADS="1")
        q = Path(tmp)/"source.npz"
        target = Path(tmp)/"results.npz"
        log = Path(tmp)/"status"
        np.savez(q, **data)
        total = len(data["points"])
        started = time.monotonic()
        with q.open("rb") as src, target.open("wb") as dst, log.open("wb") as progress:
            with subprocess.Popen([str(exe), "-I", "-B", "-X", "utf8", str(path)], env=env,
                                  cwd=tmp, stdin=src, stdout=dst, stderr=progress,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
                done = 0
                try:
                    while True:
                        tick()
                        if time.monotonic()-started > 10800 or log.stat().st_size > 3_000_000:
                            raise ValueError("隔離因子運算未在資源限額內完成。")
                        try:
                            proc.wait(timeout=2.)
                            break
                        except subprocess.TimeoutExpired:
                            points = [x for x in log.read_text("utf8", errors="replace").splitlines() if x.isdecimal()]
                            if points and done < int(points[-1]) <= total:
                                done = int(points[-1])
                                changed(done, total)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        proc.wait(timeout=15)
                if proc.returncode:
                    raise ValueError("本地因子隔離檢查失敗，未使用不完整結果。")
        if target.stat().st_size > 90_000_000:
            raise ValueError("外部結果大小超出登記上限。")
        with np.load(target, allow_pickle=False) as part:
            out = {k: part[k] for k in part.files}
        changed(total, total)
        return out


def apply(book, records, matrices, facts, train_days, tick, changed):
    batch = inputs(matrices, facts, book.mask, train_days)
    got = _compute(batch, tick, changed=changed)
    expected = sorted(r["key"] for r in records if r["section"] == factor_book.ZOO and "equity_us" in r["universe"])
    points = batch["points"]
    if (len(expected) != 281 or got["keys"].tolist() != expected or
            got["result"].shape != (len(expected), len(points), book.mask.shape[1]) or
            not np.array_equal(got["points"], points) or not np.array_equal(got["days"], batch["days"][points])
            or np.isinf(got["result"]).any() or any(len(got[v]) != len(expected) for v in ("attempts", "errors", "failures"))):
        raise ValueError("隔離因子的名稱、日期或維度不符。")
    if np.any(got["failures"]):
        raise ValueError("已登記因子計算出錯，不採用不完整結果。")
    for n, key in enumerate(expected):
        if key in factor_book.EXCLUDED:
            if got["attempts"][n] or np.isfinite(got["result"][n]).any():
                raise ValueError("被隔離的因子意外取得了輸入值。")
            continue
        if n % 16 == 0:
            tick()
        x = pd.DataFrame(got["result"][n], index=book.mask.index[points], columns=book.mask.columns)
        book.add(key, x, sampled=True,
                 detail=dict(successful_calls=int(got["attempts"][n]), scheduled=len(points)))
    return dict(catalog=len(expected), points=len(points), calls=int(got["attempts"].sum()), window=zoo_worker.WINDOW,
                failed=int(got["failures"].sum()), prefix_only=True, carry_max_sessions=9,
                anchor=book.mask.index[train_days].date().isoformat(), registry=zoo_worker.DIGEST,
                basis="外部因子截面只含當日合資格成分。價量使用復權價、報告成交量及按同日比率轉換的五分鐘 SIP 成交均價。")
