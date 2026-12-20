"""Recompute a frozen signal for a genuinely prospective observation. No optimisation here."""
from __future__ import annotations

from datetime import date,timedelta
import json

from . import algebra,catalog,daily,lab
from ..strategy_rsi import journal,mandate
from ..lab_data_sources import sessions


def warmup(doc,cut):
    end=date.fromisoformat(doc["periods"]["final"]["end"])
    stop=date.fromisoformat(cut)
    # Start a separate trailing estimation history after final. A short gap is filled *only*
    # with the ending part of the same author's already exposed and checksummed history.
    days=list(sessions("XNYS",max(end+timedelta(days=1),stop-timedelta(days=800)),stop)) if stop>end else []
    return dict(start=str(days[-504] if len(days)>=504 else days[0]) if days else "",
                include_sealed_tail=len(days)<504,n=min(len(days),504))


def verify_evidence(doc,trial):
    """Rebuild the selection chain using sealed files, not only the task's compact UI fields."""
    from ..strategy_rsi import judge
    i=trial["index"]
    if (doc["review"]["winner"]!=i or i not in doc["shortlist"] or trial!=doc["attempts"][i]
            or doc.get("execution_authorized") is not False
            or doc["engine_hash"]!=judge.engine_hash()
            or doc["assignment"]["science"].get("environment")!=catalog.environment()
            or mandate.fingerprint(doc["sources"])!=doc["snapshot"]
            or not doc["model_audit"].get("crosscheck",{}).get("passed")
            or not doc["model_audit"]["simulation"]["versions"][f"V{i+1}"]["passed"]
            or doc["model_audit"]["attempts"]["total"]!=doc["attempt_count"]):
        raise ValueError("入選版本、環境或試驗總數未能重現。")
    for name,key in (("method-science","science"),("method-audit","model_audit"),
                     ("validation-robustness","robustness")):
        if json.loads(journal.read_file(doc,name+".json"))!=doc[key]:
            raise ValueError("存檔與獨立審核結論不符。")
    if journal.read_file(doc,f"program-v{i+1}.py")!=trial["source"].encode():
        raise ValueError("程式與登記版本不符。")
    decision=judge.decide(doc["attempts"],doc["validations"],doc["sources"],doc["plan"])
    if decision!=doc["review"] or [x["index"] for x in doc["validations"]]!=doc["shortlist"]:
        raise ValueError("審核順序或驗證結論不同。")
    for result in doc["validations"]:
        j=result["index"]
        if "error" not in result and (
            json.loads(journal.read_file(doc,f"validation-v{j+1}.json"))["metrics"]!=result["metrics"]):
            raise ValueError("驗證路徑與審核數字不同。")
    if trial.get("model") and (not doc["robustness"].get("model",{}).get("passed")
            or not doc["robustness"]["model"]["risk"]["crosscheck"]["passed"]
            or doc["model_audit"]["advice"][f"V{i+1}"]["action"]!="continue"
            or not doc["model_audit"]["statistics"][f"V{i+1}"]["admitted"]):
        raise ValueError("數學模型獨立審核缺失。")
    base=judge.commitment(doc["plan"],doc["snapshot"],trial,doc["engine_hash"])
    return mandate.fingerprint([base,doc["continuous"],doc["development_seal"],
                                 doc["robustness"],doc["attempt_count"]])


def verify(doc,trial):
    from ..continuous.evaluator import fingerprint
    a=doc["assignment"]
    if (mandate.fingerprint(a)!=doc.get("continuous") or a["code_hash"]!=fingerprint()
            or doc["plan_hash"]!=a["plan_hash"] or mandate.fingerprint(doc["plan"])!=doc["plan_hash"]
            or not doc.get("opened") or not doc.get("seal") or not doc.get("robustness",{}).get("passed")
            or not doc["final"].get("passed") or not doc["final"].get("multiplicity",{}).get("passed")):
        raise ValueError("前瞻觀察缺少驗證紀錄。")
    if (verify_evidence(doc,trial)!=doc["seal"] or trial["index"]!=doc["final"]["index"]
            or doc.get("decision",{}).get("status")!="passed"):
        raise ValueError("前瞻模型與原版不符。")
    i=trial["index"]
    if json.loads(journal.read_file(doc,f"final-v{i+1}.json"))["metrics"]!=doc["final"]["metrics"]:
        raise ValueError("最終樣本與原版不符。")
    if doc["development_seal"]!=mandate.fingerprint([doc["shortlist"],doc["attempts"],doc["science"],doc["model_audit"]]):
        raise ValueError("開發假設已更動。")
    desc=lab.describe(doc,trial)
    if trial.get("model")!=desc.get("model") or trial["sha256"]!=desc["sha256"]:
        raise ValueError("前瞻公式與原版不符。")


def project(doc,trial,context,frames):
    """Start the observation state afresh at a fixed 504-session lookback. Never refit supervised weights."""
    from .. import strategy_library
    verify(doc,trial)
    bank=daily.panel(context)
    frozen=doc["science"]["locked"]
    features,_=daily.compute(bank,doc["periods"]["train"]["end"],locked=frozen)
    for key in trial["model"]["inputs"]:
        if key not in catalog.DEFS:
            if key!=doc["assignment"]["science"]["library"]["id"] or not strategy_library.is_available("factor",key):
                raise ValueError("外部因子已停用。")
            features[key]=daily.zoo_output(bank,key)
    score=algebra.compute(trial["formula"],features)
    return daily.project(score,frames)
