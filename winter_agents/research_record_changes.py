"""Explicit changes to a named research card or an existing numerical audit."""
from contextlib import closing
from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
import sqlite3

from early_winter.department_access import blocked_dependencies
from early_winter_news.research_store import _safe_url

from . import a1, research_archives as archives, vibe_research_hub as hub
from .department_references import contains_blocked
from .equity import _cutoff

_BACKTEST = re.compile(r"(?<![A-Za-z0-9])(?:BR|FL|XF|VWF)-[a-f0-9]{64}(?![A-Za-z0-9])",re.I)
_AUDIT = re.compile(r"(?<![A-Za-z0-9])audit-[0-9a-f]+(?![A-Za-z0-9])",re.I)


def _quoted(text):
    match=re.search(r"「([^」]{1,200})」|《([^》]{1,200})》|“([^”]{1,200})”|\"([^\"\n]{1,200})\"",text)
    return next((s for s in match.groups() if s),None) if match else None


def _topic_cards(job):
    root=job.get("department_state_root")
    if not root or not job.get("conversation_id"):
        return []
    path=Path(root)/"winter_a5.sqlite3"
    if not path.is_file():
        return []
    cutoff=_cutoff(job["as_of"]).isoformat()
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        rows=db.execute("""SELECT j.id,j.result FROM jobs j WHERE j.conversation_id=? AND j.status='completed'
                       AND julianday(j.created_at)<=julianday(?) AND julianday(j.as_of)<=julianday(?)
                       AND json_extract(j.result,'$.a1.tool')='hypothesis_card'""",
                        (job["conversation_id"],cutoff,cutoff))
        return [dict(artifact=json.loads(row)["a1"],job_id=key) for key,row in rows]


def _unique(items,message):
    if len(items)!=1:
        raise ValueError(message)
    return next(iter(items))


def _link(text,params,job,t):
    from . import vibe_hypothesis_studies as studies
    ids={value.upper().split("-")[0]+"-"+value.split("-")[1].lower() for value in _BACKTEST.findall(text)}
    run=_unique(ids,t("請提供唯一且完整的已保存回測 ID（BR、FL、XF 或 VWF）。","Provide exactly one complete saved BR, FL, XF or VWF backtest ID."))
    selector=params.get("hypothesis") or _quoted(text)
    matches=[]
    blocked=blocked_dependencies(a1.PRIVATE/"knowledge.db",job.get("conversation_id"))
    check=lambda row: (row["key"]==selector or row["title"]==selector) if selector else (row["key"] in text or row["title"] in text)
    for card in hub.hypotheses():
        source=dict(key=card["hypothesis_id"],title=card["title"],kind="registry")
        if check(source) and not contains_blocked(card,blocked):
            matches.append(source)
    for row in _topic_cards(job):
        artifact=row["artifact"]
        source=dict(key=artifact["id"],title=artifact["detail"]["title"],kind="topic",job_id=row["job_id"])
        if check(source):
            matches.append(source)
    # Older sector/research cards can also be addressed by exact title or archive ID.
    if not matches and (selector or "case-" in text):
        for row in archives.list_archives(a1.INSTALL,cutoff=job["as_of"],conversation_id=job.get("conversation_id")):
            if row["id"].split("-",1)[0] not in ("case","sectorcase"):
                continue
            source=dict(key=row["id"],title=row["title"],kind="archive")
            if check(source):
                matches.append(source)
    card=_unique(matches,t("請提供唯一的研究卡完整名稱或 ID。","Specify the exact name or ID of one readable research card."))
    if card["kind"]=="registry":
        # change_hypothesis verifies the exact native backtest and atomically appends old/new revisions.
        updated=hub.change_hypothesis("link",key=card["key"],backtest=run,
                                      link_allowed=lambda before,record:not contains_blocked([before,record],blocked))
    else:
        # Conversation and legacy immutable cards keep the new link as an artifact on this task.
        verified=studies.linked(run)
        if contains_blocked(verified,blocked):
            raise ValueError("本題無權引用所選版本。 / The selected version is restricted.")
    detail=dict(hypothesis_id=card["key"],card_kind=card["kind"],backtest_id=run,link="winter:"+run)
    if card.get("job_id"):
        detail["card_job_id"]=card["job_id"]
    if card["kind"]=="registry":
        detail["hypothesis_version_sha256"]=a1._digest(updated)
    return t("已將指定回測連到研究卡。","Linked the specified saved backtest to the research card."),detail


def _observation(text,params,prior,job,t):
    checks=prior["checks"]
    point=params.get("point")
    if point is None:
        m=re.search(r"(?:抽查點|核對點|數據點|数据点|point|#)\s*[#：:]?\s*(\d+)",text,re.I)
        point=m[1] if m else None
    possible=[row for row in checks if str(row["id"])==str(point) or (point is not None and row.get("label")==point)]
    selected=_unique(possible,t("請標明抽查點 ID。","Specify the sampled point ID."))
    point=selected["id"]
    if "unit" in params and str(params["unit"]).casefold()!=str(selected.get("unit","")).casefold():
        raise ValueError(t("來源數值的單位與這個抽查點不同。","The supplied unit differs from the sampled point."))
    old={}
    for row in checks:
        if "fetched_value" in row:
            old[row["id"]]={}
            for suffix in ("","2"):
                if "fetched_value"+suffix in row:
                    old[row["id"]].update({"value"+suffix:row["fetched_value"+suffix],"url"+suffix:row["fetched_source"+suffix],
                                           "date"+suffix:row["reference_date"+suffix]})
    url=params.get("url")
    if not url:
        urls=re.findall(r"https://[^\s,，。；;<>\"']+",text)
        url=_unique(urls,t("請提供單一 HTTPS 原始出處。","Supply one original HTTPS source URL."))
    url=hub._url(url)
    if _safe_url(url)!=url:
        raise ValueError(t("請提供不含憑證或片段的 HTTPS 原始網址。","Supply the original HTTPS URL without credentials or fragments."))
    stamp=params.get("date")
    if not stamp:
        dates=set(re.findall(r"\d{4}-\d\d-\d\d",text.replace(url,"")))
        stamp=_unique(dates,t("請提供這個數值的來源日期 YYYY-MM-DD。","Supply the source observation date, YYYY-MM-DD."))
    if date.fromisoformat(stamp)>_cutoff(job["as_of"]).date():
        raise ValueError(t("來源日期晚於本題截止日。","The source date exceeds this task's cutoff."))
    value=params.get("value")
    if value is None:
        number=re.search(r"(?:數值|數字|数值|数字|來源值|來源數值|source value|value)\s*[:：=]?\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)",text,re.I)
        if not number:
            raise ValueError(t("請提供已核對單位的來源數值。","Supply the source value in the sampled point's units."))
        value=number[1].replace(",","")
    if type(value) is bool:
        raise ValueError("Invalid numeric value")
    suffix="2" if params.get("slot")==2 or re.search(r"第二(?:個|組|筆)?來源|second source",text,re.I) else ""
    current=old.setdefault(point,{})
    if suffix and "value" not in current:
        raise ValueError("先登錄第一來源。 / Record the primary observation first.")
    current.update({"url"+suffix:url,"value"+suffix:float(value),"date"+suffix:stamp})
    return old,dict(point=point,slot=2 if suffix else 1,input_method="user_supplied",url=url,date=stamp,
                    value=float(value),sample_unit=selected.get("unit",""))


def _audit(text,params,job,t):
    explicit=params.get("audit_id")
    options=set(_AUDIT.findall(text))
    if explicit:
        options.add(explicit)
    if not options and job["options"].get("continue_archive_id","").startswith("audit-"):
        options.add(job["options"]["continue_archive_id"])
    key=_unique(options,t("請指定要修訂的抽查版本 ID。","Specify exactly one saved audit version."))
    if len(key)!=len("audit-")+64:
        try:
            key=bytes.fromhex(key.removeprefix("audit-")).decode("ascii")
        except (ValueError,UnicodeDecodeError):
            raise ValueError("Invalid audit version") from None
    if not re.fullmatch("audit-[a-f0-9]{64}",key):
        raise ValueError("Invalid audit version")
    pinned=archives._identifier("audit",key,key)
    available=archives.read_archive(a1.INSTALL,pinned,cutoff=job["as_of"],conversation_id=job.get("conversation_id"))
    if not available:
        raise ValueError(t("此截止時間找不到本題可讀的抽查版本。","This audit version is unavailable to this task at its cutoff."))
    prior=_unique([row for row in hub.records("audit") if row["id"]==key],"Audit changed")
    observations,entry=_observation(text,params,prior,job,t)
    updated=hub.audit(prior["packet"],observations,parent_id=key,observation_entry=entry)
    return t("已保存本人提供數值的新抽查版本。","Saved a new audit revision using the user-supplied observation."),dict(
        previous_audit=key,audit_id=updated["id"],archive_id=archives._identifier("audit",updated["id"],updated["id"]),
        observation=entry,status=updated["status"],checked=updated["checked"],sampled=updated["sampled"])


def apply(action,text,job,t):
    from .department_tools import _json_inputs
    if _cutoff(job["as_of"]).astimezone(timezone.utc).date()<datetime.now(timezone.utc).date():
        raise ValueError(t("版本修訂需要使用目前的研究截止時間。","Use a current task cutoff to append a new revision."))
    params=_json_inputs(text)
    return (_audit if action=="audit_observation" else _link)(text,params,job,t)

