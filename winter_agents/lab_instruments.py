"""Shared contracts for deterministic historical studies. No external calls or trading APIs."""
from __future__ import annotations

from datetime import date, datetime
from hashlib import sha256
import json
import math
import re
from unicodedata import normalize

SYMBOL = r"(?:[A-Z][A-Z0-9]{0,9}(?:[.-][A-Z]{1,3})?|\d{4,6}\.[A-Z]{2})"
COMMON = frozenset({"kind", "symbols", "start_date", "end_date", "initial_cash", "commission_bps", "slippage_bps",
                    "max_drawdown_pct", "currency", "interval", "timeframe", "output_language"})


def require(value, text):
    if not value:
        raise ValueError(text)


def number(value, name, lo=-1e15, hi=1e15, *, integer=False):
    valid = type(value) in (int, float) and lo <= value <= hi and math.isfinite(value)
    require(valid and (not integer or int(value) == value), f"{name} 數值超出範圍或格式不符。")
    return int(value) if integer else float(value)


def day(value):
    require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), "日期須為 YYYY-MM-DD。")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"日期無效 {value}") from None


def common(spec, extra):
    require(isinstance(spec, dict), "請提供策略設定。")
    unexpected = set(spec) - COMMON - extra
    require(not unexpected, "無法執行的條件包括 " + ", ".join(sorted(str(k)[:50] for k in unexpected)))
    names = spec.get("symbols")
    require(isinstance(names, list) and 1 <= len(names) <= 1000 and all(
        isinstance(s, str) and re.fullmatch(SYMBOL, s) for s in names)
        and len(set(names)) == len(names), "交易代號無效、重複或超過 1,000 個。")
    settings = dict(spec)
    settings["initial_cash"] = number(spec.get("initial_cash", 100000), "起始資金", 0.01, 1e12)
    for field in ("commission_bps", "slippage_bps"):
        settings[field] = number(spec.get(field, 5), field, 0, 1000)
    settings["max_drawdown_pct"] = number(spec.get("max_drawdown_pct", 100), "回撤上限", 0.001, 100)
    ccy = spec.get("currency", "HKD" if all(s.endswith(".HK") for s in names) else "USD")
    require(isinstance(ccy, str) and re.fullmatch("[A-Z]{3}", ccy), "請指定單一計價貨幣。")
    require(not any(s.endswith(".HK") for s in names) or (
        all(s.endswith(".HK") for s in names) and ccy == "HKD"), "不支援港股與其他貨幣混合回測。")
    settings["currency"] = ccy
    start = day(spec["start_date"]) if "start_date" in spec else date.min
    end = day(spec["end_date"]) if "end_date" in spec else date.max
    require(start <= end, "回測起日不得晚於結束日。")
    return settings


def normalized(text):
    return normalize("NFKC", text).translate(str.maketrans(
        "测组仓资费权标动对开间额维证码卖买单价风险盘资场头选换踪涨跌后还数续张货约补闭现亏",
        "測組倉資費權標動對開間額維證碼賣買單價風險盤資場頭選換蹤漲跌後還數續張貨約補閉現虧"))


def set_once(spec, field, value):
    require(field not in spec or spec[field] == value, f"{field} 的要求互相衝突。")
    spec[field] = value


def extract(text, spec, field, pattern, convert=float):
    def capture(m):
        set_once(spec, field, convert(m[1]))
        return " "
    return re.sub(pattern, capture, text, flags=re.I)


def parse_common(text, spec):
    text = normalized(text)
    def period(m):
        set_once(spec, "start_date", m[1])
        set_once(spec, "end_date", m[2])
        return " "
    text = re.sub(r"(?:回測期間|回測區間|從|自|from)?\s*(\d{4}-\d\d-\d\d)\s*(?:至|到|to|through|~|—|–| - )\s*(\d{4}-\d\d-\d\d)",
                  period, text, flags=re.I)
    def cash(m):
        amount = float(m[1].replace(",","")) * (10000 if m[2] else 1)
        set_once(spec, "initial_cash", amount)
        if m[3]:
            set_once(spec, "currency", "HKD" if m[3].lower() in ("hkd","港元","港幣") else "USD")
        return " "
    text = re.sub(r"(?:初始資金|起始資金|本金|資金|initial (?:cash|capital))\s*[:=]?\s*[$]?"
                  r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*([萬万]?)\s*(美元|美金|USD|港元|港幣|HKD)?", cash,text,flags=re.I)
    for field, label in (("commission_bps",r"佣金|手續費|commission"),("slippage_bps",r"滑價|滑點|滑点|slippage")):
        def fee(m):
            set_once(spec,field,float(m[1]) * (100 if m[2]=="%" else 1))
            return " "
        text = re.sub(rf"(?:每邊|單邊)?(?:{label})\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(%|基點|基点|bps?)",fee,text,flags=re.I)
    return extract(text, spec,"max_drawdown_pct",
                   r"(?:最大回撤(?:上限|限制)?|回撤上限|max(?:imum)? drawdown)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%")


def scrub(text, filler):
    text = re.sub(r"(?:麻煩|請|请|幫我|帮我|助手|自動|歷史|模擬|回測|計算|研究|策略|驗證|提供|使用|進行|目標|設定|"
                  r"股票池|交易代號|代號|標的|組合|資料|數據|檔案|附件|上傳|檢查|市場|交易|和|與|及|以|的|從|用|"
                  r"\b(?:please|backtest|test|historical|simulate|use|with|for|of|and|portfolio|strategy|from|csv|the|data|attached)\b)",
                  " ", text, flags=re.I)
    if filler:
        text = re.sub(filler, " ", text, flags=re.I)
    return re.sub(r"[\s,，。；;:、!？?。()「」]+", " ", text).strip(" .")


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                             separators=(",",":")).encode()).hexdigest()


def _assumptions(spec,metrics):
    fees = (f"雙向均按成交額收取 {spec['commission_bps']:g} bps 佣金，另計 {spec['slippage_bps']:g} bps 滑價。"
            f"合計佣金及結算費 {metrics['commission']:,.2f}，滑價成本 {metrics['slippage_cost']:,.2f}。")
    margin = (f"初始及維持保證金為每張 {spec['initial_margin']:g} / {spec['maintenance_margin']:g}。"
              if "initial_margin" in spec else
              f"初始及維持保證金率為 {spec['initial_margin_pct']:g}% / {spec['maintenance_margin_pct']:g}%。")
    if spec["kind"] in ("options","futures"):
        rules = (f"每張每邊另收 {spec['fee_per_contract']:g}，到期每張收 {spec['settlement_fee']:g}。"
                 f"成交價差成本 {metrics['spread_cost']:,.2f}，轉倉 {metrics['roll_count']} 次。")
        if spec["kind"]=="options":
            rules += (f"保證金率僅適用於空腿。Greeks 採年化無風險利率 {spec['risk_free_pct']:g}% "
                      f"及股息率 {spec['dividend_yield_pct']:g}%。")
    else:
        rules = (f"調倉總曝險上限 {spec['gross_pct']:g}%，每股上限 {spec['max_position_pct']:g}%。"
                 f"預設年化借券費 {spec['borrow_bps']:g} bps、融資利率 {spec['funding_bps']:g} bps。"
                 f"合計借券費 {metrics['borrow_cost']:,.2f}，融資成本 {metrics['funding_cost']:,.2f}，"
                 f"股息收支 {metrics['dividend_cash']:+,.2f}。")
    return f"{fees}\n\n{margin}{rules}\n\n回撤停止門檻 {spec['max_drawdown_pct']:g}%，出現跳空時實際虧損可能超出門檻。"


def report(spec, nav, fills, warnings, protocol, title, *, statistics=None, **details):
    require(nav, "期間內沒有可驗證的行情。")
    initial = spec["initial_cash"]
    ending = nav[-1]["nav"]
    metrics = dict(initial_cash=initial, ending_nav=ending, return_pct=100 * (ending/initial - 1),
                   max_drawdown_pct=max(p["drawdown_pct"] for p in nav), trade_count=len(fills),
                   commission=sum(f.get("commission",0.) for f in fills),
                   slippage_cost=sum(f.get("slippage_cost",0.) for f in fills), **(statistics or {}))
    stored = {k:v for k,v in spec.items() if k not in ("targets","membership_csv")}
    if "targets" in spec:
        stored.update(signal_digest=digest(spec["targets"]), signal_count=len(spec["targets"]))
    msg = (f"### {title}\n\n{nav[0]['date']} 至 {nav[-1]['date']} · {len(nav)} 根行情 · {spec['currency']}\n\n"
           "| 起始資金 | 期末淨值 | 扣成本回報 | 最大回撤 | 成交筆數 |\n|---:|---:|---:|---:|---:|\n"
           f"| {initial:,.2f} | {ending:,.2f} | {metrics['return_pct']:+.2f}% | {metrics['max_drawdown_pct']:.2f}% | {len(fills)} |\n\n"
           + _assumptions(spec,metrics) + "\n\n" + "\n\n".join(warnings))
    payload = dict(type="lab_derivatives" if spec["kind"] in ("options","futures") else "lab_portfolio",
                   spec=stored, metrics=metrics, nav=nav, fills=fills, warnings=warnings, protocol=protocol,
                   start=nav[0]["date"], end=nav[-1]["date"], markdown=msg, summary=title,
                   execution_authorized=False, research_only=True, **details)
    fingerprint = digest(payload)
    return dict(payload, revision_id=fingerprint, id="HIST-"+fingerprint[:20])
