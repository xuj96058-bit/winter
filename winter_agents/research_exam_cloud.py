"""Budgeted, single-case sessions. A fresh reviewer only sees the first analyst's draft."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from threading import Event, Lock, Thread
import time
from uuid import uuid4

from . import research_exam as exam, research_budget as budget

MODEL = "gpt-6.2-sol"
REVIEW = """
你是第二位獨立研究覆核人。重新查核分析師的 draft、算式及其引用，可完全推翻初稿。
checks 由證據審核程序產生，不是正確答案。若有方法筆記，只作研究方法參考，不能作為數字或事實依據。
按原題重新交付最終答案。"""
# A frozen, non-personal methods library. No evaluation items, labels or case-derived examples.
METHODS = {
    "returns": ("回報、增長和變化", "增長率按期末除以期初再減一，百分數乘百。多期投資回報連乘。分清累計與年化。", ""),
    "ratios": ("利潤率與百分點", "利潤率分母為同期營收。兩個百分數直接相減得百分點。基點是百分點的百分之一。", ""),
    "report": ("財報、盈利與會計口徑", "核對財年、幣種、單位、合併範圍。調整後盈利、攤薄每股盈利及公認會計準則口徑不能互換。", ""),
    "cash": ("現金流和估值", "自由現金流常用經營現金流減去資本支出的絕對值。比較前先統一支出符號與定義。", ""),
    "risk": ("風險與回撤", "回撤以當時歷史最高淨值為基準。回撤幅度取絕對值；未回前高時長與深度分開。", ""),
    "weights": ("持倉權重與集中度", "穿透持倉需同時知道基金在組合的權重與該成分在基金的同期權重。缺少一項時不推估。", ""),
    "events": ("事件、新聞與發布時間", "政策宣布、生效和資料所屬期有別。財經新聞須區分市場預期、已實現數字和前瞻指引。", ""),
    "macro": ("利率、通脹和就業", "區分年變動與月變動。利率區間中點取上下限均值。發布值和事後修訂值要分開。", ""),
    "sample": ("樣本、策略、成本與區間", "分清完整樣本、訓練與驗證樣本。總成本包括不同費項。差異區間含零不足以確立優勢。", ""),
}


def memory_for(question):
    from early_winter.workbench.knowledge_retrieval import rank_documents
    matches, _ = rank_documents(question, METHODS, retrieval_mode="bm25")
    keys = sorted(matches, key=lambda k:(-matches[k]["score"], k))
    return {k:METHODS[k][1] for k in keys[:2] if matches[k]["score"] > 0}


def prepare(c, docs, arm, draft=None):
    q = exam.public_input(c, docs)
    if arm in ("team_no_memory", "team"):
        refs = draft.get("refs", [])
        checks = {"duplicate_refs": len(refs) != len(set(refs)),
                  "missing_citation": not refs and draft.get("value") != "NA"}
        try:
            checks["arithmetic"] = str(exam.arithmetic(draft.get("value")))
        except (ValueError, ArithmeticError, SyntaxError, RecursionError):
            checks["arithmetic"] = None
        q.update(draft=draft, checks=checks)
        if arm == "team":
            q["method_notes"] = memory_for(q["question"])
    return {"q1":q}


def request(inputs, arm):
    instructions = exam.INSTRUCTION + (REVIEW if arm.startswith("team") else "")
    return dict(model=MODEL, instructions=instructions, input=exam.compact(inputs), store=False,
                reasoning={"effort":"low"}, service_tier="default", max_output_tokens=768,
                text={"format":dict(type="json_schema", name="winter_research", strict=True,
                                    schema=exam.schema(inputs))})


def call(key, job, arm, inputs):
    from early_winter.workbench import chat
    from early_winter.workbench.research_api import provider_response_identity
    from . import paid_calls
    payload = request(inputs, arm)
    if not key or key in exam.compact(payload):
        raise ValueError("Invalid session key")
    started = time.monotonic()
    transport = lambda: chat._send_json("https://api.openai.com/v1/responses", payload,
                             {"Authorization":"Bearer " + key, "X-Client-Request-Id":str(uuid4())})
    # One transport attempt. Use the same ledger and task ID across all three arms.
    response = paid_calls.send_once(payload, transport, stage="exam_" + arm, job_id=job)
    meta, problem = provider_response_identity(response, MODEL, key)
    rates, _ = paid_calls._rates(MODEL)
    usd = paid_calls._usage_cost(response, rates)
    if problem or not meta.get("response_model") or usd is None or response.get("status") != "completed":
        raise RuntimeError("unconfirmed_model_or_incomplete")
    texts = [item["text"] for block in response.get("output",[]) if block.get("type")=="message"
             and block.get("role")=="assistant" for item in block["content"] if item.get("type")=="output_text"]
    if len(texts) != 1 or key in texts[0]:
        raise ValueError("invalid_response")
    result = json.loads(texts[0])
    if set(result) != {"q1"} or set(result["q1"]) != {"refs","value"}:
        raise ValueError("schema_mismatch")
    usage = response["usage"]
    receipt = dict(model=meta["response_model"], seconds=round(time.monotonic()-started,3),
                   input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"],
                   usd=round(usd, 7), request_sha256=exam.digest(payload), job_id=job)
    return result, receipt


def run_cloud(directory, key, stop, progress, *, limit=None, pack=exam.PACK):
    import runtime
    from . import paid_calls
    from early_winter.workbench import chat
    cases, docs = exam.load_pack(pack)
    if exam.digest([cases, docs]) != "2115c174f8b30da4be5e96f096fe821a5adcf1a8b476d3f62ac0ebb842100100":
        raise ValueError("Unreviewed benchmark content")
    if limit:
        cases = cases[:limit]
    job = "exam-" + exam.digest([exam.POLICY, MODEL, REVIEW, METHODS, exam.INSTRUCTION])[:20]
    run_day = budget.hk_today()
    current = {"done":0, "total":len(cases)*3, "issue":None}
    guard = Lock()
    def fail(reason):
        with guard:
            if not current["issue"]:
                current["issue"] = reason
            stop.set()
    def one(c):
        draft = None
        # Counterbalance ordering of the independent reviewers.
        arms = ["team_no_memory", "team"]
        if int(exam.digest(c["id"])[0], 16) % 2:
            arms.reverse()
        for arm in ["sol", *arms]:
            inputs = prepare(c, docs, arm, draft)
            dest = directory / arm / (exam.packet_key(inputs, arm) + ".json")
            if dest.exists():
                saved = json.loads(dest.read_text(encoding="utf8"))
                item = saved["entries"][c["id"]]
                if (saved["receipt"]["request_sha256"] != exam.digest(request(inputs,arm))
                        or item["case_sha256"] != exam.digest(c)):
                    raise ValueError("stale_run")
                pred = item["prediction"]
            else:
                if stop.is_set() or budget.hk_today()!=run_day:
                    return
                try:
                    result, receipt = call(key, job, arm, inputs)
                except paid_calls.PaidBudgetError:
                    return fail("budget")
                except chat.ChatError as exc:
                    code = getattr(exc, "http_status", None)
                    return fail("http_"+str(code) if type(code) is int else "transport")
                except (RuntimeError, ValueError, KeyError, TypeError):
                    return fail("unverified_reply")
                exam.store_result(directory, arm, [c], inputs, result, receipt)
                pred = result["q1"]
            if arm == "sol":
                draft = pred
            with guard:
                current["done"] += 1
                progress(dict(current))
    with runtime.try_file_lock(directory / "session.lock") as held:
        if not held:
            raise RuntimeError("already_running")
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="winter-exam") as pool:
            waiting = iter(sorted(cases,key=lambda c:exam.digest(c["id"])))
            one(next(waiting))
            tasks = set()
            while not stop.is_set():
                while len(tasks)<3 and (c:=next(waiting,None)) is not None:
                    tasks.add(pool.submit(one,c))
                if not tasks:
                    break
                done,tasks = wait(tasks,return_when=FIRST_COMPLETED)
                for task in done:
                    task.result()
    if current["done"] < current["total"] and not current["issue"]:
        current["issue"] = "stopped"
    return current


class Session:
    """Transient team run. No credential or transport in the persisted record."""
    def __init__(self):
        self.stop = Event()
        self.state = dict(done=0,total=300,issue=None)
        self.active = False

    def launch(self, directory, key, *, limit=None):
        if self.active:
            return
        directory.mkdir(parents=True,exist_ok=True)
        self.active = True
        def run():
            try:
                self.state = run_cloud(directory, key, self.stop,
                    lambda snapshot: setattr(self, "state", snapshot), limit=limit)
            except Exception:
                self.state = dict(self.state,issue="session_error")
            finally:
                self.active = False
        Thread(target=run, name="Winter research exam",daemon=True).start()
