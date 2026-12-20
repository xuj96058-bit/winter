"""Autonomous job coordinator. Strict direction: development -> selection -> sealed check."""
from __future__ import annotations

import gc
import threading
import time

from ..lab_cloud import CloudError
from ..lab_data_sources import digest
from . import (author, cloud, critique, experience, journal, judge, machine, mandate, methods, mine,
               portfolio, remedy, signals, sources, synthesis)

_THREADS = {}
_GUARD = threading.RLock()
_MAX_JOBS = threading.BoundedSemaphore(1)


class _Halt(Exception):
    pass


class Session:
    def __init__(self,doc,writer=None,*,observer=None):
        self.doc = doc
        self.rid = doc["id"]
        self.plan = doc["plan"]
        self.writer = writer
        self.observer = observer
        self.start = time.monotonic()
        self.markets = {}

    def elapsed(self):
        now = time.monotonic()
        self.doc["elapsed"] = round(self.doc["elapsed"]+(now-self.start),4)
        self.start = now
        return self.doc["elapsed"]

    def checkpoint(self,phase,note="",*,memories=(),interrupt=True):
        self.elapsed()
        journal.save(self.doc,phase,note,memories=memories)
        if self.observer:
            self.observer(self.rid,phase)
        if interrupt:
            self.control()

    def control(self):
        action = journal.request(self.rid)
        if action=="cancel":
            self.end("cancelled","任務已取消，已完成的紀錄保留。")
        if action=="pause":
            self.end("paused","已在安全檢查點暫停。恢復後沿用原目標、資料與剩餘預算。")
        if self.elapsed()>=self.plan["max_seconds"]:
            self.end("expired","已用盡研究時間，未再開始新步驟。")

    def end(self,state,note,*,memories=()):
        self.elapsed()
        if state!="paused":
            self.doc.pop("pending",None)
        if state not in ("completed","paused"):
            self.doc["decision"] = dict(status=state,reasons=[note])
        journal.save(self.doc,dict(completed="已完成",paused="已暫停",failed="未完成",expired="已到時限",
                                    cancelled="已取消",blocked="已停止")[state],note,state=state,memories=memories)
        raise _Halt

    def _load(self):
        doc,p = self.doc,self.plan
        current = judge.engine_hash()
        if "engine_hash" in doc and doc["engine_hash"]!=current:
            self.end("blocked","研究程式已變更，不能混用舊結果，請建立新實驗。")
        doc.update(engine_hash=current,rules=judge.RULES)
        if "policy" not in doc:
            doc["policy"] = methods.active(p)
        self.checkpoint("搜尋行情","鎖定 "+str(len(p["symbols"]))+" 隻美股、來源與研究限制。")
        rows = []
        for i,symbol in enumerate(p["symbols"]):
            data = None
            if p["source"]=="csv":
                data = (journal.folder(self.rid)/"inputs"/(symbol+".csv")).read_bytes()
                if digest(data)!=doc["uploads"][symbol]:
                    self.end("blocked","CSV 已變更，停止恢復。")
            frame,receipt = sources.market(symbol,p["source"],network=p["network"],
                                            start=p["start"],end=p["end"],upload=data)
            self.markets[symbol] = frame
            rows.append(receipt)
            self.checkpoint(f"核對行情 {i+1}/{len(p['symbols'])}")
        snapshot = mandate.fingerprint(rows)
        if "snapshot" in doc and snapshot!=doc["snapshot"]:
            self.end("blocked","前次行情指紋不符，沒有改用另一份資料。")
        doc.update(snapshot=snapshot,sources=rows,periods=judge.periods(self.markets))
        if "experience" not in doc:
            doc["experience"] = experience.read(doc)
        if doc["experience"].get("studies"):
            n=len(doc["experience"]["studies"])
            self.checkpoint("檢索失敗紀錄",f"匹配 {n} 個同題實驗，只借用開發期的失敗特徵。")
        self.checkpoint("資料已鎖定",f"共 {sum(len(m) for m in self.markets.values()):,} 根五分鐘線，分段之間各隔一個交易日。")

    def _reservation(self,kind):
        return self.doc["periods"][kind]

    def _model_frames(self,trial,frames,kind):
        return frames

    def _describe(self,trial):
        return machine.describe(trial["source"])

    def _period(self,kind):
        span = self.doc["periods"][kind]
        if kind!="final":
            journal.register(self.rid,self.plan["symbols"],self._reservation(kind),kind)
        frames = {}
        for i,(s,bars) in enumerate(self.markets.items()):
            data = bars.loc[span["start"]:span["end"]]
            frames[s] = signals.prepare(data,self.plan)
            if kind!="final":
                self.control()
        return frames

    def _write(self,terms,index,repairs,frames):
        p,doc = self.plan,self.doc
        if not index and (baseline:=author.baseline(p)):
            return baseline
        if p["cloud"]:
            if not self.writer:
                raise CloudError("此題需要重新確認雲端連線與本題授權。")
            packet = cloud.packet(p,doc["attempts"],doc["policy"],doc["counts"],terms,
                                  repair=repairs[-1] if repairs else None)
            packet["negative_development_history"] = doc.get("experience",{}).get("lessons",[])[:10]
            self.control()
            try:
                return self.writer.propose(packet,index,len(repairs))
            finally:
                doc["receipt"] = self.writer.receipt()
        memo=doc.get("experience",{})
        before=memo.get("lessons",[])
        avoid=set(memo.get("rejected",[]))
        seen={a.get("shape") for a in doc["attempts"]}
        if p["mode"]=="C" and index and "counterexample" not in {a["method"] for a in doc["attempts"]}:
            last=doc["attempts"][-1]
            trial=remedy.propose(last)
            if trial and machine.describe(trial["source"])["shape"] not in avoid|seen:
                return trial
        # Learn a different conditional tree when the initial theory fails, or on a repeat study.
        if p["mode"]=="C" and (index in (3,6,10,14) or before and index==0):
            notes=before+[dict(issues=[x["code"] for x in a.get("diagnosis",{}).get("issues",[])])
                          for a in doc["attempts"]]
            for variant in range(3):
                rev=index+variant+len(memo.get("studies",[]))
                horizon=experience.revision(notes,rev)
                trial=synthesis.generate(frames,p,horizon,rev,
                                         **mine.search_log(doc,"tree",horizon=horizon,revision=rev))
                if trial and machine.describe(trial["source"])["shape"] not in avoid|seen:
                    return trial
        candidates=list(doc["attempts"])
        for _ in range(20):
            trial=author.choose(p,candidates,terms,doc["policy"])
            if machine.describe(trial["source"])["shape"] not in avoid|seen:
                return trial
            candidates.append(trial)
        raise ValueError("沒有未試過的結構假設，停止重複搜索。")

    def _evaluate(self,trial,frames):
        doc,plan = self.doc,self.plan
        info = self._describe(trial)
        memo=doc.get("experience",{})
        if trial["method"]!="baseline" and info["shape"] in memo.get("rejected",[]):
            raise ValueError("這種程式結構在相同開發資料中已被否決，請改用新機制。")
        if any(a.get("shape")==info["shape"] and a.get("train") for a in doc["attempts"]):
            raise ValueError("只有參數、命名或註解改變，沒有新的邏輯結構。")
        code = info["source"]
        outputs = signals.execute(code,self._model_frames(trial,frames,"train"))
        behavior = signals.behavior(outputs)
        duplicate = next((a["index"] for a in doc["attempts"] if a.get("behavior")==behavior),None)
        outcome = portfolio.run(frames,outputs,plan)
        diagnosis = critique.assess(outcome,outputs,plan,doc["counts"])
        m = outcome["metrics"]
        reasons = judge.screen(m,plan,phase="train")
        if plan["mode"]=="C" and duplicate is None and m["trades"]>=60 and reasons:
            pattern=remedy.pattern(frames,outcome["trades"],**mine.search_log(doc,"adverse"))
            if pattern:
                diagnosis["adverse_pattern"]=pattern
        withdrawn=False
        if "remedy" in trial:
            parent=doc["attempts"][trial["remedy"]["parent"]]
            diff=remedy.compare(parent["train"],m)
            trial["remedy"]["comparison"]=diff
            if not diff["improved"]:
                reasons.insert(0,"反例改版的淨回報未改善或回撤增加，按預先寫明的條件撤回。")
                withdrawn=True
        repeated = trial["method"]!="baseline" and behavior in memo.get("behaviors",[])
        if repeated:
            reasons.insert(0,"同題歷史已出現相同的開發期訊號，剔除。")
        if duplicate is not None:
            reasons.insert(0,f"與第 {duplicate+1} 版進出場事件完全相同，排除重複。")
        result = "duplicate" if duplicate is not None or repeated else ("disproved" if withdrawn or critique.falsified(m,plan)
                 else "inconclusive" if reasons else "shortlist")
        score = critique.utility(m,plan)
        return {**trial,**info,"train":m,"diagnosis":diagnosis,"score":score,"behavior":behavior,
                "duplicate":duplicate is not None or repeated,"outcome":result,"dev_reasons":reasons},outcome

    def _iteration(self,frames,terms):
        doc,p = self.doc,self.plan
        history = doc["attempts"]
        index = len(history)
        repairs = doc.get("repairs",[])
        while True:
            self.checkpoint(f"設計第 {index+1} 版")
            proposed = doc.get("pending")
            trial = None
            outcome = None
            try:
                if not proposed:
                    proposed = self._write(terms,index,repairs,frames)
                    doc["pending"] = proposed
                    self.checkpoint(f"隔離測試第 {index+1} 版",proposed["title"])
                trial,outcome = self._evaluate(proposed,frames)
                if trial["duplicate"] and proposed["origin"]=="openai" and not repairs:
                    raise ValueError(trial["dev_reasons"][0])
            except CloudError:
                raise
            except (ValueError,OverflowError,ArithmeticError) as exc:
                reason = str(exc)[:260]
                if p["cloud"] and proposed and proposed["origin"]=="openai" and not repairs:
                    repairs.append(dict(source=proposed["source"][:6400],error=reason))
                    doc["repairs"] = repairs
                    doc.pop("pending",None)
                    self.checkpoint(f"修復第 {index+1} 版",reason)
                    continue
                if not proposed:
                    proposed = dict(method="new_logic",title="未能產生有效版本",change="",source="",
                                    origin="openai" if p["cloud"] else "local",falsifier="")
                trial = {**proposed,"outcome":"invalid","error":reason,"dev_reasons":[reason]}
                outcome = None
            break
        trial.update(index=index,repairs=repairs,parent=index-1 if index else None)
        if "pending_searches" in doc:
            trial["condition_searches"]=doc.pop("pending_searches")
        if index and history[-1].get("diagnosis"):
            trial["responds_to"] = [x["code"] for x in history[-1]["diagnosis"]["issues"]]
        doc.pop("repairs",None)
        doc.pop("pending",None)
        history.append(trial)
        if outcome:
            journal.artifact(doc,f"program-v{index+1}.py",trial["source"].encode())
            journal.artifact(doc,f"train-v{index+1}.json",outcome)
        rows = [("strategy",str(index),dict(index=index,source=trial.get("sha256"),title=trial["title"],
                                                parent=trial["parent"],change=trial["change"])),
                ("experiment",str(index),dict(outcome=trial["outcome"],metrics=trial.get("train"),
                                                fingerprint=trial.get("behavior")))]
        if trial["outcome"]!="shortlist":
            rows.append(("failure",str(index),dict(causes=trial.get("diagnosis"),reasons=trial["dev_reasons"])))
        self.checkpoint(f"已評估第 {index+1} 版",
                        trial["title"]+" · "+(" ".join(trial["dev_reasons"]) or "開發期達標，仍須驗證。"),
                        memories=rows)

    def _development(self):
        if "shortlist" in self.doc:
            return
        doc,plan = self.doc,self.plan
        self.checkpoint("建立開發期特徵","只在開發期搜尋及修正假設。")
        frames = self._period("train")
        doc["counts"] = critique.counts(frames)
        terms = []
        if plan["mode"]!="A":
            horizon = 48 if plan.get("higher") and plan.get("cloud") else 12
            terms,tested = mine.discover(frames,plan,horizon=horizon)
            doc["discovery"] = dict(tested=tested,candidates=terms[:8],label=f"{horizon} 根五分鐘線後變動，只用於開發期提案")
            self.checkpoint("提出假設",f"比較 {tested} 組條件，標籤與策略可用欄位分離。")
        while len(doc["attempts"])<plan["max_rounds"]:
            try:
                self._iteration(frames,terms)
            except CloudError as exc:
                if not any(a.get("train") for a in doc["attempts"]):
                    raise
                doc["writer_stop"] = str(exc)
                self.checkpoint("寫碼已停止",str(exc)+" 僅驗證已完成版本。")
                break
        doc["shortlist"] = judge.shortlist(doc["attempts"],plan)
        self.checkpoint("關閉策略設計",f"固定 {len(doc['shortlist'])} 個候選版本，此後不再產生新策略。")

    def _reflect(self):
        doc = self.doc
        if "method_report" in doc or self.plan["mode"]=="A":
            return
        self.checkpoint("檢驗研究方法","Harness² 只使用開發期紀錄比較改版次序。")
        report = methods.reflect(doc["attempts"],doc["policy"])
        report["registry"] = methods.compare(doc,report)
        doc["method_report"] = report
        journal.artifact(doc,"method-review.json",report)
        self.checkpoint("研究方法已記錄","候選方法須經後續獨立任務驗證。",memories=[("method","policy",report)])

    def _validate(self):
        doc = self.doc
        if "review" in doc:
            return
        if doc["shortlist"]:
            self.checkpoint("獨立驗證","使用未提供給策略作者的中段資料及雙倍成本。")
            frames = self._period("validation")
            for i in doc["shortlist"]:
                if any(r["index"]==i for r in doc["validations"]):
                    continue
                self.control()
                item = doc["attempts"][i]
                try:
                    outputs = signals.execute(item["source"],self._model_frames(item,frames,"validation"))
                    result = portfolio.run(frames,outputs,self.plan)
                    stress = portfolio.run(frames,outputs,self.plan,stress=2.)["metrics"]
                    validation = dict(index=i,metrics=result["metrics"],stress=stress)
                    journal.artifact(doc,f"validation-v{i+1}.json",result)
                except ValueError as exc:
                    validation = dict(index=i,error=str(exc)[:220])
                doc["validations"].append(validation)
                self.checkpoint("獨立驗證",f"已檢查第 {i+1} 版。")
        doc["review"] = judge.decide(doc["attempts"],doc["validations"],doc["sources"],self.plan)
        self.checkpoint("複核驗證門檻")

    def _final_check(self,outcome,stress):
        return judge.final_check(outcome,stress,self.plan)

    def _commitment(self,trial):
        return judge.commitment(self.plan,self.doc["snapshot"],trial,self.doc["engine_hash"])

    def _seal(self):
        doc,plan = self.doc,self.plan
        i = doc["review"]["winner"]
        if i is None:
            reasons = [r for row in doc["review"]["reviewed"] for r in row["reasons"]]
            if not reasons:
                reasons = [a["error"] for a in doc["attempts"] if a.get("error")]
            doc["decision"] = dict(status="rejected",reasons=list(dict.fromkeys(reasons)) or ["沒有有效候選。"])
            self.end("completed","沒有版本通過初審，最終期保持封存。",
                     memories=[("failure","selection",doc["decision"])])
        trial = doc["attempts"][i]
        seal = self._commitment(trial)
        if doc.get("seal",seal)!=seal or judge.engine_hash()!=doc["engine_hash"]:
            self.end("blocked","程式或策略指紋變更，最終驗證未執行。")
        doc["seal"] = seal
        self.checkpoint("已鎖定入選版本",f"只驗證第 {i+1} 版，程式及成本指紋 {seal[:12]}。")
        message = journal.register(self.rid,plan["symbols"],self._reservation("final"),"final",seal)
        if message:
            self.end("blocked",message)
        # Once the sealed segment has been exposed it cannot be fed back into proposal generation.
        doc["opened"] = journal.utc()
        self.checkpoint("執行唯一最終測試","已消耗本次封存樣本。",interrupt=False)
        frames = self._period("final")
        result = signals.execute(trial["source"],self._model_frames(trial,frames,"final"))
        outcome = portfolio.run(frames,result,plan)
        stress = portfolio.run(frames,result,plan,stress=2.)["metrics"]
        final = self._final_check(outcome,stress)
        journal.artifact(doc,f"final-v{i+1}.json",outcome)
        doc["final"] = dict(index=i,metrics=outcome["metrics"],stress=stress,**final)
        status = "passed" if final["passed"] else "rejected"
        doc["decision"] = dict(status=status,reasons=final["reasons"])
        self.end("completed","僅通過研究門檻，無交易權限。" if final["passed"] else "最終期推翻假設，未再改版。",
                 memories=[("success" if final["passed"] else "failure","sealed",doc["final"])])

    def run(self):
        try:
            self.control()
            if self.doc.get("opened"):
                self.end("blocked","最終測試曾被開啟，不能在中斷後重跑。")
            self._load()
            self._development()
            gc.collect()
            self._reflect()
            self._validate()
            gc.collect()
            self._seal()
        except _Halt:
            pass
        except Exception as exc:
            # Do not propagate a provider error, key, signed URL, local path, or traceback to the UI.
            reason = str(exc)[:300] if isinstance(exc,ValueError) else "研究步驟失敗，類型為 "+type(exc).__name__
            if any(k in reason for k in ("http://","https://","\\","sk-","Bearer ")):
                reason = "輸入或資料檢查失敗，已隱藏可能含私密資料的錯誤。"
            self.doc["decision"] = dict(status="failed",reasons=[reason])
            self.elapsed()
            journal.save(self.doc,"研究中止",reason,state="failed")
        return self.doc


def run(rid,*,key=None,consent=False,observer=None):
    with journal.lock(rid) as acquired:
        if not acquired:
            raise ValueError("這項研究已有執行程序。")
        doc = journal.load(rid)
        if doc["state"] in journal.TERMINAL:
            return doc
        if doc.get("continuous"):
            raise ValueError("長期研究由獨立研究服務控制，請在長期研究頁管理。")
        waiting=False
        while True:
            with journal.research_slot() as free:
                if free:
                    writer = None
                    if doc["plan"]["cloud"] and journal.request(rid) not in ("cancel","pause"):
                        writer = cloud.connect(doc,key,consent=consent)
                    result = Session(doc,writer,observer=observer).run()
                    break
            if journal.request(rid) in ("cancel","pause"):
                # The user can close a waiting job even while another study owns the slot.
                action=journal.request(rid)
                if action not in ("cancel","pause"):
                    continue
                state="cancelled" if action=="cancel" else "paused"
                if state=="cancelled":
                    doc["decision"]=dict(status=state,reasons=["等候執行期間已取消。"])
                journal.save(doc,"已取消" if state=="cancelled" else "已暫停","尚未取得研究執行名額。",state=state)
                result=doc
                break
            if not waiting:
                journal.save(doc,"等候研究名額","另一題正在執行。輪到本題時才會開始計時或連線。")
                waiting=True
            time.sleep(.5)
        if doc["plan"]["cloud"] and result["state"] in journal.TERMINAL:
            cloud.finish(result)
        return result


def running(rid):
    with _GUARD:
        thread = _THREADS.get(rid)
        if thread and thread.is_alive():
            return True
    with journal.lock(rid) as acquired:
        return not acquired


def start(rid,*,key=None,consent=False):
    """Background work belongs to this desktop, not to a browser session or the trading supervisor."""
    doc = journal.load(rid)
    if doc.get("continuous"):
        raise ValueError("請在長期研究控制台管理這項研究。")
    if doc["state"] in journal.TERMINAL:
        raise ValueError("研究已結束，不能重開。")
    if doc["plan"]["cloud"] and (not key or consent is not True) and journal.request(rid)!="cancel":
        raise ValueError("請為本次研究確認雲端授權。")
    def work():
        try:
            with _MAX_JOBS:
                run(rid,key=key,consent=consent)
        except Exception as exc:
            try:
                with journal.lock(rid) as acquired:
                    if acquired:
                        latest = journal.load(rid)
                        if latest["state"] not in journal.TERMINAL:
                            why = str(exc) if isinstance(exc,CloudError) else "無法啟動研究，請檢查本機設定。"
                            latest["decision"] = dict(status="failed",reasons=[why])
                            journal.save(latest,"未能啟動",why,state="failed")
            except Exception:
                pass
        finally:
            with _GUARD:
                _THREADS.pop(rid,None)
    with _GUARD:
        if running(rid):
            raise ValueError("這項研究已在執行。")
        t = threading.Thread(target=work,daemon=True,name="winter-rsi-"+rid[3:11])
        _THREADS[rid] = t
        t.start()
