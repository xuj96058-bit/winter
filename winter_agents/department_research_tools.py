"""Local assistant tools for dated research evidence, event windows and weekly publications."""
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from itertools import combinations
import re
import sqlite3
import unicodedata
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from . import a1
from .equity import _cutoff
from .output_language import source_quote, wording

_PATTERNS = {
    "link_hypothesis": r"(?:連[結接]|鏈接|链接|關聯|关联|link|attach).{0,150}(?:假[設设]|研究卡|hypothesis|backtest|回[測测])|(?:假[設设]|研究卡|hypothesis).{0,90}(?:連到|連結|連接|關聯|关联|link).{0,100}(?:回[測测]|backtest|BR-|FL-|XF-|VWF-)",
    "audit_observation": r"(?:更新|登[錄录]|[補补][上充錄录]|填[入寫写]|記[錄录]|record|update|add).{0,80}(?:抽查|核對值|audit[- ]|source observation)|(?:抽查|audit-[a-f0-9]{64}).{0,48}(?:新增|補[充錄]|填入|更新|add observation)",
    "weekly_schedule": r"(?:週報|周报|weekly report).{0,12}(?:排程|排期|定時|定时|schedule|開關|开关)|(?:排程|schedule).{0,14}(?:週報|周报|weekly report)",
    "weekly_edition": r"(?:生成|建立|產生|撰寫|做|寫|生成|撰写|写|generate|create|write|prepare).{0,26}(?:週報|周報|周报|weekly (?:market )?report)",
    "event_timeline": r"多(?:條|条|宗|則|则)?(?:消息|新聞|新闻|事件)|事件(?:沿革|時間線|时间线)|event timeline|multi[- ](?:event|source) (?:timeline|evidence)",
    "event_window": r"事件(?:窗口|視窗|研究|窗)|公告(?:窗口|視窗)|event (?:study|window)|abnormal returns?",
    "numeric_review": r"(?:核對|核对|複核|复核|抽查|比對|比对|核實|核实|驗證).{0,60}(?:數字|数字|數值|数值)|(?:數字|数字|數值|数值).{0,20}(?:抽查|核對|核对|複核|复核)|(?:audit|verify|check).{0,60}(?:figures|numbers|numerical claims)|numeric(?:al)? (?:audit|review)",
    "document_comparison": r"跨(?:文件|文[檔档])|cross[- ]document|(?:比[較较對对]|對照|对照|compare).{0,20}(?:附件|文件|文[檔档]|研報|研报|documents?|attachments?|reports?)|(?:附件|文件|文[檔档]|documents?|attachments?).{0,16}(?:差異|差异|異同|異處|矛盾|一致|differences|compare)",
    "document_summary": r"(?:總結|总结|摘要|概括|整理|summari[sz]e).{0,20}(?:附件|文件|文[檔档]|[報报]告|PDF|這份|这份|this file|documents?|attachments?)|(?:附件|文件|文[檔档]|documents?|attachments?|PDF).{0,16}(?:重點|重点|摘要|總結|总结|summary)",
    "hypothesis_card": r"(?:建立|草擬|提出|新增|起草|擬定|拟定|建立|创建|寫|写|設計|设计).{0,15}(?:假[設设]|研究卡)|研究假[設设]卡|create.{0,14}(?:hypothesis|research card)|(?:draft|formulate) (?:a |an? )?(?:hypothesis|research card)",
}
ACTIONS = frozenset(_PATTERNS)
_SOURCE_ACTIONS = {"document_summary", "numeric_review", "document_comparison", "event_timeline"}
_STAMP = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})"
_URL = r"https://[A-Za-z0-9/.?=&%_~+#:-]+"
_METRICS = {
    "revenue": r"(?<!\w)(?:revenue|net sales|sales)(?!\w)|營收|營業收入|营业收入|收入",
    "net_income": r"\bnet (?:income|profit)\b|淨利潤|淨利|净利润",
    "eps": r"\bEPS\b|每股(?:盈[利餘余]|收益)",
    "margin": r"\b(?:gross|operating) margin\b|毛利率|營業利潤率|营业利润率",
    "return": r"\b(?:total return|return)\b|回報率|報酬率|收益率",
}
_PERIOD = r"\b(?:FY\s*)?20\d{2}(?:[\s-]*(?:Q[1-4]|H[12])|\s*年)?\b|\bQ[1-4](?:\s+20\d{2})?\b|20\d{2}年(?:第?[一二三四1-4]季)?"
_VALUE = re.compile(r"(?P<currency>HK\$|US\$|USD|HKD|CNY|RMB|[$€£])?\s*(?P<number>[+-]?\d[\d,]*(?:\.\d+)?)\s*(?P<unit>%|％|bps?\b|basis points?|million\b|billion\b|bn\b|mn\b|百萬|百万|億元|亿元|億|亿|元|美元)?", re.I)


def wants_editorial_week(question):
    text = unicodedata.normalize("NFKC", question)
    return (bool(re.search(_PATTERNS["weekly_edition"], text, re.I))
            and bool(re.search(r"AI|分析[師师]|深度|editorial|analyst[- ]written", text, re.I))
            and not re.search(_PATTERNS["weekly_schedule"], text, re.I)
            and not re.search(r"下[單单]|place an order|如何|how to", text, re.I))


def editorial_week_options(question, options, *, as_of):
    """Use the existing A1 writer and the job's shared reservation for explicit AI editions."""
    if (not options.get("autonomous_research") or options.get("report_id")
            or options.get("research_mode") not in (None, "weekly_research") or not wants_editorial_week(question)):
        return options
    from early_winter.weekly_archive import closed_friday
    cutoff = _cutoff(as_of) if as_of else datetime.now(timezone.utc)
    dates = set(re.findall(r"(?<!\d)\d{4}-\d\d-\d\d(?!\d)", question))
    if options.get("week_end"):
        dates.add(options["week_end"])
    if len(dates)>1:
        raise ValueError("請指定一個週五截稿日。 / Supply one week-ending Friday.")
    target = date.fromisoformat(dates.pop()) if dates else closed_friday(cutoff)
    if target.weekday()!=4 or target>closed_friday(cutoff):
        raise ValueError("請選已截稿的週五。 / Select a completed week-ending Friday.")
    from . import research_budget
    return dict(options, week_end=target.isoformat(), research_mode="weekly_research",
                allow_paid=research_budget.is_paid_allowed(options), collect_weekly_baseline=as_of is None)


def dispatch(question, *, options):
    if not options.get("autonomous_research") or options.get("report_id"):
        return None
    if options.get("research_mode")=="weekly_research" and wants_editorial_week(question):
        return None
    text = unicodedata.normalize("NFKC", question)
    if re.search(r"什[麼么麽]是|what is|how (?:do|to)|如何(?:設定|建立|生成)|下[單单]|place an order", text, re.I):
        return None
    for action, pattern in _PATTERNS.items():
        if re.search(pattern, text, re.I):
            if action in ("link_hypothesis","audit_observation") and re.search(
                    r"不要|不必|暫不|暂不|別(?:把|將|連|補)|是否已|有沒有|有没有|哪些|查看|查詢|查找|"
                    r"\b(?:do not|don't|already|which|show|find|list|is .+ linked)\b",text,re.I):
                return None
            return {"action":action, "department":"research"}
    return None


def _document(ref):
    return ref.get("file_id") or ref.get("source_id") or ref.get("doc_id") or ref.get("report_id") or ref.get("url") or ref["id"]


def _different(refs):
    distinct = {}
    for ref in refs:
        distinct.setdefault(_document(ref), ref)
    return list(distinct.values())


def _figures(ref):
    """Pair an adjacent value with its named measure. Preserve units, period and quote for review."""
    for line in re.split(r"(?<=[。！？;；])|\n|(?<=[a-zA-Z0-9%])\.\s+", ref["excerpt"]):
        for metric, pattern in _METRICS.items():
            for name in re.finditer(pattern, line, re.I):
                clause = line[name.end():name.end()+55]
                value = _VALUE.search(clause)
                if value is None or re.search(r"[,，;；:：]?\s*(?:and|而|及).{0,18}$", clause[:value.start()], re.I):
                    continue
                if re.match(r"20\d\d(?:年|\b)", value["number"].strip()) and not value["unit"] and not value["currency"]:
                    continue
                period = re.search(_PERIOD, line, re.I)
                yield dict(source=ref["id"], metric=metric, label=name[0], value=value["number"].replace(",",""),
                           unit=(value["currency"] or "")+(value["unit"] or ""),
                           period=period[0] if period else "", quote=line.strip()[:300])


def _comparison(a, b):
    from .vibe_source_review import _directions, _WIRES
    left, right = a["excerpt"], b["excerpt"]
    same_url = a.get("url") and a["url"] == b.get("url")
    pa, pb = (urlsplit(s.get("url") or "").hostname or "" for s in (a,b))
    if a["version"] == b["version"] or same_url or left == right:
        relation = "same_source_or_text"
    elif any(w in left.casefold() and w in right.casefold() for w in _WIRES):
        relation = "shared_attribution"
    elif pa and pa == pb:
        relation = "same_publisher"
    else:
        relation = "independence_unverified"
    disagreements = []
    for metric in ("profit","revenue","guidance"):
        la, lb = _directions(left,metric), _directions(right,metric)
        if len(la) == len(lb) == 1 and la != lb:
            disagreements.append(metric)
    return dict(left=a["id"], right=b["id"], source_relationship=relation, opposite_direction_candidates=disagreements)


def project(artifact, visible_references):
    """Compute source-sensitive details again at display time, after rechecking rights."""
    action = artifact.get("source_analysis")
    if action not in _SOURCE_ACTIONS:
        return artifact
    t = wording(artifact.get("output_language"))
    desired = artifact.get("evidence_ids") or []
    lookup = {ref["id"]:ref for ref in visible_references if ref.get("excerpt")}
    refs = [lookup[key] for key in desired if key in lookup]
    enough = len(_different(refs)) >= (2 if action in ("document_comparison","event_timeline") else 1)
    if not enough:
        message = t("目前可讀的來源不足，無法完成本項核對。", "Too few readable sources are available for this review.")
        return dict(artifact, status="incomplete", summary=message, markdown=message, detail={}, evidence=[])
    details, lines = {}, []
    if action == "numeric_review":
        figures = [f for ref in refs for f in _figures(ref)][:24]
        seen = {r["id"]:_document(r) for r in refs}
        pairs = []
        for a,b in combinations(figures,2):
            if seen[a["source"]] == seen[b["source"]] or a["label"].casefold() != b["label"].casefold():
                continue
            if not a["unit"] or not a["period"] or (a["period"].casefold(),a["unit"].casefold()) != (b["period"].casefold(),b["unit"].casefold()):
                continue
            pairs.append(dict(left=a["source"],right=b["source"],metric=a["metric"],unit=a["unit"],period=a["period"],
                              values=[a["value"],b["value"]],same_value=float(a["value"])==float(b["value"])))
        details = dict(figures=figures, candidate_pairs=pairs)
        summary = t("擷取數字", "Figures extracted") + f" · {len(figures)} · " + t("指標、單位與期間可比的候選組", "Candidate pairs with matching metric, unit and period") + f" · {len(pairs)}"
        lines = [source_quote(f["quote"])+"  \n"+source_quote(lookup[f["source"]]["title"]) for f in figures[:8]]
        lines.append(t("仍須確認公司、計量口徑及原始出處。", "Issuer, measurement basis and the original publication require confirmation."))
    elif action == "document_comparison":
        pairs = [_comparison(a,b) for a,b in combinations(_different(refs)[:4],2)]
        suspected = sum(bool(pair["opposite_direction_candidates"]) for pair in pairs)
        summary = t("已比對來源組合", "Source pairs compared") + f" · {len(pairs)} · " + t("有方向分歧待核", "Possible directional differences") + f" · {suspected}"
        details = dict(comparisons=pairs)
        lines = [source_quote(lookup[p["left"]]["title"])+" / "+source_quote(lookup[p["right"]]["title"])+" · "+p["source_relationship"]+
                 (" · "+", ".join(p["opposite_direction_candidates"]) if p["opposite_direction_candidates"] else "") for p in pairs]
    elif action == "event_timeline":
        timeline = [dict(source=r["id"],date=r["date"],title=r["title"],excerpt=r["excerpt"]) for r in sorted(refs,key=lambda s:s["date"])]
        details = dict(timeline=timeline)
        summary = t("按發布時間整理的消息", "Reports ordered by publication time") + f" · {len(timeline)}"
        lines = [row["date"]+" · "+source_quote(row["title"])+"\n\n"+source_quote(row["excerpt"]) for row in timeline]
    else:
        summary = t("文件重點摘錄", "Key document excerpts") + f" · {len(_different(refs))}"
        details = dict(passages=[dict(source=r["id"],locator=r["locator"],excerpt=r["excerpt"]) for r in refs])
        lines = [source_quote(r["title"])+" · "+source_quote(r["locator"])+"\n\n"+source_quote(r["excerpt"]) for r in refs]
    return dict(artifact, summary=summary, markdown="\n\n".join([summary,*lines]), detail=details,
                status="incomplete" if action=="numeric_review" and not details["candidate_pairs"] else "completed",
                evidence=[dict(ref,usage="cited") for ref in refs])


def _receipt(title, locator, version, url=None):
    from early_winter_news.research_store import _safe_url
    ref = dict(id=version, title=title, origin="department_calculation", locator=locator, version=version,
               department="research", usage="cited")
    if url:
        ref["url"] = _safe_url(url)
    return ref


def _week(action, text, job, t):
    from early_winter.weekly_archive import closed_friday
    from early_winter import weekly_workflow as weekly
    if action == "weekly_schedule":
        basic, ai, cap = False, False, 0.8
        if a1.WEEKLY_DB.is_file():
            with closing(sqlite3.connect(a1.WEEKLY_DB.resolve().as_uri()+"?mode=ro",uri=True)) as db:
                db.execute("BEGIN")
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "weekly_schedule" in tables:
                    row = db.execute("SELECT enabled FROM weekly_schedule WHERE id=1").fetchone()
                    basic = bool(row and row[0])
                if "weekly_ai_settings" in tables:
                    row = db.execute("SELECT enabled,max_usd FROM weekly_ai_settings WHERE id=1").fetchone()
                    if row:
                        ai, cap = bool(row[0]), row[1]
        value = dict(data_weekly=basic, ai_weekly=ai, ai_weekly_budget_usd=cap)
        label = lambda on: t("開啟", "enabled") if on else t("關閉", "disabled")
        summary = t("數據週報", "Data weekly")+" "+label(basic)+" · AI "+label(ai)+f" · USD {cap:.2f}"
        return summary,value,[_receipt("Winter "+t("週報排程設定","weekly schedule settings"),"weekly_schedule / weekly_ai_settings",a1._digest(value))]
    stamp = _cutoff(job["as_of"])
    dates = re.findall(r"(?<!\d)\d{4}-\d\d-\d\d(?!\d)",text)
    if len(set(dates))>1:
        raise ValueError(t("請指定一個週五截稿日。", "Supply one week-ending Friday."))
    requested = date.fromisoformat(dates[0]) if dates else closed_friday(stamp)
    if requested.weekday()!=4 or requested>closed_friday(stamp):
        raise ValueError(t("請選截至本題日期已截稿的週五。", "Select a Friday already closed by the task cutoff."))
    historical = job.get("routing",{}).get("historical_cutoff") or stamp.date()<datetime.now(timezone.utc).date()
    if historical:
        saved = next((x for x in a1.list_editions(job["as_of"]) if x["week_end"]==requested.isoformat()),None)
        if not saved:
            raise ValueError(t("這個截止時間沒有已保存的同期週報版本。", "No edition for that week was available by the cutoff."))
        report = a1._report(saved["id"])
    else:
        report = weekly.generate_week(requested.isoformat(),db_path=a1.WEEKLY_DB,
                                     news_db=a1.ENGINE/"modules/news/data/news.sqlite3",
                                     output_language=job["options"].get("output_language","zh-Hant"))
    summary = report["title"]+" · "+report["week_end"]
    detail = dict(report_id=report["id"],week_end=report["week_end"],created_at=report["created_at"],
                  sections=[{k:r[k] for k in ("heading","analysis","evidence_ids") if k in r} for r in a1._sections(report)],
                  gaps=report.get("packet",{}).get("gaps",[]))
    refs = [_receipt(report["title"],report["id"],report["id"])]
    for s in report.get("evidence",[]):
        url = s.get("source_url") or s.get("url")
        if url and isinstance(url,str) and url.startswith("https://"):
            refs.append(_receipt(s.get("title") or s.get("symbol") or s["id"],s["id"],a1._digest(s),url))
    return summary,detail,refs


def _event(text, job, t):
    from . import vibe_research_hub as hub
    from .department_tools import _json_inputs
    from early_winter_news.research_store import _safe_url
    params = _json_inputs(text)
    if not params:
        symbols = [s for s in dict.fromkeys(re.findall(r"(?<![a-zA-Z])[A-Z]{1,7}(?![a-zA-Z])",re.sub(_URL," ",text))) if s in hub.event_symbols()]
        if len(symbols) != 2:
            raise ValueError(t("請給標的與不同的板塊基準，例如 HON 相對 XLI。", "Specify the asset and a distinct sector benchmark, e.g. HON versus XLI."))
        stamp, link = re.search(_STAMP,text), re.search(_URL,text)
        if stamp and link:
            params=dict(title=text.split("https://")[0].strip()[:230],published_at=stamp[0],source=link[0],asset=symbols[0],benchmark=symbols[1])
        else:
            events = [s for s in job.get("department_input_references",[]) if s.get("origin")=="article_store" and
                      s.get("publication_precision") in ("second","minute","datetime","timestamp") and s.get("url") and
                      re.fullmatch(_STAMP,s.get("date","")) and (not link or s["url"]==link[0]) and (not stamp or s["date"]==stamp[0])]
            if len(events)!=1:
                raise ValueError(t("請提供要研究的公告網址及含時區的公布時間。", "Supply the announcement URL and a publication timestamp with timezone."))
            event=events[0]
            params=dict(title=event["title"],published_at=event["date"],source=event["url"],asset=symbols[0],benchmark=symbols[1])
    params={key:params[key] for key in ("title","published_at","source","asset","benchmark")}
    stamp = datetime.fromisoformat(params["published_at"].replace("Z","+00:00"))
    cutoff = _cutoff(job["as_of"])
    if stamp.tzinfo is None or stamp>cutoff:
        raise ValueError(t("公布時間必須在截止時間前並列明時區。", "A time-zoned publication timestamp preceding the cutoff is required."))
    ny = cutoff.astimezone(ZoneInfo("America/New_York"))
    last_close = ny.date() if ny.hour>=16 else ny.date()-timedelta(days=1)
    params["source"] = _safe_url(hub._url(params["source"]))
    item = hub.study_event(**params,cutoff=last_close.isoformat())
    summary = f"{item['asset']} / {item['benchmark']} · {item['first_session']} · CAR[0,+2] {item['car_pct']:+.2f}%"
    refs = [_receipt(item["title"],item["published_at"],item["id"],item["url"]),
            _receipt(item["asset"],"adjusted close",item["asset_sha256"]),_receipt(item["benchmark"],"adjusted close",item["benchmark_sha256"])]
    detail = {k:item[k] for k in ("id","published_at","sessions","first_session","asset","benchmark","estimation_sessions","car_pct","abnormal_pct","return_basis")}
    detail["limitation"]=t("窗口包括首個交易日公告前的價格變化，調整後收市價亦受同期公司行動影響。", "The anchor session includes pre-announcement price moves. Corporate actions can affect adjusted closes.")
    return summary,detail,refs


def _hypothesis(text, t):
    from .department_tools import _json_inputs
    params = _json_inputs(text)
    claim = params.get("thesis") or re.sub(_PATTERNS["hypothesis_card"],"",text,count=1,flags=re.I).strip(":：,，。 ")
    if not isinstance(claim,str) or len(claim)<3:
        raise ValueError(t("請說明要研究的看法或標的。", "Give a claim or research subject for the card."))
    title = params.get("title") or claim[:100]
    card = dict(title=title,thesis=claim,status="exploring",
                universe=params.get("universe") or t("待依題目選取可比樣本。","Select comparable observations for the subject."),
                signal=params.get("signal") or t("列出支持主張的可觀測訊號，記錄公布日及事前門檻。","Define an observable signal, its release date and an ex-ante threshold."),
                invalidation=params.get("rule") or t("以預先確定的樣本外期間核對預測；若結果與主張方向相反，記為反證。","Test the prediction in a prespecified holdout period. An outcome opposite to the claim counts as counterevidence."))
    return t("待驗研究假設","Research hypothesis to test")+" · "+title,card,[]


def run(tool_request, job, progress):
    action=tool_request["action"]
    language=job.get("options",{}).get("output_language","zh-Hant")
    t=wording(language)
    fields=dict(type="department_analysis",tool=action,department="research",as_of=job["as_of"],output_language=language)
    progress("department_research",t("正在核對本題可用資料。","Reviewing sources available to this task."))
    try:
        text=unicodedata.normalize("NFKC",job["question"])
        if action in _SOURCE_ACTIONS:
            refs=[s for s in job.get("department_input_references",[]) if s.get("excerpt")]
            if action=="event_timeline":
                refs=[s for s in refs if s.get("origin") in ("article_store","research_archive","official_pdf") and s.get("date")]
            elif action=="document_summary" and any(s.get("origin")=="task_document" for s in refs):
                refs=[s for s in refs if s["origin"]=="task_document"]
            if len(_different(refs))<(2 if action in ("document_comparison","event_timeline") else 1):
                raise ValueError(t("這個題目缺少可定位的相關來源。", "Insufficient attributable sources match this subject."))
            ids=[s["id"] for s in refs]
            digest=a1._digest([action,ids])
            message=t("已選取可供核對的引文，請展開成果查看。", "The result contains the selected passages for review.")
            return dict(fields,id="RT-"+digest,revision_id=digest,status="completed",summary=message,markdown=message,
                        source_analysis=action,evidence_ids=ids,evidence=[])
        if action in ("weekly_edition","weekly_schedule"):
            summary, detail, refs=_week(action,text,job,t)
        elif action=="event_window":
            summary,detail,refs=_event(text,job,t)
        elif action=="hypothesis_card":
            summary,detail,refs=_hypothesis(text,t)
        elif action in ("link_hypothesis","audit_observation"):
            from . import research_record_changes
            summary,detail=research_record_changes.apply(action,text,job,t)
            refs=[]
        else:
            raise ValueError("Unknown research tool")
    except (ValueError,KeyError,TypeError,OSError,RuntimeError,sqlite3.Error) as exc:
        summary=t("仍缺少資料或條件。","Additional inputs or source data are needed.")+" "+str(exc)[:450]
        return dict(fields,status="incomplete",summary=summary,markdown=summary,evidence=[])
    digest=a1._digest([action,detail])
    return dict(fields,id="RT-"+digest,revision_id=digest,status="completed",summary=summary,markdown=summary,
                detail=detail,evidence=refs,department_references=refs,evidence_ids=[r["id"] for r in refs])

