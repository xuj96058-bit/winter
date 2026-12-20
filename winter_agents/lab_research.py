"""A5 historical research pipeline. No broker, task installer or paid model dependencies."""
from hashlib import sha256
from copy import deepcopy
import math
import re
from . import lab_request, lab_loop
from .lab_instruments import digest, require


def _attachments(store,cid,ids):
    if not ids:
        return {}
    from early_winter import task_documents
    require(store,"本題無附件庫，請重新附上 CSV。")
    owned=dict(task_documents.list_files(store,cid))
    values={}
    for key in ids:
        require(owned.get(key,"").lower().endswith(".csv"),"請只使用同一對話內的 CSV。")
        content=task_documents.read_original(store,cid,key)
        require(sha256(content).hexdigest()==key,"附件雜湊不符，請重新上傳。")
        header={col.strip().lower() for col in content.decode("utf-8-sig").splitlines()[0].split(",")}
        field=("contracts" if "contract" in header else "membership_csv" if "start_date" in header
               else "csv_text")
        require(field not in values, "同一種行情表只能有一份。")
        values[field]=content if field=="contracts" else content.decode("utf-8-sig")
    return values


def _history(spec,request,files,cutoff,audit):
    from . import lab_data, lab_derivatives
    require(not request.get("end_date") or request["end_date"]<=cutoff,"結束日超過本題截止日。")
    if spec["kind"] in ("options","futures"):
        require(set(files)=={"contracts"},"請附上真實逐合約 CSV，須含日期、標的、合約、到期日、乘數和買賣報價。")
        body=files["contracts"]
        raw=lab_derivatives.read_csv(body)
        bars={k:[r for r in rows if r["date"]<=cutoff] for k,rows in raw.items()}
        audit["dataset"]=dict(dataset_id=sha256(body).hexdigest(),source="csv",symbols=spec["symbols"],
                              interval="1d",cutoff=cutoff)
    else:
        require("contracts" not in files,"請使用股票行情 CSV。")
        bars,meta=lab_data.load(dict(request,cutoff=cutoff,**files))
        require(spec.get("currency",meta["currency"])==meta["currency"],"策略與行情貨幣不一致，未進行換匯。")
        audit["dataset"]=meta
        audit["warnings"].extend(meta["warnings"])
    return bars


def _describe(spec,rules,audit):
    pieces=["**研究交接**　"+"、".join(spec["symbols"])+" · "+audit["dataset"]["interval"]+
            " · 資料指紋 "+audit["dataset"]["dataset_id"][:12]]
    if "document" in audit:
        pieces.append("文件依據　PDF 第 "+"、".join(map(str,audit["document"]["pages"]))+" 頁")
    if "developer" in audit:
        pieces.append("採用因子　"+audit["developer"]["formula"])
        if len(spec["symbols"])==1:
            pieces.append(f"因子高於 {rules['entry']:g} 做多，"+("低於" if rules.get("strict_exit") else "不高於")
                          +f" {rules['exit']:g} 離場。訊號於下一根開盤執行。")
        else:
            pieces.append(f"按因子排名，做多前 {spec.get('long_k',1)} 隻，做空末 {spec.get('short_k',0)} 隻。"
                          "訊號於下一根開盤執行。")
    if audit.get("lock"):
        ranges=[f"{start} 至 {end}" for start,end in audit["periods"]]
        pieces.append("開發期 "+ranges[0]+"，驗證期 "+ranges[1]+"，最終測試期 "+ranges[2]+"。")
        pieces.append(f"共比較 {len(audit['trials'])} 版。先鎖定第 {audit['selected']} 版，再執行最終測試。"
                      "上方績效只涵蓋最終測試期。")
    pieces.extend(audit["warnings"])
    return "\n\n".join(pieces)


def run(job,store,root,progress,doc=None,*,plan=None,stage="a3",cloud_factory=None):
    from . import lab_document, lab_derivatives, lab_portfolio, lab_developer, lab_expert
    audit=dict(handoffs=[],trials=[],warnings=[],cloud_usd=0,protocol="winter-research-v2")
    cloud=None
    def costs():
        if cloud:
            audit["cloud"]=cloud.receipt()
            audit["cloud_usd"]=audit["cloud"]["cost_usd"]
    def send(sender,receiver,note):
        item=dict(sender=sender,receiver=receiver,note=note)
        audit["handoffs"].append(item)
        progress("lab_handoff",f"{sender} → {receiver} · {note}",item)
    try:
        q=job["question"]
        opts=job["options"]
        if opts.get("lab_cloud") is True:
            require(opts.get("allow_paid") is True and callable(cloud_factory),"本題缺少雲端授權。")
            cloud=cloud_factory()
        if re.search(lab_expert.REVIEW,q,re.I):
            require(cloud,"請於助手勾選本題雲端授權，未改由本機模型執行。")
        if plan:
            audit=deepcopy(plan["mandate"])
            require(digest(audit)==plan["revision_id"],"A1 交接版本不一致。")
            spec,request,rules=audit["design"],audit["request"],audit["rules"]
            doc=audit.get("document")
        else:
            send("A5","A1","確認歷史研究範圍及原始條件")
            require(not re.search(lab_request.BLOCK,q,re.I),"研究結果不可用於下單或自動交易。")
            if not doc and opts.get("strategy_pdf"):
                require(store,"請在助手上傳 PDF。")
                doc=lab_document.analyze(store,job["conversation_id"],opts["strategy_pdf"],q)
            if doc:
                from .lab_clerk import classify
                audit["document"]=doc
                audit["warnings"].extend(doc["warnings"])
                if not doc.get("requires_review"):
                    audit["document_index"]=classify(doc)
                send("Document Intelligence","A1",f"核對 {len(doc['pages'])} 頁，抽取 {len(doc['formulas'])} 個公式")
            if lab_developer.IDEA.search(q):
                require(not doc,"請分開提交 PDF 和研究構想。")
                q=lab_developer.propose(q,audit,send,cloud)
            if re.search(r"跨市場比較|跨市场比较|跨市場比较|跨市比較|cross[- ]market comparison",q,re.I):
                from . import lab_cross
                require(not doc,"跨市場比較請在文字中指定同一個公式。")
                spec,request,rules=lab_cross.parse(q)
            else:
                spec,request,rules=lab_request.parse(q,doc)
                if spec["kind"] not in ("options","futures"):
                    spec["interval"]=request["interval"]
            audit.update(design=spec,rules=rules,request=request)
            if cloud and (rules["iterate"] or doc or re.search(lab_expert.REVIEW,q,re.I)):
                send("A1","Quant Developer","核對因子設計與時間方向 · "+cloud.model)
                decision=audit["design_review"]=lab_expert.design(cloud,spec,rules,doc)
                require(decision["decision"]=="consistent","雲端對公式、證據或時序有疑問，未執行回測。")
            costs()
            if stage=="a1":
                note=f"已核對 {len(spec['symbols'])} 個標的，資料頻率 {request['interval']}。"
                if audit.get("cloud",{}).get("calls"):
                    note+="雲端模型 "+cloud.model+"。"
                elif rules["iterate"] and not cloud:
                    note+="本題僅執行明確規則的參數比較，未啟用模型研判。"
                if rules.get("formula") and rules.get("count"):
                    note+=f"因子為 {rules['formula']}，最多 {rules['count']} 版。"
                send("A1","A3",note)
                return dict(type="lab_mandate",status="ready",mandate=audit,revision_id=digest(audit),
                            summary=note,markdown="**研究設計**　"+note,execution_authorized=False)
        files=_attachments(store,job["conversation_id"],opts.get("lab_files",[]))
        # Preview and older handoff records may carry only a revision, not a queue id.
        registry_id = str(job.get("id") or digest([job["conversation_id"],job["as_of"],spec,request]))
        send("A1","Data Engineer","核對 "+str(len(spec["symbols"]))+" 個標的、交易日與資料可用時間")
        if spec["kind"]=="cross":
            from . import lab_cross
            result=lab_cross.run(spec,request,rules,job["as_of"],audit,files=files,registry=(root,registry_id))
            send("A3","Risk","按各自的日曆與幣別分開覆核兩個市場")
            return dict(result,lab=audit,revision_id=digest(result),status="completed",execution_authorized=False)
        bars=_history(spec,request,files,job["as_of"],audit)
        if spec["kind"] not in ("options","futures") and not (spec["kind"]=="targets" and rules.get("iterate")):
            from .continuous import samples
            days = [v["date"][:10] for series in bars.values() for v in series]
            if days:
                samples.lab(root,"single-"+registry_id,spec["symbols"],{"lab_explored":(min(days),max(days))})
        dataset=audit["dataset"]["dataset_id"]
        send("Data Engineer","A3","已固定資料版本 "+dataset[:12])
        if spec["kind"]=="targets":
            send("A3","Quant Developer","生成受限 Python 函式並測試時序一致性")
            if rules["iterate"]:
                ledger=lab_loop.Ledger(root,registry_id)
                result=lab_loop.study(spec,bars,rules,dataset,ledger,send,audit,cloud)
            else:
                result=lab_loop.single(spec,bars,rules,audit)
        elif spec["kind"] in ("options","futures"):
            result=lab_derivatives.run(spec,bars)
        else:
            result=lab_portfolio.run(spec,bars)
        costs()
        result["metrics"].update(lab_loop.stats(result))
        if "developer" in audit and not audit.get("trials"):
            audit["developer"].update(prefix_test=True)
        send("A3","Risk","提交淨值、成交、版本指紋及限制以獨立覆核")
        report=dict(result,type="lab_report",engine=result["type"],lab=audit,status="completed",
                    markdown=result["markdown"]+"\n\n"+_describe(spec,rules,audit),execution_authorized=False)
        report["revision_id"]=digest(report)
        return report
    except (ValueError,OSError) as exc:
        try:
            costs()
        except (ValueError,OSError):
            audit["warnings"].append("費用收據未能讀取，請查看預算帳本。")
        message="**研究暫停，未產生可用回測**\n\n"+str(exc)
        if doc:
            message+="\n\n"+doc["markdown"]
        send(stage.upper(),"A5","保留失敗原因與可重試的條件")
        return dict(type="historical_data_gap",status="incomplete",summary="研究需要補充條件或資料",
                    markdown=message,lab=audit,execution_authorized=False)


def review(report):
    if report["type"]=="lab_cross":
        legs=[review(dict(leg,lab=dict(warnings=leg.get("warnings",[])),revision_id=digest(leg)))
              for leg in report["legs"]]
        issues=[x for v in legs for x in v["checks"]]
        return dict(type="lab_review",source_revision=report["revision_id"],checks=issues,legs=legs,
                    summary="跨市場分帳覆核",execution_authorized=False,
                    markdown="\n\n".join("**"+row["spec"]["symbols"][0]+"**\n\n"+v["markdown"]
                                            for row,v in zip(report["legs"],legs)))
    m=report["metrics"]
    peak=m["initial_cash"]
    worst=0.
    checks=[]
    previous=None
    for row in report["nav"]:
        value=row["nav"]
        if not math.isfinite(value) or (previous and row["date"]<=previous):
            checks.append("淨值或時間順序異常")
            break
        previous=row["date"]
        peak=max(peak,value)
        worst=max(worst,(1-value/peak)*100)
    if not math.isclose(m["max_drawdown_pct"],worst,abs_tol=1e-5):
        checks.append("重算回撤不符")
    if (not math.isclose(report["nav"][-1]["nav"],m["ending_nav"],abs_tol=1e-5)
            or not math.isclose(100*(m["ending_nav"]/m["initial_cash"]-1),m["return_pct"],abs_tol=1e-5)
            or len(report["fills"])!=m["trade_count"]):
        checks.append("淨值、回報或成交筆數不符")
    a=report["lab"]
    if a.get("lock"):
        lock=a["lock"]
        frozen=lock["frozen"]
        if (digest(frozen)!=lock["signature"] or digest(a["trials"])!=frozen["trial_digest"]
                or frozen.get("challenge")!=a.get("challenge")
                or report["nav"][0]["date"][:10]<lock["start"] or a["selected"]!=frozen["selected"]
                or a["dataset"]["dataset_id"]!=frozen["dataset_id"]
                or a["developer"]["formula"]!=lab_loop.lab_formula.normalize(frozen["formula"])):
            checks.append("鎖定版本、候選表或測試期不符")
    flags=list(a["warnings"])
    if m["trade_count"]<5:
        flags.append("成交不足 5 筆，證據有限。")
    if m["return_pct"]<0:
        flags.append("扣成本後虧損。")
    if worst>=report["spec"].get("max_drawdown_pct",100)-1e-7:
        flags.append("觸及設定回撤上限。")
    verdict="需查錯" if checks else "需複核" if flags else "計算一致"
    text=f"**Risk → A5　{verdict}**\n\n重算最大回撤 {worst:.2f}%，核對 {len(report['fills'])} 筆成交。"
    return dict(type="lab_review",summary=verdict,checks=checks,flags=flags,drawdown_pct=worst,
                source_revision=report["revision_id"],execution_authorized=False,
                markdown="\n\n".join([text,*checks,*flags,"只供歷史研究，未建立或啟動交易指令。"]))
