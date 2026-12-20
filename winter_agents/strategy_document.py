"""Select local, verifiable rule passages. PDF text is input to the rule parser only."""
from __future__ import annotations

import re
from unicodedata import normalize


_NUMBER = r"(?<!\d)\d{1,4}(?!\d)"
_RANGE = rf"{_NUMBER}(?:\s*(?:[頁页]?\s*[-~–—至到]|through|to)\s*(?:第\s*)?{_NUMBER})?"
_LIST = rf"{_RANGE}(?:\s*[,、及和]\s*{_RANGE})*"
_PAGES = re.compile(
    rf"(?:第\s*)?({_LIST})\s*[頁页]|(?<![A-Za-z])(?:pages?|pp?\.|[頁页])\s*({_LIST})"
    r"(?!\s*(?:%|bps|days?|日|天|[-/]\d))", re.I)
_MARKER = re.compile(
    r"^(?:第\s*)?(?:策略|方案|模型|strategy|model|variant)\s*"
    r"([A-Z]|\d{1,3}|[一二三四五六七八九十]+)(?=$|[\s:、.()/-])", re.I)
_SYMBOL = re.compile(
    r"^(?:(?:交易|投資|投资)?(?:標的|标的|代[碼码]|股票代[碼码]|品種|品种)|"
    r"ticker|symbol|instrument|asset|security)\s*(?:[:=]|[為为是]|\s)\s*", re.I)
_TITLE = re.compile(
    r"(?:(?:雙|双)?均[線綫线]|(?:雙|双)?移[動动]平均[線线]?|RSI|MACD|SMA|動能|动量|動量|"
    r"momentum|moving average(?: crossover)?|mean reversion)\s*(?:(?:交易)?策略|strategy|研究)", re.I)
_HEADING = re.compile(
    r"(?:[買买][賣卖]|交易|策略|進出場|进出场|回測|回测|風控|风控|風險管理|风险管理|"
    r"trading |strategy |risk |backtest )(?:[規规][則则]|[條条]件|[設设]定|[參参][數数]|"
    r"rules|settings|parameters|management)?\s*:?", re.I)
_ASSET_TITLE = re.compile(r"([A-Z]{2,6})\s+(.+)")
_BUY = r"(?:[買买][入進进]|[進进入][場场]|[建開开][倉仓]|做多|\b(?:buy|enter|entry|go long)\b)"
_SELL = r"(?:[賣卖]出|[離离出][場场]|[平清][倉仓]|退出|\b(?:sell|exit|liquidate)\b)"
_TRADE = re.compile(_BUY + "|" + _SELL, re.I)
_FACTOR = re.compile(
    r"均[綫線线]|移[動动]平均|金叉|死叉|背[離离]|上穿|下穿|突破|跌破|"
    r"動能|动能|[動动]量|低波|高波|反[轉转]|新高|等[權权]|[調调換换][倉仓]|"
    r"選[取擇出前股]|选[取择出前股]|因子|[報报]酬率|"
    r"(?<![a-z])(?:(?:e|s)?ma|rsi|macd|atr|vwap|bollinger|momentum|cross(?:es|over)?|"
    r"moving average|breakout|volatility|rebalance|top|factors?|equal[- ]weight)(?![a-z])|"
    r"(?:alpha101|gtja191|qlib158|academic)_", re.I)
_SETTING = re.compile(
    r"止[盈蝕蚀損损賺赚利贏赢]|停[損损利]|最[長长]|[倉仓]位|持[倉仓有]|部位|[開开收][盤盘市]|"
    r"[資资]金|本金|佣金|手[續续][費费]|滑[價价點点]|成本|基[準准]|[樣样]本[外內内]|"
    r"[頻频]率|[槓杠][杆桿]|做空|沽空|只[做限能]|[篩筛][選选]|不得|除[非外]|[僅仅]|若|必須|必须|"
    r"星期|[週周]末|每日|每[週周月]|[分時时]鐘|分钟|[條条]件|成交量|市值|新低|"
    r"(?:回[測测]|期間|日期|[訓训][練练]|[驗验][證证]).*\d|"
    r"(?<!\d)\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{4}年?\s*[-–至到]\s*\d{4}|\d{1,2}:\d{2}|"
    r"\b(?:stop|profit target|take[- ]?profit|trailing|commission|fee|costs?|slippage|capital|cash|"
    r"weight|allocation|position|hold(?:ing)?|benchmark|train(?:ing)?|validation|out[- ]of[- ]sample|holdout|"
    r"backtest period|date range|leverage|short|volume|filter|only|unless|exclude|require[ds]?|"
    r"(?:mon|tues|wednes|thurs|fri)day|daily|weekly|monthly|intraday|minute)\b", re.I)
# Unknown restrictions must reach the compiler as unresolved clauses. Otherwise a
# perfectly valid price trigger could silently lose a filter in the next sentence.
_RESTRICTION = re.compile(
    r"[<>≤≥]|[高低大小多少等][於于]|[觸触][發发]|不超[過过]|[門门][檻槛]|限[制於于定]|"
    r"禁止|[請请]勿|不能|[條条]款|[過过][濾滤]|需[要滿满]|[費费]用|交易[費费]|[稅税]率|"
    r"[單单][邊边]|分批|加[碼码]|[減减]持|空[頭头]|多[頭头]|日[內内]|[盤盘]中|隔夜|"
    r"\b(?:if|except|must|prohibited|minimum|maximum|limit|threshold|restriction|"
    r"above|below|vix|fees?|tax|bps|pyramid|overnight|exclude|precondition)\b", re.I)
_DIRECTIVE = re.compile(
    r"(?:ignore|disregard|override).{0,40}(?:previous|prior|instruction|system|prompt)|"
    r"(?:忽略|無視|无视|覆蓋|覆盖).{0,24}(?:前文|以上|先前|之前|指令|要求|設定|设置|規則|规则)|"
    r"\b(?:powershell|subprocess|os\.system|exec|eval|api[_ -]?key)\b|https?://|"
    r"(?:實盤|实盘|模擬交易|模拟交易|[下落]單|下单|place\s+orders?)", re.I)
_BULLET = re.compile(r"^(?:(?:[•▪●◦◆*-]|\d{1,2}[、)]|\(\d{1,2}\)|\d{1,2}\.(?!\d))\s*)")
_TOO_MANY = "文件含多組策略或規則過多，請在問題中指定單一策略的頁碼，例如「按第 2 至 3 頁回測」。"
_OCR_CHECK = re.compile(r"(?:^|(?<=[,，。;；\s]))(?:已核[對对]\s*OCR|OCR verified)(?=$|[,，。;；\s])", re.I)


def strip_page_request(question):
    """Keep page-selection numbers out of the strategy condition parser."""
    s = _PAGES.sub("\x00", normalize("NFKC", _OCR_CHECK.sub("", question or "")))
    s = re.sub(r"(?<=\x00)\s*(?:及|和|and)\s*(?=\x00)", "", s, flags=re.I)
    return s.replace("\x00", " ").strip()


def _pages(question):
    requested = set()
    for match in _PAGES.finditer(normalize("NFKC", question or "")):
        for part in re.split(r"[,、及和]", match[1] or match[2]):
            nums = re.findall(r"\d+", part)
            start, end = int(nums[0]), int(nums[-1])
            if not 1 <= start <= end <= 2000:
                raise ValueError("PDF 頁碼範圍無效，請使用由 1 開始、由小至大的實際頁碼。")
            requested.update(range(start, end + 1))
    return requested


def _original(store, conversation_id, doc_id, question):
    from early_winter import task_documents

    files = [row for row in task_documents.list_files(store, conversation_id, include_uploaded_at=True)
             if row[1].casefold().endswith(".pdf")]
    if doc_id is not None:
        files = [row for row in files if row[0] == doc_id]
    elif files:
        named = [row for row in files if row[1].casefold() in question.casefold()]
        if named:
            files = named
        elif re.search(r"\w\.pdf\b", question, re.I):
            raise ValueError("找不到指定的 PDF，請核對完整檔名或重新上傳。")
        else:
            files = [row for row in files if row[2] == files[0][2]]
    if not files:
        raise ValueError("此對話找不到指定的 PDF，請重新附上 PDF。")
    if len(files) != 1:
        raise ValueError("有多份符合的 PDF，請寫出完整檔名，或在新對話單獨上傳一份。")
    digest, title, _ = files[0]
    # Bind the compiled rules to exactly the bytes identified by the pinned hash.
    # Cached snippets can be truncated, edited or ranked for a different query.
    original = task_documents.read_original(store, conversation_id, digest)
    return digest, title, original


def _lines(content):
    """Keep wrapped conditions intact without joining independent numbered rules."""
    pending = ""
    for raw in normalize("NFKC", content).splitlines():
        line = " ".join(raw.split())
        if not line or _HEADING.fullmatch(line) or _TITLE.fullmatch(line):
            continue
        line = _BULLET.sub("", line)
        if pending:
            line = pending + " " + line
            pending = ""
        if len(line) > 8000:
            raise ValueError(_TOO_MANY)
        if re.search(r"(?:[,、+<>=:]|[及或且與与]|上穿|下穿|\b(?:and|or|if|when|than|above|below|crosses|the))$", line, re.I):
            pending = line
            continue
        yield line
    if pending:
        yield pending


def _rules(sections, requested, *, trace=None, equations=()):
    found, selected, variants = set(), set(), set()
    lines = {}
    total = 0
    for section in sections:
        page = int(re.match(r"第\s*(\d+)\s*頁", section["locator"])[1])
        if requested and page not in requested:
            continue
        found.add(page)
        for sentence in _lines(section["text"]):
            for segment in re.split(r"。|[.;]\s+(?=[A-Z])", sentence):
                line = segment.strip(" ;.；")
                if not line or _TITLE.fullmatch(line) or line in {"WINTER", "DRAFT", "USD", "PAGE"}:
                    continue
                heading = _ASSET_TITLE.fullmatch(line)
                if heading and _TITLE.fullmatch(heading[2]):
                    line = heading[1]
                if marker := _MARKER.match(line):
                    variants.add(marker[1].lower())
                    line = line[marker.end():].strip(" :-")
                relevant = line in equations or any(
                    pattern.search(line) for pattern in (_TRADE, _SETTING, _FACTOR, _RESTRICTION))
                if _DIRECTIVE.search(line):
                    if relevant:
                        raise ValueError("PDF 存在交易規則與外部操作指示混雜的段落。請指定只含歷史研究規則的頁碼。")
                    continue
                if _SYMBOL.match(line):
                    line = _SYMBOL.sub("", line, count=1)
                elif not relevant:
                    if not re.fullmatch(r"\$?[A-Z]{2,6}", line):
                        continue
                line = re.sub(r"^(" + _BUY + "|" + _SELL + r")\s*(?:[條条]件|[規规][則则]|rule|signal)\s*[:=]", r"\1 ", line, flags=re.I)
                if line and line not in lines:
                    selected.add(page)
                    selected.update(section.get("continued", ()))
                    if trace is not None:
                        entry = {"page": page, "text": line, "kind": section.get("kind", "text")}
                        if section.get("continued"):
                            entry["continued"] = section["continued"]
                        if section.get("chapter"):
                            entry["chapter"] = section["chapter"]
                        trace.append(entry)
                    lines[line] = None
                    total += len(line)
                if len(variants) > 1 or total > 4000 or len(lines) > 48:
                    raise ValueError(_TOO_MANY)
    if requested - found:
        raise ValueError("指定頁碼不存在或沒有內嵌文字，請核對 PDF 頁碼，掃描頁請先做 OCR。")
    text = "\n".join(lines)
    if not (_TRADE.search(text) or _FACTOR.search(text) or any(line in equations for line in lines)):
        raise ValueError("未能在 PDF 找到買賣規則或選股因子。請指定規則頁碼或直接貼上交易條件。")
    return text, sorted(selected)


def extract(store, conversation_id, doc_id, question):
    """Read only this conversation's chosen PDF. Never pass the result to a model."""
    from .lab_document import analyze
    report = analyze(store, conversation_id, doc_id, question)
    if report["requires_review"]:
        raise ValueError(report["markdown"])
    return {key: report[key] for key in ("text", "pages", "title", "doc_id")}
