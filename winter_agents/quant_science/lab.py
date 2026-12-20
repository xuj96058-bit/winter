"""Research session feature boundary. Only training rows can reach the model author."""
from __future__ import annotations

from hashlib import sha256
import json
import subprocess
import sys
import os
from pathlib import Path
import tempfile

import numpy as np

from . import algebra,catalog,daily,discovery,estimators
from .. import strategy_library
from ..strategy_rsi import journal,machine


def _worker(payload,*,reference=False):
    """Two fixed workers, shared process boundary. Never run the source of a paper or a command from a model."""
    raw=json.dumps(payload,allow_nan=False).encode()
    if len(raw)>9*1024**2:
        raise ValueError("公式輸入超過安全計算範圍。")
    env={k:os.environ[k] for k in ("SystemRoot","WINDIR") if k in os.environ}
    from runtime import ROOT
    script=Path(__file__).resolve().with_name("reference_worker.py" if reference else "formula_worker.py")
    exe=str(ROOT/"engine/.venv-gsquant/Scripts/python.exe") if reference else sys.executable
    with tempfile.TemporaryDirectory(prefix="winter-math-") as tmp:
        env.update(OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1",MKL_NUM_THREADS="1",
                   HOME=tmp,TMP=tmp,TEMP=tmp,USERPROFILE=tmp,APPDATA=tmp,LOCALAPPDATA=tmp)
        try:
            result=subprocess.run([exe,"-I","-B","-X","utf8",str(script)],input=raw,
                                  capture_output=True,cwd=tmp,timeout=90 if reference else 30,env=env,check=False,
                                  creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except (OSError,subprocess.SubprocessError):
            raise ValueError("數學核對程序啟動失敗或逾時。") from None
    if result.returncode==3:
        raise ValueError("快速算式與獨立逐步計算的測試結果不一致。")
    if result.returncode or len(result.stdout)>(6_000_000 if reference else 3_000_000):
        raise ValueError("獨立數學檢查未完成。")
    out=json.loads(result.stdout)
    if reference and out.get("environment")!=catalog.environment()["reference"]:
        raise ValueError("數學覆核程序的環境與登記版本不符。")
    return out


def independent(spec,features,score):
    """Cross-check each selected formula in an isolated bounded interpreter before it can trade."""
    payload=dict(formula=spec["formula"],inputs={
        k:f.astype(object).where(np.isfinite(f),None).values.tolist() for k,f in features.items()})
    out=_worker(payload)
    check=np.asarray(out["score"],dtype=float)
    if (not out["oracle"]["passed"] or check.shape!=score.shape
            or not np.allclose(score,check,equal_nan=True,rtol=1e-7,atol=1e-8)):
        raise ValueError("獨立核對程序未能重現公式。")
    return dict(**out["oracle"],output_hash=_digest(score))


def _digest(table):
    a=np.asarray(table.to_numpy(),dtype="<f8")
    b=np.nan_to_num(np.round(a,10),nan=-1e29,posinf=1e29,neginf=-1e29)
    b[b==0]=0
    return sha256(b.tobytes()).hexdigest()


def _verify(features,d,last,ext,tick):
    n=max(35,len(d["close"])*3//4)
    if ext and ext in features:
        n=max(n,catalog.zoo()[ext]["min_warmup_bars"]+20)
    if n>=len(d["close"]):
        raise ValueError("模型沒有足夠的截短核對時段。")
    pre={k:f.iloc[:n].copy() for k,f in d.items()}
    partial,_=daily.compute(pre,last,tick=tick)
    if ext and ext in features:
        partial[ext]=daily.zoo_output(pre,ext)
    for key,f in partial.items():
        if not np.allclose(features[key].iloc[:n],f,equal_nan=True,rtol=1e-6,atol=1e-8):
            raise ValueError("截短行情後既有數值改變，已停止模型研究。")
    return dict(days=n,checked=len(partial),passed=True)


def _tick(callback):
    import time
    last=[time.monotonic()]
    def heartbeat():
        if time.monotonic()-last[0]>=1.8:
            callback()
            last[0]=time.monotonic()
    return heartbeat


class Lab:
    def __init__(self,doc,markets,control=lambda:None):
        self.doc=doc
        self.plan=doc["assignment"]["science"]
        self.markets=markets
        self.tick=_tick(control)
        self.banks={}
        self.panels={}
        self.witness={}
        self.last=doc["periods"]["train"]["end"]
        self.start=doc["periods"]["train"]["start"]

    def _daily(self,kind):
        if kind not in self.panels:
            span=self.doc["periods"]["validation" if kind=="witness" else kind]
            if kind=="final" and not self.doc.get("opened"):
                raise ValueError("不可在登記前計算最終樣本。")
            bars=self.witness if kind=="witness" else self.markets
            if not bars:
                raise ValueError("未登記跨股票樣本。")
            self.panels[kind]=daily.panel({s:f.loc[self.start:span["end"]] for s,f in bars.items()})
        return self.panels[kind]

    def open_train(self):
        panel=self._daily("train")
        from . import calibration,stress
        if (self.plan.get("fit_policy")!=calibration.POLICY or
                self.plan.get("simulation")!=stress.policy(self.plan["seed"])):
            raise ValueError("學習制度與登記設定不同。")
        previous=self.doc.get("science")
        features,weights=daily.compute(panel,self.last,previous["locked"] if previous else None,tick=self.tick)
        ext=self.plan["library"]["id"]
        note=""
        if ext and (not previous or ext in previous["fields"]):
            try:
                if not strategy_library.is_available("factor",ext):
                    raise ValueError("removed")
                features[ext]=daily.zoo_output(panel,ext)
            except (ValueError,OSError,RuntimeError,subprocess.SubprocessError,ArithmeticError):
                note="外部因子缺輸入或無法計算，跳過，不以替代值補齊。"
                if previous and ext in previous["fields"]:
                    raise ValueError("無法復原原有因子輸出。") from None
        if previous:
            sealed=json.loads(journal.read_file(self.doc,"method-science.json"))
            if (sealed!=previous or previous["digests"]!={k:_digest(f) for k,f in features.items()}
                    or catalog.fingerprint(previous["locked"])!=catalog.fingerprint(weights)):
                raise ValueError("開發數學模型無法按原資料重現。")
        else:
            from . import replication
            check=_verify(features,panel,self.last,ext,self.tick)
            attempts=replication.run(features,self.plan["reading"])
            blocked=[k for k,v in weights["fits"]["compared"].items() if not v["better"]]
            scan=discovery.discover(panel,{k:f for k,f in features.items() if k not in blocked},self.plan,self.tick)
            if ext:
                scan["tries"]+=int(ext not in features)
            science=dict(fields=sorted(features),blocked=blocked,locked=weights,replication=attempts,
                         digests={k:_digest(f) for k,f in features.items()},
                         nonmissing={k:int(f.notna().sum().sum()) for k,f in features.items()},
                         search=scan,prefix=check,external_note=note,calibration=estimators.scaling_null())
            self.doc["science"]=science
            journal.artifact(self.doc,"method-science.json",science)
        self.banks["train"]=features

    def values(self,kind,inputs):
        spec=self.doc["science"]
        panel=self._daily(kind)
        if kind not in self.banks:
            bank,_=daily.compute(panel,self.last,spec["locked"],tick=self.tick)
            self.banks[kind]=bank
        bank=self.banks[kind]
        for name in inputs:
            if name not in catalog.DEFS:
                if name!=self.plan["library"]["id"] or not strategy_library.is_available("factor",name):
                    raise ValueError("因子不在原登記範圍內，或已停用。")
                if name not in bank:
                    bank[name]=daily.zoo_output(panel,name)
            if kind in ("validation","final") and _digest(bank[name].loc[:self.last])!=spec["digests"][name]:
                raise ValueError("加入新期間後已鎖定的歷史模型輸出改變。")
        return {k:bank[k] for k in inputs}

    def project(self,trial,frames,kind):
        if not trial.get("formula"):
            return frames
        spec=describe(self.doc,trial)["model"]
        if trial.get("model") and trial["model"]!=spec:
            raise ValueError("公式或模型版本已被更改。")
        bank=self.values(kind,spec["inputs"])
        score=algebra.compute(spec["formula"],bank)
        if kind=="train":
            trial["independent"]=independent(spec,bank,score)
            scorecheck=score.iloc[:self.doc["science"]["prefix"]["days"]]
            partial=algebra.compute(spec["formula"],{k:f.iloc[:len(scorecheck)] for k,f in bank.items()})
            if not np.allclose(partial,scorecheck,equal_nan=True,atol=1e-8,rtol=1e-7):
                raise ValueError("公式截短檢驗失敗。")
            if int(score.notna().sum().sum())<24 or np.nanstd(score.to_numpy())<1e-10:
                raise ValueError("模型輸出不足或恆定。")
        return daily.project(score,frames)


def describe(doc,trial):
    info=machine.describe(trial["source"])
    formula=trial.get("formula","")
    if not formula and "qs_score" not in info["fields"]:
        return info
    if not formula or "qs_score" not in info["fields"] or not doc.get("science"):
        raise ValueError("使用 bar.qs_score 必須同時提供經批准的每日模型公式。")
    spec=algebra.describe(formula,doc["science"]["fields"])
    if set(spec["inputs"]).intersection(doc["science"].get("blocked",[])):
        raise ValueError("自估模型尚未穩定勝過固定對照，不能當作本次策略輸入。")
    spec["challenge"]=algebra.challenge(spec["formula"],tuple(spec["inputs"]))
    spec["implementation"]=doc["assignment"]["code_hash"]
    info.update(model=spec,formula=spec["formula"],shape=catalog.fingerprint([info["shape"],spec["shape"]]))
    return info
