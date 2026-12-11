"""Chinese/English assistant access to free local Vibe news briefs."""
import re
import unicodedata

from .output_language import wording


_TOPIC = re.compile(r"(?:新聞|新闻|市場|市场|晨間|晨间|每日研究)(?:研究)?(?:簡報|简报|快報|快报|早報|早报)|(?:vibe|daily|news|morning)\s+(?:news\s+)?brief")
_NEW = re.compile(r"生成|產生|产生|整理|製作|制作|建立|撰寫|写一|寫一|做一|generate|create|prepare|compile")
_ORDERS = re.compile(r"下[單单]|買入|买入|賣出|卖出|order|trade|authorize|啟用交易|启用交易")
_IDS = re.compile(r"vn-[0-9a-f]{8,64}(?![0-9a-f])")


def dispatch(question, route, options):
    if route not in ("auto","news","chat") or options.get("confirm_draft_id"):
        return None
    s=unicodedata.normalize("NFKC",question).casefold()
    if (_TOPIC.search(s) or _IDS.search(s)) and not _ORDERS.search(s):
        return dict(source="rule",intent="scenario_lookup",vibe_daily_news=True)
    return None


def reply(question,language,as_of=None):
    from . import vibe_daily as daily
    t=wording(language)
    s=unicodedata.normalize("NFKC",question).casefold()
    dates=set(re.findall(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",s))
    refs=set(_IDS.findall(s))
    if len(dates)>1 or len(refs)>1 or (as_of and dates and as_of not in dates):
        return t("請指定一日或一筆 VN 簡報。","Choose a single date or VN record.")
    day=next(iter(dates),as_of)
    try:
        if _NEW.search(s) and not refs:
            if re.search(r"回顧|回顾|retrospective|雲端|云端|cloud|私人|private",s):
                return t("助手只產生按當時可知資料的本機簡報。事後回顧請在新聞收集部另選。","The assistant creates local point-in-time briefs. Select retrospective review explicitly in News collection.")
            from . import vibe_local_model
            use_model=vibe_local_model.status()["available"]
            report=daily.run(day,use_model=use_model) if day else daily.run_now(use_model=use_model)
        else:
            prefix=next(iter(refs),"")
            if day is None and re.search(r"今[日天]|today",s):
                day=daily._now().astimezone(daily.HK).date().isoformat()
            if len(prefix)==67:
                report=daily.load("VN-"+prefix[3:])
                if day and report["day"]!=day:
                    return t("簡報日期和指定日期不符。","The report does not match the specified date.")
            else:
                rows=[r for r in daily.history(limit=200) if r["id"].lower().startswith(prefix)
                      and (not day or r["day"]==day) and (prefix or r["mode"]=="point_in_time")]
                if not rows or (prefix and len(rows)!=1):
                    return t("找不到符合的已存簡報。你可以說「產生新聞快報」，或到新聞收集部選日期。","No matching saved brief. Say “Generate a news brief” or select a date in News collection.")
                report=daily.load(rows[0]["id"])
    except (RuntimeError,ValueError,OSError) as exc:
        return t("未能讀取或建立研究簡報。","Could not open or create the research brief.")+" "+str(exc)[:200]
    n=len(report["evidence"])
    symbols=", ".join(c["symbol"] for c in report["candidates"])
    locality=report["model"].get("status")
    lines=[t("研究截止（UTC） ", "Research cutoff (UTC) ")+report["as_of"],
           t(f"過去七日有 {n} 份可引用的公開資料。",f"{n} public sources were eligible in the past seven days.")]
    if report["mode"]=="retrospective":
        lines.append(t("這是事後回顧，部分資料在截止後才收錄。","Retrospective review. Some sources arrived after cutoff."))
    if symbols:
        lines.append(t("原文提及的研究標的為 ", "Research subjects named by the sources: ")+symbols+
                     t("。這份名單用於查證原文。",". Review the cited evidence before drawing conclusions."))
    lines.append(t("本機模型已分類。","Local model classification completed.") if locality=="completed"
                 else t("這份快報使用可核對的本機規則。","The brief uses auditable local rules."))
    lines.append(t("雲端費用 US$0。未發出交易指令。","Cloud cost US$0. No orders were sent."))
    answer="\n\n".join(lines)
    return dict(type="vibe_news_brief",brief_id=report["id"],markdown=answer,summary=answer,output_language=language)
