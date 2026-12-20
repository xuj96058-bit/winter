"""An explicit local selection job. Reuse the Winter queue, stop signal and OS locks."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time

import runtime
from .. import registry, worker


def _launch(rid):
    registry.check_id(rid)
    python=runtime.ENGINE/".venv"/"Scripts"/"python.exe"
    if not python.is_file():
        python=sys.executable
    keep={"systemroot","windir","path","tmp","temp","userprofile","homedrive","homepath","programfiles",
          "localappdata","appdata","programdata","comspec","systemdrive","programfiles(x86)",
          "commonprogramfiles","username","computername","pathext"}
    env={k:v for k,v in os.environ.items() if k.lower() in keep}
    env.update(PYTHONDONTWRITEBYTECODE="1",PYTHONUTF8="1",OMP_NUM_THREADS="1",OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1",NUMEXPR_MAX_THREADS="1",ARROW_NUM_THREADS="1")
    if os.environ.get("WINTER_ISOLATED_TEST")=="1":
        env.update(WINTER_ISOLATED_TEST="1",WINTER_TEST_ROOT=str(runtime.storage_root()))
        if os.environ.get("WINTER_QLIB_PYTHON"):
            env.update(WINTER_QLIB_PYTHON=os.environ["WINTER_QLIB_PYTHON"])
    try:
        proc=subprocess.Popen([str(python),"-B","-s","-m","winter_agents.alpha_lab.phase10.runner",rid],
            cwd=runtime.ROOT,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)|getattr(subprocess,"BELOW_NORMAL_PRIORITY_CLASS",0),
            close_fds=True)
    except OSError:
        registry.update(rid,"failed","未能啟動本機選股研究程序。")
        raise

    def collect():
        code=proc.wait()
        if code:
            try:
                registry.update(rid,"failed",f"本機選股研究程序非正常結束，代碼 {code}。")
            except registry.Stopped:
                pass
    threading.Thread(target=collect,daemon=True).start()


def start(config,source_id=None,*,expected_selection=None,preregistration=None):
    from . import design
    cfg,seal,_=design.prepare(config,source_id,expected_selection=expected_selection,preregistration=preregistration)
    title=" · ".join(("選股驗證", "同股票重播" if source_id else "雙模型",cfg["start"],cfg["end"]))
    rid=registry.submit(cfg,title,seal)
    _launch(rid)
    return rid


def _execute(rid):
    from . import design
    with registry.db() as con:
        entry=con.execute("SELECT state,seal FROM jobs WHERE id=?",(rid,)).fetchone()
    if not entry or entry["state"]!="queued" or json.loads(entry["seal"]).get("kind")!=design.KIND:
        return
    job=registry.claim(rid)
    from ...strategy_rsi import journal
    from ...continuous import resources
    with journal.research_slot() as free:
        if not free:
            raise ValueError("其他 Winter 研究正在運算，請稍後再試。")
        res=resources.inspect({"disk_gb":2})
        if res["free_gb"]<2 or (res["ram_gb"] is not None and res["ram_gb"]<2):
            raise ValueError("可用磁碟或記憶體低於 2 GiB。")
        from . import study
        last=time.monotonic()
        note="正在準備本機選股環境。"

        def progress(value,message):
            nonlocal last,note
            note=message
            registry.update(rid,"running",message,float(value))
            last=time.monotonic()

        def tick():
            nonlocal last
            if time.monotonic()-last>=.8:
                registry.update(rid,"running",note)
                last=time.monotonic()

        message=study.execute(job,progress,tick)
        registry.update(rid,"completed",message,1.)


def run(rid, *, debug=False):
    registry.check_id(rid)
    try:
        for i in range(30):
            with runtime.try_file_lock(registry.folder()/"worker.lock") as owns:
                if owns:
                    _execute(rid)
                    return
            time.sleep(.1)
        with registry.db() as con:
            entry=con.execute("SELECT state FROM jobs WHERE id=?",(rid,)).fetchone()
        if entry and entry["state"]=="queued":
            raise ValueError("另一個 Winter 本機程序尚未釋放運算資源。")
    except registry.Stopped:
        try:
            registry.update(rid,"stopped","已停止。保留已登記的樣本和試驗。")
        except registry.Stopped:
            pass
    except Exception as exc:
        txt=str(exc)
        if isinstance(exc,(ValueError,ArithmeticError)) and re.search(r"[\u4e00-\u9fff]",txt):
            message=" ".join(txt.split())[:260]
        else:
            where=exc.__traceback__
            while where and where.tb_next:
                where=where.tb_next
            site=os.path.basename(where.tb_frame.f_code.co_filename) if where else ""
            message=f"本機選股工作中斷（{type(exc).__name__} · {site} 第 {where.tb_lineno if where else 0} 行）。"
        try:
            registry.update(rid,"failed",message)
        except registry.Stopped:
            pass
        if debug:
            raise


if __name__=="__main__":
    sys.addaudithook(worker._offline)
    if len(sys.argv)!=2:
        raise SystemExit(2)
    runtime.configure()
    run(sys.argv[1])
