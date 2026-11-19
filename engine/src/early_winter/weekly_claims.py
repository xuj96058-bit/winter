"""Local numeric checks for evidence-linked weekly prose.

This checks quoted magnitudes and a small set of reproducible comparisons.
It is deliberately not an entailment judge for qualitative statements.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import math
import re
from statistics import median
import unicodedata

from .weekly_research import SECTOR_ETFS, _past_moves


NUM = r"[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
SCALE = r"(?:(?:trillion|billion|million|thousand|tn|bn|mn|[kmb])\b|萬億|億|萬|千)"
UNIT = (r"(?:個\s*)?(?:百分點|基點)|percentage\s+points?\b|basis\s+points?\b|bps?\b|ppts?\b|"
        r"%|percent(?:age)?\b|per\s+cent\b|港元|美元|港幣|美金|日圓|歐元|英鎊|"
        r"HKD\b|USD\b|GBP\b|JPY\b|EUR\b|dollars?\b|points?\b|點(?!位算)|倍|人(?:次)?|jobs?\b")
TOKENS = re.compile(
    rf"(?<![\d.])(?:(?P<currency>US\$|HK\$|\$|USD\b|HKD\b|GBP\b|JPY\b|EUR\b)\s*"
    rf"(?P<before>{NUM})\s*(?P<scale1>{SCALE})?|"
    rf"(?P<number>{NUM})\s*(?P<scale2>{SCALE})?\s*(?P<unit>{UNIT})|百分之\s*(?P<zh>{NUM}))", re.I)
SENTENCE = re.compile(r".+?(?:[。！？；;!?]|(?<!\d)\.(?=\s|$)|(?<=\d)\.(?=\s|$)|\n|$)", re.S)
DOWN = re.compile(r"(下跌|下滑|下調|下降|回落|收窄|縮窄|緊縮|落後|下行|跌幅|下挫|走低|貶值|跌|減少|跑輸|"
                  r"fell|down|decreased|declined|dropped|narrowed|tightened|lagged|underperformed)\s*(?:了|約|逾|近|by|about)?\s*$", re.I)
UP = re.compile(r"(上漲|上升|上調|上行|升幅|漲幅|攀升|領先|擴闊|擴大|走高|升|漲|增加|跑贏|"
                r"rose|up|increased|gained|widened|outperformed)\s*(?:了|約|逾|近|by|about)?\s*$", re.I)
LEVEL = re.compile(r"(?:至|由|為|於|從|at|from|to)\s*(?:約|近|about)?\s*$", re.I)
GAP = re.compile(r"相差|差距|絕對|absolute|gap|difference", re.I)
COMPARISON = re.compile(r"相對|領先|落後|跑贏|跑輸|利差|息差|曲線|相差|差距|較|減|比|relative|spread|curve|outperform|underperform|lag|minus|difference|gap", re.I)
TARGET = re.compile(r"目標價|目標點位|price target|target price|fair value|估值目標|將(?:會)?[升跌]|"
                    r"預測.{0,6}[升跌漲]|will (?:rise|fall|gain)|forecast.{0,12}(?:gain|return)", re.I)
MEDIAN = re.compile(r"中位|median", re.I)
PERIOD = re.compile(r"本[週周]|今[週周]|上[週周]|前一[週周]|this week|last week|previous week", re.I)
PREVIOUS = re.compile(r"(?:由|從|前值為|前值|from)(?:\d{1,2}月)?(?:\d{1,2}日的?)?\s*(?:約|about)?\s*$", re.I)
TO = re.compile(r"(?:至|收市報|收於|收報|現為|維持|to|closed at)(?:\d{1,2}月)?(?:\d{1,2}日的?)?\s*(?:約|about)?\s*$", re.I)
MEASURES = {
    "revenue": re.compile(r"營(業額|收)|收入|revenue|sales", re.I),
    "profit": re.compile(r"純利|淨利|盈利|earnings|income|profit", re.I),
    "eps": re.compile(r"(?:攤薄|稀釋|基本)?每股(?:盈利|盈餘|收益|淨利)|(?:diluted |basic )?earnings per share|\bEPS\b", re.I),
    "margin": re.compile(r"利潤率|毛利率|margin", re.I),
    "capex": re.compile(r"資本開支|資本支出|capital expenditure|capital spend|capex", re.I),
    "inflation": re.compile(r"通脹|通膨|通胀|消費物價|inflation|\bCPI\b", re.I),
    "unemployment": re.compile(r"失業率|unemployment", re.I),
    "payroll": re.compile(r"非農就業|非農職位|nonfarm (?:payroll|employment)", re.I),
    "breakeven": re.compile(r"通脹補償|通膨補償|名義減實質利差|breakeven inflation", re.I),
    "fcf": re.compile(r"自由現金流|free cash flow", re.I),
    "operating_cash": re.compile(r"經營(?:活動)?現金流|營運現金流|operating cash flow|cash from operations", re.I),
    "dividend": re.compile(r"股息|股利|dividends?", re.I),
    "repurchase": re.compile(r"回購|buybacks?|repurchases?", re.I),
    "payout": re.compile(r"股息及回購合計|合計分派|股東分派|total shareholder distributions", re.I),
}
ALIAS = {
    "^GSPC": ("標普500", "S&P500", "S&P 500", "標普 500", "SPX"),
    "^HSI": ("恒指", "恆指", "恒生", "恆生", "Hang Seng"),
    "^NDX": ("納指100", "納指 100", "Nasdaq 100", "納斯達克100", "納斯達克 100"),
    "^N225": ("日經", "Nikkei"), "^RUT": ("羅素2000", "羅素 2000", "Russell 2000"),
    "^STOXX50E": ("STOXX50E", "STOXX 50", "Euro Stoxx 50"),
    "DGS2": ("兩年期", "兩年債", "二年期", "2年期", "兩年美債", "2-year", "two-year", "兩年"),
    "DGS10": ("十年期", "十年債", "10年期", "十年美債", "10-year", "ten-year", "十年"),
    "DFII10": ("實質收益率", "實質利率", "通脹保值國債", "real yield", "TIPS"),
    "BAMLH0A0HYM2": ("高收益利差","高收益債利差","高收益債期權調整利差","信用利差","美國高收益債"),
    "XLE": ("能源股", "能源板塊", "能源 ETF", "能源ETF"), "SPY": ("美股大盤", "美股大市", "標普500 ETF"),
    "EURUSD=X": ("歐元兌美元", "EUR/USD"), "JPY=X": ("美元兌日圓", "USD/JPY"),
    "CL=F": ("WTI", "原油"), "GC=F": ("黃金", "金價"),
}
DATE_RANGE = re.compile(r"(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日?\s*(?:至|到|–|—|-)\s*"
                        r"(?:(\d{4})\s*年\s*)?(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*日")
ISO_RANGE = re.compile(r"(\d{4}-\d{2}-\d{2})\s*(?:至|到|to|–|—)\s*(\d{4}-\d{2}-\d{2})", re.I)
TWO_WEEKS = re.compile(r"兩週|兩周|二週|2\s*[週周]|two[- ]weeks?|2[- ]weeks?", re.I)
USD_TERMS = re.compile(r"(?:換算|折算|轉換|折合|統一)[^，。;；]{0,5}美元|美元(?:計價|折算|口徑|回報)|"
                       r"(?:in|converted to) (?:US\s*\$|USD|U\.?S\.? dollars?)", re.I)
REL_DIR = re.compile(r"(跑贏|跑輸|領先|落後|跑贏|優於|遜於|outperformed|underperformed|lagged)", re.I)
CONDITIONAL = re.compile(r"若|如果|假如|假設|可能|有待|一旦|能否|是否|應否|未來|日後|持續|"
                         r"if\b|might|would|could|whether", re.I)
IMPLIED_UNIT = re.compile(rf"(由|從|from\s+)({NUM})\s*(升至|降至|跌至|漲至|變為|至|到|to\s+)\s*({NUM})\s*({UNIT})", re.I)
FACTORS = {"": 1, "千": 1e3, "萬": 1e4, "億": 1e8, "萬億": 1e12, "thousand": 1e3,
           "million": 1e6, "billion": 1e9, "trillion": 1e12, "k": 1e3, "m": 1e6, "mn": 1e6,
           "b": 1e9, "bn": 1e9, "tn": 1e12}


def _kind(unit):
    unit = re.sub(r"\s+|個", "", unit.lower())
    if unit in {"bp", "bps", "basispoint", "basispoints", "基點"}:
        return "bp"
    if unit in {"ppt", "ppts", "percentagepoint", "percentagepoints", "百分點"}:
        return "pp"
    if unit in {"%", "percent", "percentage", "percentof", "percent.", "百分之"}:
        return "%"
    if unit in {"點", "point", "points"}:
        return "point"
    if unit in {"人", "人次", "job", "jobs"}:
        return "people"
    if unit in {"$", "us$", "usd", "美元", "美金", "dollar", "dollars"}:
        return "USD"
    if unit in {"hk$", "hkd", "港元", "港幣"}:
        return "HKD"
    return {"日圓":"JPY", "歐元":"EUR", "英鎊":"GBP"}.get(unit, unit.upper())


@dataclass(frozen=True)
class Claim:
    kind: str
    value: float
    tolerance: float
    start: int
    level: bool
    direction: bool


def _tokens(text):
    for match in TOKENS.finditer(text):
        number = match["before"] or match["number"] or match["zh"]
        unit = match["currency"] or match["unit"] or "%"
        factor = FACTORS.get((match["scale1"] or match["scale2"] or "").lower(), 1)
        clean = number.replace(",", "").replace("−", "-")
        value = float(clean) * factor
        digits = len(clean.split(".")[1]) if "." in clean else 0
        prefix = text[:match.start()]
        down, up = bool(DOWN.search(prefix)), bool(UP.search(prefix))
        if not down and not up and re.match(r"\s*(?:的\s*)?跌幅", text[match.end():]):
            down = True
        if (down and clean.startswith("+")) or (up and clean.startswith("-")):
            value = float("nan")
        elif down:
            value = -abs(value)
        yield Claim(_kind(unit), value, .5 * 10**(-digits) * factor + 1e-9, match.start(),
                    bool(LEVEL.search(prefix)), down or up or clean.startswith(("+", "-")))


def _matches(claim, value):
    return isinstance(value, (int, float)) and math.isfinite(value) and abs(value - claim.value) < claim.tolerance


def _last_measure(prefix):
    hits = [(m.end(), len(m[0]), key) for key, pattern in MEASURES.items() for m in pattern.finditer(prefix)]
    return max(hits)[2] if hits else ""


_YEARS = r"(?:三|五|十|3|5|10)\s*年"
_PAIRED_MEANS = re.compile(rf"({_YEARS})\s*(?:及|和|與)\s*({_YEARS})\s*(?:均值|平均值?)"
                           rf"\s*(?:為)?\s*({NUM})\s*[、,]\s*({NUM})\s*(倍)?(?=\s*[,;。；，]|$)")
_PE_PERIOD = re.compile(rf"({_YEARS})(?:歷史)?(?:均值|平均值?)\s*(?:為|約)?\s*$")
_PE_ENTITY = re.compile(r"(?:能源|金融|科技|工業|醫療|公用事業|房地產|原材料|通訊服務|必需消費|非必需消費)(?:板塊)?"
                        r"|大盤|標普\s*500|S&P\s*500", re.I)
_REPORT_DAY = re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日(?:的|發布的|發表的|公布的)?(?:報告|版|期)")
_ISO_REPORT = re.compile(r"(\d{4}-\d{2}-\d{2})\s*(?:的|發布的|發表的|公布的)?(?:報告|版|期)")
_COVERAGE_RATIO = re.compile(rf"(約)?\s*覆蓋\s*(約)?\s*({NUM}|一|二|兩|三|四|五)\s*倍")


def _pe_pairs(text, *, source=False):
    # A compact period/value pair is ordered. Expanding both slots prevents the
    # first bare value from escaping the checker, or being assigned to the second period.
    if source and not re.search(r"市盈率|本益比|P/E", text, re.I):
        return text
    def expand(match):
        a, b, x, y, unit = match.groups()
        if not unit and (not source or not re.search(rf"{NUM}\s*倍\s*[,，]\s*$", text[:match.start()])):
            return match[0]
        return f"{a}均值{x}倍、{b}均值{y}倍"
    return _PAIRED_MEANS.sub(expand, text)


def _pe_basis(prefix):
    sentence = re.split(r"[;。]", prefix)[-1]
    entities = _PE_ENTITY.findall(sentence)
    # In "A ... 大盤 ... 自身五年", the historical mean belongs to the original subject.
    name = (entities[0] if "自身" in sentence else entities[-1]) if entities else ""
    entity = "index" if re.fullmatch(r"大盤|標普\s*500|S&P\s*500", name, re.I) else name.removesuffix("板塊")
    period = _PE_PERIOD.search(sentence)
    years = period[1].replace(" ", "").translate(str.maketrans({"三":"3", "五":"5", "十":"10"})) if period else ""
    return entity, years


def _release_text(row):
    text = unicodedata.normalize("NFKC", str(row.get("title", "")) + " " + str(row.get("summary", "")))
    text = _pe_pairs(text, source=True)
    text = re.sub(rf"(指數收市點數\s*)({NUM})(?=[。;]|,(?!\d)|$)", r"\1\2 點", text)
    # A distribution total can inherit the currency of the immediately preceding
    # dividend/buyback breakdown in the same sentence, never from a different filing.
    text = re.sub(rf"(回購\s*{NUM}\s*(?:億|萬|千)\s*(美元|港元)\s*,\s*合計分派\s*{NUM}\s*(?:億|萬|千))(?=[。;,]|$)",
                  r"\1\2", text)
    return text


@dataclass(frozen=True)
class Release:
    text: str
    published: str
    owner: str
    metrics: dict


def _owner(row):
    return str(row.get("symbol") or row.get("publisher") or row.get("source") or "")


def release_owners(rows):
    """Recognize named issuers and publishers even when another source was cited."""
    patterns = []
    for row in rows:
        if row.get("kind") not in {None, "news"} or "change" in row:
            continue
        owner = _owner(row)
        if not owner:
            continue
        names = {owner, row.get("publisher") or row.get("source") or owner}
        if row.get("symbol") == "AAPL":
            names.update(("Apple", "蘋果"))
        if row.get("symbol") == "XOM":
            names.update(("ExxonMobil", "Exxon Mobil", "埃克森美孚", "艾克森美孚"))
        for name in names:
            pattern = re.escape(name)
            if name.isascii():
                pattern = r"(?<![A-Za-z])" + pattern + r"(?![A-Za-z])"
            patterns.append((owner, re.compile(pattern, re.I)))
    return patterns


def _news_match(claim, sentence, measure, news):
    report_days = list(_REPORT_DAY.finditer(sentence[:claim.start]))
    iso_days = list(_ISO_REPORT.finditer(sentence[:claim.start]))
    prior = sentence[:claim.start]
    dates = sorted({r.published[:10] for r in news if r.published})
    dated_editions = len(dates) == 2 and len({r.owner for r in news}) == 1
    edition = ""
    if dated_editions:
        explicit = list(re.finditer(r"前一期|前一份|後一期|後一份", prior))
        if explicit:
            edition = dates[0] if explicit[-1][0].startswith("前") else dates[-1]
        elif re.search(r"兩期|兩份|兩版|兩個報告", sentence):
            if re.search(r"由\s*$", prior):
                edition = dates[0]
            elif re.search(r"至\s*$", prior):
                edition = dates[-1]
    for release in news:
        source, published = release.text, release.published
        if edition and published[:10] != edition:
            continue
        if iso_days and published[:10] != iso_days[-1][1]:
            continue
        report_day = report_days[-1] if report_days else None
        if report_day:
            day = f"-{int(report_day[1]):02}-{int(report_day[2]):02}"
            if not published[:10].endswith(day):
                continue
        if TARGET.search(sentence) and not TARGET.search(source):
            continue
        if claim.kind == "USD" and re.search(r"(?:分派後|相減後|扣除分派後)[^。；;]{0,12}餘額(?:為|約)?\s*$", sentence[:claim.start]):
            cash = release.metrics.get("free_cash_flow_usd")
            distributions = release.metrics.get("shareholder_distributions_usd")
            if all(type(x) in (int, float) and math.isfinite(x) for x in (cash, distributions)):
                if _matches(claim, cash - distributions):
                    return True
            continue
        if measure == "breakeven" and re.search(r"由|從", sentence[:claim.start]):
            # A source listing two successive spreads supports only that ordered transition.
            pair = re.search(rf"(?:通脹補償|通膨補償|名義減實質利差)(?:為)?\s*({NUM})%\s*、\s*({NUM})%", source)
            if pair and (PREVIOUS.search(sentence[:claim.start]) or TO.search(sentence[:claim.start])):
                field = 1 if PREVIOUS.search(sentence[:claim.start]) else 2
                if not _matches(claim, float(pair[field].replace(",", "").replace("−", "-"))):
                    continue
        for candidate in _tokens(source):
            if candidate.kind != claim.kind or not _matches(claim, candidate.value):
                continue
            prefix = source[:candidate.start]
            before = re.split(r"[;；。]|(?<=[A-Za-z])\.\s+", prefix)[-1][-220:]
            if measure and measure != _last_measure(before):
                continue
            if measure == "profit" and claim.kind == "%":
                requested, _ = _pe_basis(prior)
                actual, _ = _pe_basis(prefix)
                if requested and requested != (actual or "index"):
                    continue
            if claim.kind == "倍":
                requested = _pe_basis(sentence[:claim.start])
                actual = _pe_basis(prefix)
                if requested[1] != actual[1] or (requested[0] and requested[0] != actual[0]):
                    continue
            return True
    return False


def _payout_coverage(sentence, ratio, news):
    """A cash-coverage ratio must use two like-currency amounts from the same release."""
    amounts = {}
    for token in _tokens(sentence[:ratio.start()]):
        measure = _last_measure(re.split(r"[;,。]", sentence[:token.start])[-1])
        if measure in {"fcf", "payout"} and token.kind in {"USD", "HKD", "EUR", "GBP", "JPY"}:
            amounts[measure] = token
    if set(amounts) != {"fcf", "payout"}:
        return False
    fcf, payout = amounts["fcf"], amounts["payout"]
    if fcf.kind != payout.kind or payout.value <= 0:
        return False
    raw = ratio[3].translate(str.maketrans("一二兩三四五", "122345")).replace("−", "-").replace(",", "")
    precision = len(raw.partition(".")[2])
    tolerance = 0.5 * 10 ** -precision if ratio[1] or ratio[2] else 1e-9
    return (abs(fcf.value / payout.value - float(raw)) < tolerance
            and any(all(_news_match(t, sentence, key, [source]) for key, t in amounts.items()) for source in news))


def _interval(sentence, end, previous):
    """A non-weekly cumulative return must be anchored to two dated closes."""
    if match := ISO_RANGE.search(sentence):
        return match.groups()
    if match := DATE_RANGE.search(sentence):
        y1, m1, d1, y2, m2, d2 = match.groups()
        m1, m2 = int(m1), int(m2 or m1)
        year2 = int(y2 or (end.year - (m2 > end.month)))
        year1 = int(y1 or (year2 - (m1 > m2)))
        try:
            return date(year1, m1, int(d1)).isoformat(), date(year2, m2, int(d2)).isoformat()
        except ValueError:
            return "", ""
    if previous and TWO_WEEKS.search(sentence):
        try:
            if 11 <= (date.fromisoformat(previous[1]) - date.fromisoformat(previous[0])).days <= 17:
                return previous
        except ValueError:
            pass
    return None


def _window_rows(rows, interval):
    if not interval:
        return rows
    a, b = interval
    if not a or a >= b:
        return []
    output = []
    for row in rows:
        history = {h["date"]:h["value"] for h in row.get("history", [])}
        history.update({h["date"]:h["value"] for h in row.get("daily_levels", [])
                        if row["start_date"] <= h["date"] <= row["end_date"]})
        history.update({row["start_date"]:row["previous"], row["end_date"]:row["value"]})
        if a not in history or b not in history or b > row["end_date"]:
            continue
        old, new = history[a], history[b]
        if row["change_unit"] == "bp":
            delta = (new - old) * 100
        elif row["change_unit"] == "%" and old > 0:
            delta = (new / old - 1) * 100
        else:
            continue
        output.append({**row,"previous":old,"value":new,"change":delta,"start_date":a,"end_date":b})
    return output


def _breakeven_claim(claim, rows, sentence):
    """Compare same-date nominal and real ten-year Treasury yields in their quoted units."""
    prefix = re.split(r"[；;。]", sentence[:claim.start])[-1]
    labels = list(re.finditer(r"通[脹膨]補償|(?:損益|盈虧)平衡通[脹膨]|breakeven inflation|inflation compensation",
                              prefix, re.I))
    if not labels or re.search(r"(?:名義|實質)(?:國債)?(?:收益率|利率)|消費物價|\bCPI\b", prefix[labels[-1].end():], re.I):
        return False
    rates = {r["symbol"]: r for r in rows if r["metric"] == "yield" and r["unit"] == "%"}
    nominal, real = rates.get("DGS10"), rates.get("DFII10")
    if not nominal or not real or (nominal["start_date"], nominal["end_date"]) != (real["start_date"], real["end_date"]):
        return False
    before = nominal["previous"] - real["previous"]
    after = nominal["value"] - real["value"]
    if claim.kind == "%" and not claim.direction:
        return _matches(claim, before if PREVIOUS.search(prefix) else after)
    if claim.direction and claim.kind in {"bp", "pp"}:
        return _matches(claim, (after - before) * (100 if claim.kind == "bp" else 1))
    return False


def _currency_return(claim, rows, sentence):
    if claim.kind != "%" or not USD_TERMS.search(sentence):
        return False
    by_symbol = {r["symbol"]:r for r in rows}
    for eq, currency, invert in [("^N225", "JPY=X", True),("^STOXX50E","EURUSD=X",False)]:
        if eq not in by_symbol or currency not in by_symbol:
            continue
        stock, fx = by_symbol[eq], by_symbol[currency]
        if (stock["start_date"],stock["end_date"]) != (fx["start_date"],fx["end_date"]):
            continue
        if stock["change_unit"] != "%" or fx["change_unit"] != "%":
            continue
        if not _mentions(sentence,[stock],len(sentence)):
            continue
        local = stock["value"] / stock["previous"]
        exchange = fx["value"] / fx["previous"]
        if _matches(claim, 100 * ((local / exchange if invert else local * exchange) - 1)):
            return True
    return False


def _mentions(sentence, rows, before):
    matches = []
    for row in rows:
        symbol = row["symbol"]
        names = {symbol, str(row.get("label") or ""), *ALIAS.get(symbol, ())}
        positions = []
        for name in names - {""}:
            pattern = re.escape(name)
            if re.fullmatch(r"[A-Za-z]{1,7}", name):
                pattern = r"(?<![A-Za-z])" + pattern + r"(?![A-Za-z])"
            positions.extend(m.start() for m in re.finditer(pattern, sentence[:before], re.I))
        if positions:
            matches.append((max(positions), row))
    return [r for _, r in sorted(matches, key=lambda item: item[0])]


def _direct(claim, row, text):
    unit = _kind(str(row["unit"]).split("/")[0])
    delta_unit = _kind(str(row["change_unit"]))
    prefix = text[:claim.start]
    windows = list(re.finditer(r"(?:此前一|前一|前個|上|本|今)[週周]", prefix))
    if windows and windows[-1][0][0] not in "本今":
        start = date.fromisoformat(row["start_date"])
        history = [p for p in row.get("history", []) if 4 <= (start-date.fromisoformat(p["date"])).days <= 10]
        if history:
            old = max(history, key=lambda p:p["date"])["value"]
            clause = re.split(r"[，,。;；]", prefix)[-1]
            if claim.kind == unit and PREVIOUS.search(clause):
                return _matches(claim, old)
            if claim.kind == unit and TO.search(clause):
                return _matches(claim, row["previous"])
            if claim.kind == delta_unit and (claim.direction or re.search(r"幅|變動", clause)):
                if delta_unit == "bp":
                    delta = (row["previous"] - old) * 100
                else:
                    delta = (row["previous"] / old - 1) * 100 if old else None
                return _matches(claim, delta)
    if MEDIAN.search(text) and re.search(r"中位(?:數)?(?:為|約)?\s*$|median(?:\s+of)?\s*$",prefix,re.I):
        moves = _past_moves(row)
        return bool(moves) and claim.kind == delta_unit and _matches(claim, median(map(abs, moves)))
    if claim.kind == "倍" and MEDIAN.search(prefix):
        moves = _past_moves(row)
        scale = median(map(abs, moves)) if moves else 0
        return bool(scale) and _matches(claim, abs(row["change"]) / scale)
    if claim.kind == "bp" and row["metric"] in {"spread","yield"} and unit == "%" and not claim.direction:
        key = "previous" if PREVIOUS.search(prefix) else "value" if TO.search(prefix) else ""
        values = [row[key]] if key else [row["previous"],row["value"]]
        if any(_matches(claim, v * 100) for v in values):
            return True
    if unit == claim.kind:
        if PREVIOUS.search(prefix):
            return _matches(claim, row["previous"])
        if TO.search(prefix):
            return _matches(claim, row["value"])
    periods = PERIOD.findall(prefix)
    if periods and periods[-1].lower() in {"上週", "上周", "前一週", "前一周", "last week", "previous week"}:
        moves = _past_moves(row)
        return bool(moves) and claim.kind == delta_unit and _matches(claim, moves[-1])
    if claim.kind == delta_unit and not (claim.level and delta_unit == "bp" and unit == "%"):
        if _matches(claim, row["change"]):
            return True
    if claim.kind == "pp" and delta_unit == "bp" and _matches(claim, row["change"] / 100):
        return True
    if claim.kind == unit and not (claim.direction and not claim.level):
        return any(_matches(claim, row[key]) for key in ("previous", "value"))
    return False


_QUOTE_DAY = re.compile(r"(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*日|(?:星期|[週周])([一二三四五])")


def _dated_days(prefix, row):
    end = date.fromisoformat(row["end_date"])
    month = end.month
    days = []
    for match in _QUOTE_DAY.finditer(prefix):
        if match[3]:
            day = end - timedelta(days=(end.weekday() - "一二三四五".index(match[3])) % 7)
        else:
            month = int(match[1] or month)
            try:
                day = date(end.year - (month > end.month), month, int(match[2]))
            except ValueError:
                return []
        days.append(day.isoformat())
    return days


def _dated_claim(claim, row, sentence):
    """Bind quoted levels and point differences to the named days of this series."""
    unit = _kind(str(row["unit"]).split("/")[0])
    levels = {p["date"]:p["value"] for p in [*row.get("history", []), *row.get("daily_levels", [])]}
    levels.update({row["start_date"]:row["previous"], row["end_date"]:row["value"]})
    prefix = sentence[:claim.start]
    days = _dated_days(prefix, row)
    if not days:
        return None
    clause = re.split(r"[。;；，,](?!\d{3})", prefix)[-1]
    if claim.kind == "point" and unit == "point" and re.search(r"全[週周].{0,8}(?:淨|增加|減少)", clause):
        return _matches(claim, row["value"]-row["previous"])
    change_words = re.search(r"(?:增加|上升|上漲|下跌|減少|淨變動|變動)\s*$", clause)
    if claim.kind == "point" and unit == "point" and change_words and len(days) >= 2:
        return (days[-1] in levels and days[-2] in levels
                and _matches(claim, levels[days[-1]] - levels[days[-2]]))
    if claim.kind == "%" and unit == "point" and re.search(r"相當於全[週周]淨(?:增加|變動|升幅|跌幅)", clause):
        net = row["value"] - row["previous"]
        if net and days[0] == row["start_date"] and days[-1] in levels:
            return _matches(claim, 100*(levels[days[-1]]-row["previous"])/net)
    local_dates = list(_QUOTE_DAY.finditer(clause))
    if claim.kind == unit and not change_words and local_dates and re.fullmatch(
            r"\s*(?:的|收市|收報|收於|報價|每桶|再|反彈|回升|回落|下跌|上升|升|降|跌|漲|至|為|約|在|其後|再度|\s)*", clause[local_dates[-1].end():]):
        return days[-1] in levels and _matches(claim, levels[days[-1]])
    return None


def _derived(claim, rows, mentioned, sentence):
    if claim.kind not in {"bp", "pp"} or not COMPARISON.search(sentence):
        return False
    # An explicitly named pair must be computed from that pair. Otherwise
    # a third asset sharing the same magnitude could validate the wrong claim.
    if len(mentioned) >= 2:
        pairs = [tuple(mentioned[-2:])]
    elif len(rows) == 2:
        pairs = [tuple(rows)]
    elif claim.kind in {"bp","pp"} and "期限利差" in sentence:
        rates = {r["symbol"]:r for r in rows}
        if "DGS10" not in rates or "DGS2" not in rates:
            return False
        pairs = [(rates["DGS10"],rates["DGS2"])]
    else:
        return False
    for a, b in pairs:
        if (a["start_date"], a["end_date"], a["change_unit"]) != (b["start_date"], b["end_date"], b["change_unit"]):
            continue
        if a["change_unit"] == "%" and claim.kind == "pp" and a["metric"] == b["metric"]:
            differences = [a["change"] - b["change"]]
            # Use rounded operands only when the writer actually shows them
            # in the same sentence and each matches its identified series.
            shown = {}
            for other in _tokens(sentence[:claim.start]):
                if other.kind != "%":
                    continue
                owners = _mentions(sentence,[a,b],other.start)
                if owners and _matches(other,owners[-1]["change"]):
                    shown[owners[-1]["symbol"]] = other.value
            if a["symbol"] in shown and b["symbol"] in shown:
                differences.append(shown[a["symbol"]] - shown[b["symbol"]])
        elif a["change_unit"] == "bp" and a["metric"] == b["metric"] == "yield":
            factor = 100 if claim.kind == "bp" else 1
            old = (a["previous"] - b["previous"]) * factor
            new = (a["value"] - b["value"]) * factor
            prefix = sentence[:claim.start]
            if PREVIOUS.search(prefix):
                differences = [old]
            elif TO.search(prefix):
                differences = [new]
            elif claim.direction:
                differences = [new-old]
            else:
                differences = [old,new]
        else:
            continue
        if GAP.search(sentence) or (REL_DIR.search(sentence[:claim.start]) and not claim.direction):
            differences.extend(abs(v) for v in differences.copy())
        if any(_matches(claim, change) for change in differences):
            return True
    return False


def _wrong_relative(sentence, rows):
    """Check directional claims about a known equity pair on the applicable dates."""
    for relation in REL_DIR.finditer(sentence):
        clause_start = max(sentence.rfind(c, 0, relation.start()) for c in "；;。！？") + 1
        if CONDITIONAL.search(sentence[clause_start:relation.start()]):
            continue
        scope = [r for r in rows if r.get("change_unit") == "%" and
                 r.get("asset_class","equity") in {"sector","equity","equities","index"}]
        before = _mentions(sentence,scope,relation.start())
        # "A跑贏B" and "A相對B落後" place the benchmark on opposite sides.
        following = re.split(r"[，。,；;！？]",sentence[relation.end():],maxsplit=1)[0]
        after = _mentions(following,scope,len(following))
        if before and after and before[-1]["symbol"] != after[0]["symbol"]:
            a, b = before[-1], after[0]
        elif len(before) >= 2:
            a, b = before[-2:]
        elif len(before) == 1 and len(scope) == 2 and re.search(r"相對|relative to", sentence[:relation.start()], re.I):
            b = before[0]
            a = next(r for r in scope if r["symbol"] != b["symbol"])
        else:
            continue
        if (a["start_date"],a["end_date"],a["metric"]) != (b["start_date"],b["end_date"],b["metric"]):
            continue
        leads = relation[0].lower() in {"跑贏","領先","優於","outperformed"}
        if (leads and a["change"] <= b["change"]) or (not leads and a["change"] >= b["change"]):
            return True
    return False


def checked_prose_details(text, evidence_rows, *, owners=None):
    """Return retained prose and the exact excluded passages for audit."""
    if not isinstance(text, str):
        return "", []
    all_rows = [r for r in evidence_rows if r.get("symbol") and all(k in r for k in
            ("value","previous","change","change_unit","unit","metric","start_date","end_date"))]
    news = [Release(_release_text(r), str(r.get("published_at") or ""), _owner(r), r.get("metrics") or {}) for r in evidence_rows
            if r.get("kind") == "news" or (not r.get("symbol") and r.get("kind") != "calculation")]
    owners = release_owners(evidence_rows) if owners is None else owners
    # A derived exhibit can contain many instruments, dates and hypothetical
    # scenarios. Its individual numbers cannot corroborate arbitrary raw claims.
    # An exact exhibit sentence retains its verified labels and calculation basis.
    def literal(value):
        return "".join(unicodedata.normalize("NFKC", value).split()).rstrip("。.!；;")
    calculation_sentences = {literal(part) for row in evidence_rows if row.get("kind") == "calculation"
                             for part in SENTENCE.findall(str(row.get("summary") or "")) if part.strip()}
    retained, dropped = [], []
    ending = max((date.fromisoformat(r["end_date"]) for r in all_rows),default=date.min)
    previous_interval = None
    last_count = 0
    for part in SENTENCE.findall(text):
        prior_dropped = len(dropped) > last_count
        last_count = len(dropped)
        if prior_dropped and re.match(r"\s*(?:這(?:支持|段路徑|是淨點數|項數據|項對比)|該(?:差額|差距|比率|數字)|"
                                      r"這兩個(?:窗口|期間)|兩個(?:窗口|期間)(?:分別|顯示)|由此可見|上述(?:數字|差距))", part):
            dropped.append(part.strip())
            continue
        sentence = unicodedata.normalize("NFKC", part)
        sentence = _pe_pairs(sentence)
        sentence = IMPLIED_UNIT.sub(lambda m: m[1] + m[2] + m[5] + m[3] + m[4] + m[5], sentence)
        names = sorted((match.end(), len(match[0]), owner) for owner, pattern in owners for match in pattern.finditer(sentence))
        interval = _interval(sentence, ending, previous_interval)
        rows = _window_rows(all_rows, interval)
        if interval:
            previous_interval = interval
        if _wrong_relative(sentence, rows):
            dropped.append(part.strip())
            continue
        if calculation_sentences and literal(part) in calculation_sentences:
            retained.append(part)
            continue
        ratio = _COVERAGE_RATIO.search(sentence) if MEASURES["fcf"].search(sentence) and MEASURES["payout"].search(sentence) else None
        ratio_owners = [owner for end, _, owner in names if ratio and end <= ratio.start()]
        ratio_news = [item for item in news if not ratio_owners or item.owner == ratio_owners[-1]]
        if ratio and not _payout_coverage(sentence, ratio, ratio_news):
            dropped.append(part.strip())
            continue
        for claim in _tokens(sentence):
            if ratio and claim.start == ratio.start(3):
                continue
            # An earnings amount in a filing cannot stand in for revenue merely
            # because the two measures share a unit. Keep this vocabulary small.
            clause = re.split(r"[，,;；。：:]", sentence[:claim.start])[-1]
            measure = _last_measure(re.sub(r"(?:未計|不含|不計)股息", "", clause))
            named = [owner for end, _, owner in names if end <= claim.start]
            candidates = [item for item in news if not named or item.owner == named[-1]]
            mentioned = _mentions(sentence, rows, claim.start)
            # A source giving an unrelated CPI or earnings percentage is not a
            # quote for an explicitly named market series. A dated report may,
            # however, publish an index level used for its own valuation snapshot.
            market_only = mentioned and not measure and not named and not _REPORT_DAY.search(sentence) and not _ISO_REPORT.search(sentence)
            if (not market_only or (claim.kind == "point" and re.search(r"採[用取]", sentence))) and _news_match(claim, sentence, measure, candidates):
                continue
            if not TARGET.search(sentence) and _breakeven_claim(claim, rows, sentence):
                continue
            scope = mentioned[-1:] or rows
            original = [r for r in all_rows if any(s["symbol"] == r["symbol"] for s in scope)]
            if not measure and not TARGET.search(sentence) and not _REPORT_DAY.search(sentence) and not _ISO_REPORT.search(sentence):
                sectors = [r for r in rows if r["symbol"] in SECTOR_ETFS and r["change_unit"] == "%"]
                if (claim.kind == "%" and MEDIAN.search(clause) and re.search(r"行業|板塊", sentence)
                        and {r["symbol"] for r in sectors} == SECTOR_ETFS
                        and len({(r["start_date"], r["end_date"]) for r in sectors}) == 1
                        and _matches(claim, median(r["change"] for r in sectors))):
                    continue
                dated = [_dated_claim(claim, r, sentence) for r in original]
                if True in dated:
                    continue
                if any(result is False for result in dated):
                    dropped.append(part.strip())
                    break
            converted = USD_TERMS.search(sentence[:claim.start]) and claim.kind == "%"
            if not measure and not TARGET.search(sentence) and not _REPORT_DAY.search(sentence[:claim.start]) and (
                    _currency_return(claim,rows,sentence) or (not converted and any(_direct(claim, row, sentence) for row in scope))
                    or _derived(claim, rows, mentioned, sentence)):
                continue
            dropped.append(part.strip())
            break
        else:
            retained.append(part)
    result = "".join(retained).strip()
    if dropped and result.endswith(("；",";",",","，","：",":")):
        result = result[:-1].rstrip() + "。"
    return result, dropped


def checked_prose(text, evidence_rows, *, owners=None):
    """Return retained prose and number of discarded sentences."""
    accepted, dropped = checked_prose_details(text, evidence_rows, owners=owners)
    return accepted, len(dropped)
