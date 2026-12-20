"""The managed C session extends, and cannot lower, the existing independent RSI gates."""
from __future__ import annotations

from .. import lab_cloud
from ..quant_science import audit,authoring,lab,mandate as science
from ..lab_data_sources import digest, _write
from ..strategy_rsi import cloud, journal, judge, machine, mandate, remedy, research, signals, sources
from . import agenda, design, evaluator, funding, planner, review, samples, store


def create(topic, selection, uploads, state, cap):
    cfg=state["config"]
    t=topic["plan"]
    rounds,cap=planner.allocation(t["rating"],cfg,cap)
    plan=mandate.create(mode="C",basis="discovery",goal=cfg["goal"]+"\n"+planner.prompt(t),
                        source=selection["source"],symbols=selection["symbols"],
                        start=selection["start"],end=selection["end"],objective=cfg["objective"],
                        higher=True,cloud=cfg["cloud"],max_usd=cap,model=cfg["model"],
                        max_dd=cfg["max_dd"],max_rounds=rounds,max_seconds=7200,
                        book={"max_hold":312,"fee_bps":5.,"slip_bps":5.})
    def bind(db,doc):
        s=store.control(db)
        if (s["current"] or s["intent"]!="run" or s["revision"]!=state["revision"] or s["config"]!=cfg
                or s["grant_id"]!=state["grant_id"]):
            raise ValueError("研究指令已變更，未重複建立。")
        rid=doc["id"]
        active=science.enabled(cfg,selection)
        flags=samples.reserve(db,rid,selection["periods"],selection["symbols"],selection["witness"],warmup=active)
        memory=review.memory(db)
        attempt_no=db.execute("SELECT COUNT(*)+1 FROM cr_jobs").fetchone()[0]
        assignment=dict(topic=t,selection=selection,why=topic["why"],debt=topic["debt"],
                        calendar_fresh=flags,ordinal=attempt_no,plan_hash=doc["plan_hash"],
                        policy=evaluator.PROTOCOL,code_hash=evaluator.fingerprint(),
                        briefing=review.briefing(memory),cross_avoid=list(dict.fromkeys(
                            x for r in memory for x in r["avoid"]))[:100])
        if active:
            assignment["science"]=science.register(db,t,cfg,selection,attempt_no)
        if plan["source"]=="csv":
            for sym in selection["witness"]:
                value=uploads[sym]
                assignment.setdefault("witness_files",{})[sym]=digest(value)
                _write(journal.folder(rid)/"inputs"/(sym+".csv"),value)
        seal=mandate.fingerprint(assignment)
        doc.update(continuous=seal,assignment=assignment)
        when=store.now()
        n=db.execute("""UPDATE cr_topics SET status='running',run=?,updated=?,reason=?,catalog=?
                        WHERE id=? AND key=? AND status='queued' AND run IS NULL""",
                     (rid,when,topic["why"],selection["catalog"],topic["id"],topic["key"])).rowcount
        if n!=1:
            raise ValueError("課題已由其他研究領取。")
        db.execute("""INSERT INTO cr_jobs(run,topic,started,assignment,seal,status,grant_id)
                      VALUES(?,?,?,?,?,'running',?)""",
                   (rid,topic["id"],when,store.encode(assignment),seal,s["grant_id"] if plan["cloud"] else ""))
        db.execute("""UPDATE cr_control SET current=?,phase='running',detail=?,catalog=?,updated=?,wake=0,errors=0
                      WHERE id=1""",(rid,t["question"],selection["catalog"],when))
        store.log(db,"claim",topic["why"]+" "+t["question"],rid)
    return journal.create(plan,{s:uploads[s] for s in plan["symbols"]} if plan["source"]=="csv" else None,bind=bind)


class Session(research.Session):
    def __init__(self,doc,writer=None,*,observer=None):
        super().__init__(doc,writer,observer=observer)
        self.assignment=store.assignment(self.rid)
        self.selection=self.assignment["selection"]
        self.topic=self.assignment["topic"]
        self.lab=None

    def control(self):
        super().control()
        state=store.status()
        if state["current"]!=self.rid or state["intent"] not in ("run","pause"):
            self.end("cancelled","長期研究已關閉，保留進度和已用樣本。")
        if state["intent"]=="pause":
            self.end("paused","長期研究已在安全檢查點暫停。")
        if state["resource"].get("ok") is False:
            note="、".join(state["resource"].get("issues",[]))+"，已保存本題，稍後自動檢查本機資源。"
            self.doc["wait"]=dict(kind="resources",wake=store.now()+180,note=note)
            self.end("paused",note)
        if self.assignment["code_hash"]!=evaluator.fingerprint() or self.assignment["policy"]!=evaluator.PROTOCOL:
            self.end("blocked","研究評估程式已更新，不混用或重新開啟原樣本。")

    def _load(self):
        if (self.doc.get("continuous")!=mandate.fingerprint(self.assignment)
            or self.doc.get("assignment")!=self.assignment or self.doc["plan_hash"]!=self.assignment["plan_hash"]):
            self.end("blocked","研究課題指紋不符，不繼續。")
        super()._load()
        if (self.doc["periods"]!=self.selection["periods"] or
                any(row["fingerprint"]!=self.selection["signatures"][row["symbol"]] for row in self.doc["sources"])):
            self.end("blocked","實際行情與事先登記不符。")
        self.doc["generation"]=self.assignment["ordinal"]
        self.doc["cross_avoid"]=self.assignment["cross_avoid"]
        if self.assignment.get("science"):
            self.lab=lab.Lab(self.doc,self.markets,self.control)

    def _reservation(self,kind):
        return samples.span_for(self.doc["periods"],kind,bool(self.assignment.get("science")))

    def _period(self,kind):
        frames=super()._period(kind)
        if kind=="train" and self.lab:
            self.checkpoint("數學研究",self.assignment["science"]["question"])
            self.lab.open_train()
            r=self.doc["science"]
            self.checkpoint("完成模型篩選",f"比較 {len(r['fields'])} 個輸入，登記 {r['search']['tries']} 次方向試驗。")
        return frames

    def _describe(self,trial):
        return lab.describe(self.doc,trial)

    def _model_frames(self,trial,frames,kind):
        return self.lab.project(trial,frames,kind) if self.lab else frames

    def _research_seal(self):
        doc=self.doc
        base=[doc["shortlist"],doc["attempts"]]
        if self.lab:
            base.extend([doc["science"],doc["model_audit"]])
        return mandate.fingerprint(base)

    def _defer(self,exc):
        self.control()
        self.doc["wait"]=dict(kind=exc.kind,wake=exc.wake,note=str(exc))
        self.end("paused",str(exc))

    def _write(self,terms,index,repairs,frames):
        doc=self.doc
        if "event_terms" not in doc:
            doc["event_terms"]=design.terms(frames,self.topic)
        store.trial(self.rid,f"v{index+1}_{len(repairs)}","control" if index<2 else "repair" if repairs else "design")
        if index<2 or not self.plan["cloud"] or (self.lab and index<=5):
            trial=design.propose(doc,self.topic,frames,index)
            if trial:
                return trial
        if not self.plan["cloud"]:
            return super()._write(terms,index,repairs,frames)
        packet=cloud.packet(self.plan,doc["attempts"],doc["policy"],doc["counts"],terms,
                            repair=repairs[-1] if repairs else None)
        packet.update(prior_development=self.assignment["briefing"],registered_event=doc["event_terms"],
                      original_contrast=doc["attempts"][1].get("experiment") if len(doc["attempts"])>1 else None)
        if self.lab:
            packet["science"]=authoring.concepts(doc)
        self.control()
        try:
            return self.writer.propose(packet,index,len(repairs))
        except funding.Wait as exc:
            self._defer(exc)
        except lab_cloud.CloudError as exc:
            doc["cloud_incident"]=str(exc)
            raise
        finally:
            doc["receipt"]=self.writer.receipt()

    def _evaluate(self,trial,frames):
        item,outcome=super()._evaluate(trial,frames)
        if len(self.doc["attempts"])==1 and self.doc["attempts"][0].get("train"):
            baseline=self.doc["attempts"][0]["train"]
            comparison=remedy.compare(baseline,item["train"])
            comparison["comparable"]=min(baseline["trades"],item["train"]["trades"])>0
            comparison["change"]=item["change"]
            item["experiment"]=comparison
            if not comparison["comparable"]:
                comparison["improved"]=False
                item["dev_reasons"].append("對照其中一版沒有交易，無法識別改動的影響。")
                if not item["duplicate"] and item["outcome"]!="disproved":
                    item["outcome"]="inconclusive"
            elif not comparison["improved"]:
                item["dev_reasons"].append("預先指定的改動沒有提高淨回報並維持回撤，撤回。")
                if not item["duplicate"]:
                    item["outcome"]="disproved"
        if self.lab:
            audit.withdrawal(item,self.doc["attempts"])
        return item,outcome

    def _development(self):
        if "shortlist" not in self.doc:
            self.checkpoint("讀取跨題記憶",f"帶入 {self.assignment['briefing']['studies']} 題開發教訓。V1、V2 使用同一組行情與資金。")
        super()._development()
        doc=self.doc
        if "development_seal" not in doc:
            # V1 was a comparator. No promotion of the control as a discovery.
            candidates=[a for a in doc["attempts"] if a["index"]>0]
            if self.lab:
                self.checkpoint("獨立開發稽核","核對實際收益路徑、移除對照、搜尋次數與組合風險。")
                if "train" not in self.lab.banks:
                    # A checkpoint after closing design may resume directly inside the audit.
                    # Replay only the already sealed estimates, never run a new search.
                    if not doc.get("science"):
                        self.end("blocked","缺少已鎖定的開發模型，停止稽核。")
                    self.lab.open_train()
                doc["model_audit"]=audit.development(doc,self.lab)
                journal.artifact(doc,"method-audit.json",doc["model_audit"])
                candidates=audit.admission(doc,candidates)
            doc["shortlist"]=judge.shortlist(candidates,self.plan)
            doc["development_seal"]=self._research_seal()
            self.checkpoint("鎖定研究候選","對照版不參加選拔。此後停止改寫，保留所有失敗及重複版本。")
        if self.writer and "agenda" not in doc and not doc.get("writer_stop"):
            self.checkpoint("反方復盤","只交付開發統計，獨立驗證尚未開始。")
            try:
                doc["agenda"]=agenda.critic(self.writer,doc,self.topic,self.assignment["briefing"])
            except funding.Wait as exc:
                self._defer(exc)
            except (lab_cloud.CloudError,ValueError) as exc:
                doc["agenda"]=dict(proposals=[],error="反方復盤未取得可核對的提案。")
                if isinstance(exc,lab_cloud.CloudError):
                    doc["cloud_incident"]=str(exc)
            finally:
                doc["receipt"]=self.writer.receipt()
            self.checkpoint("後續課題已保存","本機選題器會去重及評分。")

    def _witness(self):
        span=self.selection["periods"]["validation"]
        syms=self.selection["witness"]
        journal.register(self.rid,syms,self._reservation("witness"),"witness",self.doc["continuous"])
        out={}
        receipts=[]
        for s in syms:
            self.control()
            raw=None
            if self.plan["source"]=="csv":
                raw=(journal.folder(self.rid)/"inputs"/(s+".csv")).read_bytes()
                if digest(raw)!=self.assignment["witness_files"][s]:
                    self.end("blocked","留出行情檔案已被更改。")
            bars,receipt=sources.market(s,self.plan["source"],start=self.plan["start"],end=self.plan["end"],upload=raw)
            if receipt["fingerprint"]!=self.selection["signatures"][s]:
                self.end("blocked","留出股票行情不符。")
            receipts.append(receipt)
            if self.lab:
                self.lab.witness[s]=bars.loc[self.doc["periods"]["train"]["start"]:span["end"]]
            out[s]=signals.prepare(bars.loc[span["start"]:span["end"]],self.plan)
        if mandate.fingerprint(sorted(receipts+self.doc["sources"],key=lambda r:r["symbol"]))!=self.selection["data_snapshot"]:
            self.end("blocked","留出資料來源或企業行動版本不符。")
        self.doc["witness_sources"]=receipts
        return out

    def _validate(self):
        doc=self.doc
        if doc.get("development_seal")!=self._research_seal():
            self.end("blocked","開發程式、假設或候選順序與鎖定版本不符。")
        super()._validate()
        if self.lab and not doc["shortlist"]:
            doc["review"]["reviewed"]=[dict(index=a["index"],score=a.get("score",-1e6),
                reasons=a.get("dev_reasons") or ["未能進入獨立評估。"]) for a in doc["attempts"] if a["index"]>0]
            doc["review"]["screen_only"]=True
        i=doc["review"]["winner"]
        if i is None or "robustness" in doc:
            return
        self.checkpoint("進階獨立評估",f"只檢驗 V{i+1}。若失敗，不能在同一樣本改選其他版本。")
        def progress(label,value):
            doc.setdefault("sensitivity_log",{})[label]=value
            self.checkpoint("進階獨立評估","已完成 "+label)
        trial=doc["attempts"][i]
        raw=self._period("validation")
        witness=self._witness()
        primary=self._model_frames(trial,raw,"validation")
        unseen=self._model_frames(trial,witness,"witness")
        outcome=evaluator.validate(primary,unseen,trial["source"],self.plan,progress)
        if trial.get("model"):
            review_result=audit.validate(doc,trial,raw,self.lab)
            outcome["model"]=review_result
            outcome["reasons"].extend(review_result["reasons"])
            outcome["passed"]=bool(outcome["passed"] and review_result["passed"])
        doc["robustness"]=outcome
        if not outcome["passed"]:
            doc["review"]["winner"]=None
            for row in doc["review"]["reviewed"]:
                if row["index"]==i:
                    row["reasons"].extend(outcome["reasons"])
        journal.artifact(doc,"validation-robustness.json",outcome)
        self.checkpoint("進階評估已保存","通過進階評估。" if outcome["passed"] else "未通過，最終樣本保持封存。")

    def _commitment(self,trial):
        doc=self.doc
        if (not doc.get("robustness",{}).get("passed") or machine.describe(trial["source"])["sha256"]!=trial["sha256"]
            or self.assignment["code_hash"]!=evaluator.fingerprint() or doc["development_seal"]!=self._research_seal()):
            self.end("blocked","缺少獨立評估或程式已更動，不能開啟最終期。")
        with store.connect() as db:
            doc["attempt_count"]=db.execute("SELECT COUNT(*) FROM cr_trials WHERE run=?",(self.rid,)).fetchone()[0]
        if self.lab:
            counts=audit.count(doc)
            if counts!=doc["model_audit"]["attempts"]:
                self.end("blocked","候選版本與實驗總數不符。")
            doc["attempt_count"]=counts["total"]
            from ..quant_science import observation
            try:
                return observation.verify_evidence(doc,trial)
            except (KeyError,OSError,ValueError,TypeError):
                self.end("blocked","無法重建已鎖定的研究證據，保留最終樣本。")
        return mandate.fingerprint([super()._commitment(trial),doc["continuous"],doc["development_seal"],
                                    doc["robustness"],doc["attempt_count"]])

    def _final_check(self,outcome,stress):
        verdict=evaluator.final(outcome,stress,self.plan,n=self.assignment["ordinal"],tries=self.doc["attempt_count"])
        if self.lab and self.doc["attempts"][self.doc["review"]["winner"]].get("model"):
            from ..quant_science import evidence
            span=self.doc["periods"]["final"]
            windows=evidence.benchmarks({s:f.loc[span["start"]:span["end"]] for s,f in self.markets.items()})
            info=audit.diagnostic(outcome,self.lab.panels["final"],self.plan["book"]["initial_cash"],
                                  windows=windows,fee=self.plan["book"]["fee_bps"],replicate=True)
            if not info["crosscheck"]["passed"]:
                verdict["passed"]=False
                verdict["reasons"].append("最終期淨值和風險的獨立計算不符。")
            verdict["model"]=info
            impact=info["capacity"]
            if (not impact["complete"] or impact["net_after_extra_pct"]<=0 or impact["peak_adv_pct"]>1 or
                    not info["risk_adjusted"] or info["risk_adjusted"]["intercept"]["mean_bp"]<=0):
                verdict["passed"]=False
                verdict["reasons"].append("最終樣本的流動性或相對風險調整後收益未通過。")
        return verdict


def run(rid,observer=None):
    with journal.lock(rid) as acquired:
        if not acquired:
            raise ValueError("這項研究已有執行程序。")
        doc=journal.load(rid)
        if not doc.get("continuous"):
            raise ValueError("不是已登記的長期研究。")
        if doc["state"] in journal.TERMINAL:
            return doc
        writer=None
        doc.pop("wait",None)
        if doc["plan"]["cloud"] and not journal.request(rid):
            writer=cloud.connect(doc,funding.credential(store.status()),consent=True)
        return Session(doc,writer,observer=observer).run()
