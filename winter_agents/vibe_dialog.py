"""Rule-based, read-only routing to Winter's factor research. No model calls."""
import re
import unicodedata

from .output_language import wording
from .factor_guide import guides


_IDS = re.compile(r"(?<![a-z0-9_])(?:alpha101|gtja191|qlib158|academic|fund|fundamental|user)_[a-z0-9_]+")
_REPORT = re.compile(r"vf-[a-f0-9]{8,64}(?![a-f0-9])")
_HIGH = re.compile(r"52\s*[- ]?\s*(?:週|周|week).{0,8}(?:高|high)")
_TOOL = re.compile(r"alpha\s*zoo|因子[庫库]|因子(?:比[較较]|回[測测])|vi[bd]e.{0,20}(?:因子|factor)|factor (?:catalog|comparison)")
_SAVED = re.compile(r"最新|最近|上次|已存|已保[存留]|last|latest|saved")


def _text(question):
    return unicodedata.normalize("NFKC", question).casefold()


def dispatch(question, route, options):
    if route not in ("auto", "chat", "a3") or options.get("confirm_draft_id"):
        return None
    s = _text(question)
    if (_IDS.search(s) or _REPORT.search(s) or _TOOL.search(s)
            or (_HIGH.search(s) and re.search(r"因子|板[塊块]|etf|factor", s))):
        return dict(source="rule", intent="scenario_lookup", vibe_factor=True)
    return None


def reply(question, language):
    from . import vibe_factors, vibe_reports
    t = wording(language)
    s = _text(question)
    ids = set(_IDS.findall(s))
    if _HIGH.search(s):
        ids.add("academic_high52w")
    refs = set(_REPORT.findall(s))
    if len(ids) > 1 or len(refs) > 1:
        return t("請每次指定一個因子或一筆因子比較。", "Specify one factor or one saved comparison at a time.")
    code = next(iter(ids), None)
    artifact = dict(type="vibe_factor", output_language=language, factor_id=code)
    if refs or (_SAVED.search(s) and re.search(r"結果|结果|比[較较]|回[測测]|comparison|result", s)):
        prefix = next(iter(refs), "")
        matches = [m for m in vibe_reports.history() if m["id"].lower().startswith(prefix)
                   and (not code or m["factor_id"] == code)]
        if not matches or (prefix and len(matches) > 1):
            return t("找不到唯一符合的紀錄。請給完整 VF 編號。", "No unique match. Supply a full VF report ID.")
        r = vibe_reports.load(matches[0]["id"])
        artifact.update(factor_id=r["factor_id"], report_id=r["id"])
        lines = [f"**{r['factor_id']}** · {r['start']} – {r['end']} · {r['sessions']} " +
                 t("個交易日", "sessions") + f" · {r['id'][:15]}"]
        for key, zh, en in [("factor", "因子", "Factor"), ("original", "原規則", "Original"),
                             ("equal_hold", "等權買入持有", "Equal-weight buy and hold")]:
            m = r[key]["metrics"]
            lines.append(t(zh, en) + t("扣費回報 ", " net return ") + f"{m['return_pct']:+.2f}%" +
                         t("，最大回撤 ", ", maximum drawdown ") + f"{m['max_drawdown_pct']:.2f}%")
        lines.append(t("這是已保存的歷史回測，不能據此推斷未來回報。", "Historical test only. Future returns may differ."))
        answer = "\n\n".join(lines)
    else:
        catalog = vibe_factors.active_catalog()
        if code:
            meta = next((m for m in catalog if m["id"] == code), None)
            if not meta:
                return t("找不到這個因子代碼。請在 Alpha Zoo 查閱。", "Factor ID not found. Check Alpha Zoo.")
            bars = meta["min_warmup_bars"]
            answer = f"**{code}** · {meta['nickname']}\n\n" + t(f"需要至少 {bars} 個交易日。", f"Requires at least {bars} sessions. ")
            if meta.get("zoo") == "custom":
                answer += "\n\n" + meta["formula_latex"]
            guide = guides().get(code)
            if guide and language != "en":
                answer = (f"**{guide.title}** · `{code}`\n\n{guide.measure}\n\n"
                          f"**分數怎樣讀**　{guide.reading}\n\n**解讀時留意**　{guide.caution}\n\n"
                          f"目錄最低預熱期為 {bars} 個交易日。")
                if re.search(r"介紹|介绍|解讀|解读|解釋|解释|怎樣讀|是什[麼么]|是甚麼", s):
                    return dict(artifact, summary=answer, markdown=answer)
            if missing := vibe_factors.missing_inputs(meta):
                answer += t("目前僅供查閱，缺少 ", "Catalog only. Missing ") + ", ".join(missing)
                return dict(artifact, summary=answer, markdown=answer)
        else:
            answer = t(f"本機 Alpha Zoo 有 {len(catalog)} 個因子。", f"Alpha Zoo lists {len(catalog)} factors. ")
        answer += t("請在策略開發部選擇已存的 11 隻板塊 ETF 情境，核對規則及排名方向後按執行。"
                    "這一步只打開工具，不會套用問題中的其他條件、修改策略或下單。",
                    "Open Strategy development, choose a saved 11-sector ETF scenario and check the rule and direction before running. "
                    "This handoff does not apply other conditions, change any strategy or send orders.")
    return dict(artifact, summary=answer, markdown=answer)
