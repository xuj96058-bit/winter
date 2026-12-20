"""One local task, one below-normal priority subprocess, then exit. No remote requests."""
from __future__ import annotations

import os
import sys
import time


def _offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.bind"):
        raise PermissionError("本機機器學習不允許網絡連線。")


def run(rid, *, debug=False):
    import runtime
    from . import registry
    from ..strategy_rsi import journal
    registry.check_id(rid)
    try:
        with runtime.try_file_lock(registry.folder()/"worker.lock") as owns:
            if not owns:
                return
            job=registry.claim(rid)
            with journal.research_slot() as free:
                if not free:
                    raise ValueError("其他 Winter 研究正在運算，請稍後再試。")
                from . import study, service
                from ..continuous import resources
                resources_now=resources.inspect({"disk_gb":2})
                if resources_now["free_gb"]<2 or (resources_now["ram_gb"] is not None and resources_now["ram_gb"]<2):
                    raise ValueError("可用磁碟或記憶體低於 2 GiB。")
                last=time.monotonic()
                note="正在準備本機環境。"
                def progress(value,message):
                    nonlocal last, note
                    note=message
                    registry.update(rid,"running",message,float(value))
                    last=time.monotonic()
                def tick():
                    nonlocal last
                    if time.monotonic()-last>=.8:
                        registry.update(rid,"running",note)
                        last=time.monotonic()
                message=study.execute(job,service.market_root(),progress,tick)
                registry.update(rid,"completed",message,1.)
    except registry.Stopped:
        try:
            registry.update(rid,"stopped","已停止，已使用的樣本仍保留用途紀錄。")
        except registry.Stopped:
            pass
    except Exception as exc:
        import re
        txt=str(exc)
        if isinstance(exc,(ValueError,ArithmeticError)) and re.search(r"[\u4e00-\u9fff]",txt):
            message=" ".join(txt.split())[:260]
        else:
            where=exc.__traceback__
            while where and where.tb_next:
                where=where.tb_next
            site=os.path.basename(where.tb_frame.f_code.co_filename) if where else ""
            message=f"本機工作中斷（{type(exc).__name__} · {site} 第 {where.tb_lineno if where else 0} 行）。請核對版本及資源。"
        try:
            registry.update(rid,"failed",message)
        except registry.Stopped:
            pass
        if debug:
            raise


if __name__=="__main__":
    import runtime
    sys.addaudithook(_offline)
    if len(sys.argv)!=2:
        raise SystemExit(2)
    runtime.configure()
    run(sys.argv[1])
