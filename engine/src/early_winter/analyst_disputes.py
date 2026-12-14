"""Replay opposing, source-linked analyst reviews within one A1 research run.

Issue matching uses explicit bilingual rules. Unrecognised qualifiers stay in
the key. Only the two ordered logs own the state, never a note or a vote.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import re
import unicodedata

TOOL = "adjudicate_dispute"
GUIDE = (
    "Opposing reviews on the same subject, issue and period open a material dispute. "
    "Read both reviews. Obtain relevant additional E evidence and use reassess_analyst on a participant. "
    "A change of view or a research note alone cannot close a dispute. When can_adjudicate is true, "
    "use adjudicate_dispute with all listed review_ids and evidence_ids. Adopt a current review, "
    "cite a new [E#] in the rationale, explain the strongest objection and an observable reversal condition. "
    "If a dispute stays open, give no recommendations and explicitly describe each unresolved limitation "
    "in summary or no_opportunity_reason, e.g. 'D1 未決' or 'D1 unresolved'. Never count votes."
)


def _hash(obj):
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def _normal(value):
    return unicodedata.normalize("NFKC", value).strip().casefold()


_PERIODS = {
    "short": r"short[- ]term|短期", "long": r"long[- ]term|長期|长期",
    "next_quarter": r"next quarter|下一?季度?", "next_year": r"next year|明年",
    "past_year": r"last year|去年", "tomorrow": r"tomorrow|明天",
}


def _period(text):
    labels = set()

    def extract(m):
        n, unit = int(m[1]), m[2]
        if unit.startswith(("y", "年")):
            n, unit = n * 12, "months"
        elif unit.startswith(("m", "月", "個月", "个月")):
            unit = "months"
        elif unit.startswith(("trading", "交易")):
            unit = "sessions"
        else:
            unit = "days"
        labels.add(f"{n}{unit}")
        return " "

    text = re.sub(r"(?<!\d)(\d{1,3})\s*[- ]?(trading days?|days?|months?|years?|交易日|天|日|個月|个月|月|年)",
                  extract, text)
    for key, pattern in _PERIODS.items():
        text, count = re.subn(pattern, " ", text)
        if count:
            labels.add(key)
    years = re.findall(r"(?:fy\s*|財年|财年)?(?:19|20)\d{2}(?!\d)", text)
    for year in years:
        labels.add(year)
        text = re.sub(re.escape(year) + "年?", " ", text)
    return text, "+".join(sorted(labels)) or "current"


_TOPICS = (
    ("valuation",
     r"valuation bubble|price bubble|over[- ]?valued|under[- ]?valued|fairly valued|fair value|"
     r"expensive|overpriced|cheap|valuation|reasonably priced|估值泡沫|估值|定價過高|"
     r"定价过高|高估|低估|太貴|太贵|過貴|过贵|偏貴|偏贵|價格泡沫"),
    ("profit_cash_conversion",
     r"(?:profits?|earnings|income) (?:convert(?:ed)? (?:in)?to|translate(?:d)? (?:in)?to) cash(?: flow)?|"
     r"(?:盈利|利潤|利润|收益)(?:能否|是否|有否)?(?:已)?(?:轉化|轉為|轉成|转化|转为|变成)(?:為|为|成)?[現现]金(?:流)?"),
    ("income_adequacy", r"operating (?:income|profit) (?:sufficient|enough|adequate)|營業利潤(?:是否)?足夠"),
    ("pricing_power", r"pricing power|定價權|定价权|定價能力|定价能力"),
    ("moat", r"economic moat|moat|護城河|护城河"),
    ("revenue_growth", r"revenue growth|sales growth|收入增長|營收增長|营收增长|收入增长"),
    ("earnings_growth", r"earnings growth|profit growth|盈利增長|利潤增長|盈利增长|利润增长"),
    ("cash_flow", r"free cash flow|fcf|自由現金流|自由现金流"),
    ("gross_margin", r"gross margins?|毛利率"),
    ("operating_margin", r"operating margins?|營業利潤率|营业利润率"),
)


def _issue(review):
    subject = _normal(review["subject"])
    if review["scope"] == "company":
        subject = subject.lstrip("$")
        if subject in {"microsoft", "微軟", "微软", "microsoft corporation"}:
            subject = "msft"
    text, period = _period(_normal(review["question"]))
    text = re.sub(r"請問|请问|請|请|\b(?:please|could you|can you)\b", " ", text, flags=re.ASCII)
    alias = r"msft|microsoft(?: corporation)?|微軟|微软" if subject == "msft" else re.escape(subject)
    text = re.sub(r"(?<![a-z0-9])\$?(?:" + alias + r")(?![a-z0-9])(?:['’]s)?", " ", text)
    text = re.sub(r"\b(?:right now|now|today|currently|current|at present)\b|現時|现时|現在|现在|目前|當前|当前|今天",
                  " ", text, flags=re.ASCII)
    text = " ".join(re.sub(r"[?！!,，。、:;()]+", " ", text).strip(" .").split())
    topic, qualifier = "literal", text
    for name, pattern in _TOPICS:
        residue, count = re.subn(r"(?<![a-z])(?:" + pattern + r")(?![a-z])", " ", text)
        if not count:
            continue
        topic = name
        if name == "valuation":
            residue = re.sub(r"\b(?:stock|share|price|too high|too low|reasonable)\b|股價|股价|股票|"
                             r"是否存在|存在|過高|过高|偏高|過低|偏低|合理|泡沫", " ", residue, flags=re.ASCII)
        residue = re.sub(r"\b(?:is|are|does|did|has|have|a|an|the|of|at|in|for|on|its|there|"
                         r"whether|assess|evaluate)\b|是否有|是否|有沒有|有无|有否|是不是|的|嗎|吗|評估|分析",
                         " ", residue, flags=re.ASCII)
        qualifier = " ".join(residue.split())
        break
    # Persona default horizons describe their style. Compare the requested
    # time horizon and research cutoff, retaining persona horizons in history.
    return review["scope"], subject, topic, qualifier, period, str(review.get("as_of") or "")[:10]


def _ids(values, prefix):
    return (isinstance(values, list) and bool(values)
            and all(isinstance(v, str) and re.fullmatch(prefix + r"[1-9]\d*", v) for v in values)
            and len(set(values)) == len(values))


def _event(review, active):
    ids = review["evidence_ids"]
    supplied = review.get("supplied_evidence_ids", ids)
    if not _ids(supplied, "E") or not set(ids) <= set(supplied):
        return None
    prior = review.get("reassessment_of")
    new = []
    if prior:
        parent = active.get(prior)
        if not parent or parent["analyst"] != review["analyst"]:
            return None
        before = set(parent["supplied_evidence_ids"])
        new = [eid for eid in ids if eid not in before]
        if not new or not before.issubset(supplied) or review.get("new_evidence_ids", new) != new:
            return None
    return dict(review_id=review["review_id"], analyst=review["analyst"], signal=review["signal"],
                evidence_ids=ids, supplied_evidence_ids=supplied, reassessment_of=prior,
                new_evidence_ids=new, horizon_days=review.get("horizon_days"),
                review_sha256=_hash({k: review.get(k) for k in ("subject", "scope", "question",
                                    "reasoning", "confidence", "snapshot_hash", "as_of")}))


def _union(events, key="evidence_ids"):
    return list(dict.fromkeys(eid for event in events for eid in event[key]))


def _valid_ruling(ruling, row):
    if not isinstance(ruling, dict) or ruling.get("dispute_id") != row["dispute_id"]:
        return False
    try:
        return (row["can_adjudicate"] and ruling["review_sha256"] == _hash(row["history"])
                and ruling["review_ids"] == row["review_ids"] and ruling["evidence_ids"] == row["evidence_ids"]
                and ruling["adopt_review_id"] in row["active_review_ids"]
                and ruling["new_evidence_ids"] == row["new_evidence_ids"]
                and ruling["record_sha256"] == _hash({k:v for k,v in ruling.items() if k != "record_sha256"}))
    except (KeyError, TypeError, ValueError):
        return False


def evaluate(reviews, rulings=()):
    """Derive disputes in first-conflict order without modifying either log.

    Replaying a prefix preserves its IDs. A supplemental review cannot silently
    resolve a dispute. A later review reopens a ruling bound to an older prefix.
    """
    groups, disputes, seen = {}, [], set()
    for review in reviews:
        if (not isinstance(review, dict) or review.get("status") != "reviewed"
                or review.get("signal") not in ("bullish", "bearish", "neutral")
                or review.get("scope") not in ("company", "market")
                or not all(isinstance(review.get(k), str) and review[k].strip()
                           for k in ("analyst", "question", "subject"))
                or not _ids([review.get("review_id")], "R") or not _ids(review.get("evidence_ids"), "E")):
            continue
        rid = review["review_id"]
        if rid in seen:
            raise ValueError("duplicate_analyst_review_id")
        seen.add(rid)
        key = _issue(review)
        group = groups.setdefault(key, dict(active={}, history=[], baseline=0, participants=set()))
        active, history = group["active"], group["history"]
        event = _event(review, active)
        if not event:
            continue
        participants = group["participants"]
        prior = event["reassessment_of"]
        if "row" in group and event["signal"] == "neutral" and prior not in participants:
            # A new observer cannot resolve either side's disagreement.
            continue
        active.pop(event["reassessment_of"], None)
        opponents = [r["review_id"] for r in active.values() if r["analyst"] != event["analyst"]
                     and {r["signal"], event["signal"]} == {"bullish", "bearish"}]
        if opponents or prior in participants:
            participants.update([rid, *opponents])
        history.append(event)
        active[rid] = event
        if "row" not in group:
            if not opponents:
                continue
            group["baseline"] = len(history)
            group["row"] = dict(dispute_id=f"D{len(disputes)+1}", material=True, scope=key[0],
                                subject=key[1].upper() if key[0]=="company" else review["subject"],
                                issue=key[2], qualifier=key[3], period=key[4], as_of=key[5],
                                question=review["question"], opposing_review_ids=[opponents[0], rid],
                                first_conflict_at=len(history), history=history, ruling_history=[])
            disputes.append(group["row"])
        row = group["row"]
        baseline = group["baseline"]
        prior_ids = set(_union(history[:baseline], "supplied_evidence_ids"))
        rechecked = [r for r in active.values() if r["reassessment_of"] in participants]
        fresh = [eid for eid in _union(rechecked, "new_evidence_ids") if eid not in prior_ids]
        row.update(status="open", resolution=None, review_ids=[r["review_id"] for r in history],
                   active_review_ids=[k for k in active if k in participants], evidence_ids=_union(history),
                   new_evidence_ids=fresh, can_adjudicate=bool(fresh))
        for ruling in rulings:
            if _valid_ruling(ruling, row):
                row["ruling_history"].append(ruling)
                row.update(status="resolved", resolution=ruling, can_adjudicate=False)
                group["baseline"] = len(history)
                break
    return deepcopy(disputes)


def definition(rows):
    eligible = [row["dispute_id"] for row in rows if row["can_adjudicate"]]
    if not eligible:
        return None
    from .workbench.task_tools import _definition, _list_schema, _text_schema
    return _definition(TOOL, "A1 adjudicates after cited new evidence and reassessment. Supply ALL review_ids and "
                       "evidence_ids in this dispute. Adopt one active review. Cite fresh [E#] in rationale. "
                       "Explain contrary evidence in counterargument and an observable condition in reconsider_if.",
                       {"dispute_id": {"type":"string", "enum":eligible},
                        "review_ids": _list_schema(_text_schema(20), 120),
                        "adopt_review_id": _text_schema(20),
                        "evidence_ids": _list_schema(_text_schema(20), 240),
                        "rationale": _text_schema(600), "counterargument": _text_schema(400),
                        "reconsider_if": _text_schema(300)})


def sync_notes(rows, notes):
    """Project each open/reopen and adjudication once via the idempotent note store."""
    for row in rows:
        history, index = row["history"], row["first_conflict_at"]
        for ruling in [*row["ruling_history"], None]:
            if index > len(history):
                break
            ids = " / ".join(row["opposing_review_ids"])
            gap = notes.record_note("gap",
                f"{row['dispute_id']} · {row['subject']} · {ids} 多空分歧未決。"
                f"核對雙方證據、假設及期限，補證覆核後再裁決。版本 {history[index-1]['review_id']}。",
                evidence_ids=_union(history[:index]), instruments=[row["subject"]] if row["scope"]=="company" else [])
            if not ruling:
                break
            notes.record_note("resolution",
                f"{row['dispute_id']} · A1 採納 {ruling['adopt_review_id']}。{ruling['rationale']}"
                f" 改判條件 {ruling['reconsider_if']}", status="resolved", decision="view_change",
                evidence_ids=ruling["evidence_ids"], supersedes=[gap["id"]])
            index = len(ruling["review_ids"]) + 1


def adjudicate(args, reviews, evidence, rulings, notes=None):
    """Append an A1 decision for the exact, independently supplemented dispute version."""
    from .workbench.task_store import clean
    from .workbench.task_tools import _validate
    reviews = list(reviews)
    rows = evaluate(reviews, rulings)
    tool = definition(rows)
    if not tool:
        raise ValueError("dispute_requires_cited_reassessment")
    try:
        _validate(args, tool["parameters"])
    except (TypeError, ValueError):
        raise ValueError("invalid_dispute_adjudication") from None
    row = next(r for r in rows if r["dispute_id"] == args["dispute_id"])
    for key, prefix in (("review_ids","R"), ("evidence_ids","E")):
        if not _ids(args[key], prefix) or set(args[key]) != set(row[key]):
            raise ValueError("dispute_requires_all_current_references")
    if args["adopt_review_id"] not in row["active_review_ids"]:
        raise ValueError("dispute_requires_active_review")
    fields = [args[k].strip() for k in ("rationale", "counterargument", "reconsider_if")]
    if (clean(args) != args or len(set(fields)) != 3
            or any(len(re.sub(r"\[[ER]\d+\]|\W|_", "", f)) < 4 for f in fields)):
        raise ValueError("dispute_requires_distinct_explanations")
    for field in fields:
        if any(ref not in row["evidence_ids"] + row["review_ids"]
               for ref in re.findall(r"(?<![A-Za-z0-9])([ER]\d+)(?![A-Za-z0-9])", field)):
            raise ValueError("unknown_dispute_reference")
    hashes = {}
    for eid in row["evidence_ids"]:
        source = evidence.get(eid)
        if not isinstance(source, dict) or source.get("id") != eid or "data" not in source:
            raise ValueError("dispute_missing_evidence")
        digest = _hash(source["data"])
        if source.get("sha256") != digest:
            raise ValueError("dispute_changed_evidence")
        hashes[eid] = digest
    fresh = set(row["new_evidence_ids"])
    previous = {digest for eid,digest in hashes.items() if eid not in fresh}
    citations = set(re.findall(r"\[(E\d+)\]", fields[0]))
    if not any(hashes[eid] not in previous for eid in citations & fresh):
        raise ValueError("dispute_requires_novel_cited_evidence")
    ruling = dict(args, actor="A1", review_ids=row["review_ids"], evidence_ids=row["evidence_ids"],
                  new_evidence_ids=row["new_evidence_ids"], evidence_sha256=hashes,
                  review_sha256=_hash(row["history"]))
    ruling["record_sha256"] = _hash(ruling)
    if notes is not None:
        sync_notes(evaluate(reviews, [*rulings, ruling]), notes)
    rulings.append(ruling)
    return dict(status="resolved", resolution=deepcopy(ruling), dispute_id=row["dispute_id"])


def validate_submission(args, rows):
    pending = [r for r in rows if r["material"] and r["status"] != "resolved"]
    if not pending:
        return
    if args.get("recommendations"):
        raise ValueError("unresolved_material_dispute")
    text = "\n".join(str(args.get(k) or "") for k in ("summary", "no_opportunity_reason"))
    limitation = r"(?:尚?未決|尚?未解決|尚?未解|尚無定論|尚?未裁決|尚待核實|未决|未解决|unresolved\b|remains? open\b)"
    for row in pending:
        did = rf"(?<![A-Za-z0-9]){re.escape(row['dispute_id'])}(?![A-Za-z0-9])"
        if not re.search(did + r"[\s\]】:*：,，\-·]*" + limitation, text, re.I):
            raise ValueError("dispute_requires_explicit_limitation")


def summary(rows, t):
    if not rows:
        return ""
    def plain(value):
        return re.sub(r"([\\[\]\x60*_<>|])", r"\\\1", " ".join(value.split()))
    lines = ["### " + t("多空分歧與裁決", "Opposing reviews and decisions")]
    for row in rows:
        labels = {"bullish": t("看多", "bullish"), "bearish": t("看空", "bearish"),
                  "neutral": t("中性", "neutral")}
        actors = ", ".join(r["review_id"] + " " + labels[r["signal"]] for r in row["history"])
        title = f"{row['dispute_id']} · {plain(row['subject'])} · {actors}"
        ruling = row["resolution"]
        subject = plain(row["question"])
        if ruling is None:
            lines.append(f"- **{title}** " + t("未決。雙方結論不同，尚不能據此提出行動建議。",
                                             "Unresolved. Opposing views limit any action recommendation. ") + subject)
        else:
            lines.append(f"- **{title}** {subject} " + t("A1 採納 ", "A1 adopted ") + ruling["adopt_review_id"] +
                         " · " + plain(ruling["rationale"]) + " " + t("反方依據為 ", "Counterargument — ") +
                         plain(ruling["counterargument"]) + " " + t("改判條件為 ", "Reconsider if ") +
                         plain(ruling["reconsider_if"]))
    return "\n\n".join(lines)
