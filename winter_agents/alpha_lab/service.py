"""Only explicit actions submit new local experiments. No quotes, secrets or cloud calls here."""
from __future__ import annotations

from contextlib import closing
import json
import os
import sqlite3
import subprocess
import sys
import threading

import runtime
from . import dependencies, insights, protocol, registry


def market_root():
    return runtime.storage_root() / "data" / "market_hub"


def _ledger():
    return runtime.storage_root() / "data" / "strategy_rsi" / "research.sqlite3"


def reference(cfg):
    """Map a prior generated question to a predeclared proxy. No prose or code enters ML."""
    if not cfg["use_agenda"]:
        return cfg, "本機預先指定的研究假設"
    if _ledger().is_file():
        with closing(sqlite3.connect(_ledger().as_uri()+"?mode=ro",uri=True)) as con:
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cr_topics'").fetchone():
                rows=con.execute("""SELECT id, json_extract(plan,'$.anchor'), json_extract(plan,'$.generator')
                              FROM cr_topics WHERE status <> 'retired' AND json_valid(plan)
                              ORDER BY (json_extract(plan,'$.generator')='openai') DESC, updated DESC,id DESC LIMIT 100""")
                mapping={"range_break":"momentum","trend":"momentum","daily_return":"momentum",
                         "d1_ret":"momentum","roc24":"momentum","stretch":"reversion","low_break":"reversion",
                         "distance_vwap":"reversion","gap":"reversion","volume_shock":"liquidity",
                         "pressure":"liquidity","rel_volume":"liquidity","vol12":"liquidity"}
                for number, anchor, author in rows:
                    if anchor in mapping and author in ("openai","local"):
                        label="既有 AI" if author=="openai" else "本機研究規劃器"
                        return {**cfg,"hypothesis":mapping[anchor]}, f"{label} 課題 {number} 的 {anchor} 代理檢驗"
    raise ValueError("未找到可對應的已儲存課題。可取消參考長期研究課題，再指定本機假設。")


def status():
    from . import hub
    runs=registry.summary()
    latest=runs[0] if runs else {}
    models=dependencies.models()
    notes=[]
    inv={}
    try:
        inv=hub.inventory(market_root())
        if {"us_history","us_universe"} - inv["tables"].keys():
            notes.append("缺少美股歷史成分或日線。")
    except (ValueError,OSError,KeyError,TypeError):
        notes.append("請先核對本機金融數據中心。")
    if len(models)!=4:
        notes.append("本機提升樹套件不完整，請檢查 Alpha 依賴。")
    active=latest.get("state") in registry.BUSY
    return dict(state=latest.get("state","idle"),active_id=latest.get("id") if active else None,
                progress=latest.get("progress",0.),message=" ".join(notes) or latest.get("message","本機研究待命。"),
                ready=not notes,available_models=models,inventory=inv,history=runs)


def report(run_id):
    return registry.read(run_id)


def _launch(rid):
    # Similar to the long-term research service, but no network or credentials, one job then exit.
    python=runtime.ENGINE/".venv"/"Scripts"/"python.exe"
    if not python.exists():
        python=sys.executable
    env={k:v for k,v in os.environ.items() if k.lower() in {
        "systemroot","windir","path","tmp","temp","userprofile","homedrive","homepath","programfiles",
        "localappdata","appdata","programdata","comspec","systemdrive","programfiles(x86)",
        "commonprogramfiles","username","computername","pathext"}}
    env.update(PYTHONDONTWRITEBYTECODE="1",PYTHONUTF8="1",OMP_NUM_THREADS="1",OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1",NUMEXPR_MAX_THREADS="1",ARROW_NUM_THREADS="1")
    if os.environ.get("WINTER_ISOLATED_TEST")=="1":
        env.update(WINTER_ISOLATED_TEST="1", WINTER_TEST_ROOT=str(runtime.storage_root()))
    try:
        proc=subprocess.Popen([str(python),"-B","-s","-m","winter_agents.alpha_lab.worker",rid],
            cwd=runtime.ROOT,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)|getattr(subprocess,"BELOW_NORMAL_PRIORITY_CLASS",0),
            close_fds=True)
    except OSError:
        registry.update(rid,"failed","未能啟動本機研究程序。")
        raise
    def collect():
        code=proc.wait()
        if code:
            try:
                registry.update(rid,"failed",f"本機研究程序非正常結束，代碼 {code}。")
            except registry.Stopped:
                pass
    threading.Thread(target=collect,daemon=True).start()


def _submit(cfg,origin,parent=None,*,cohort_source=None,action=None):
    from . import hub
    root=market_root()
    inv=hub.inventory(root)
    if len(dependencies.models())!=4:
        raise ValueError("本機機器學習套件不完整，未開始研究。")
    if cfg["mode"]=="breakout" and not {"us_sip_5m","us_intraday_checks"}<=inv["tables"].keys():
        raise ValueError("五分鐘行情或檢查表缺失。")
    if not parent:
        protocol.dates(root,cfg)
    name="盤中突破" if cfg["mode"]=="breakout" else "日線選股"
    rule={"standard":"原規則","buffer":"降低換手","regime":"市況限制","combined":"兩項限制"}[cfg["policy"]]
    title=" · ".join(("獨立驗證" if parent else name,insights.MODELS[cfg["model"]],
                    insights.THEORIES[cfg["hypothesis"]],rule,cfg["start"]))
    seal=dict(engine=protocol.engine_hash(),market=inv["version"],versions=dependencies.versions(),
              origin=origin,configuration=protocol.digest(cfg),protocol=protocol.VERSION)
    if cohort_source is not None:
        if parent:
            raise ValueError("獨立驗證不可匯入開發提案。")
        doc=registry.read(cohort_source)
        seal.update(cohort_source=cohort_source,cohort_signature=doc["signature"],action=action)
        protocol.replay_source(cfg,seal)
    rid=registry.submit(cfg,title,seal,parent)
    _launch(rid)
    return rid


def start(config):
    cfg,origin=reference(protocol.checked(config))
    return _submit(cfg,origin)


def stop(expected_id=None):
    registry.stop(expected_id)


def validate(run_id):
    from . import hub
    old=report(run_id)
    if (old.get("state")!="completed" or old.get("kind")!="development" or old.get("validated_by")
            or old.get("gate",{}).get("passed") is not True):
        raise ValueError("此研究不符合一次性獨立驗證條件。")
    if (old["engine"]!=protocol.engine_hash() or old["versions"]!=dependencies.versions()
            or old["coverage"]["version"]!=hub.inventory(market_root())["version"]):
        raise ValueError("程式、套件或資料版本已有變動，不能視為同一個實驗。")
    future=[d for d in hub.sessions(market_root()) if d>old["config"]["end"]][:126]
    if len(future)!=126:
        raise ValueError("資料中心沒有其後 126 個交易日。")
    cfg=protocol.checked({**old["config"], "start":future[0], "end":future[-1], "rounds":1, "use_agenda":False})
    return _submit(cfg, "凍結主方案與原對照，使用其後 126 個交易日。", run_id)


def proposals():
    """Called only by the local planner. Never expose records, numerical P&L or validation."""
    from ..continuous.alpha_exchange import planner_proposals
    return planner_proposals()
