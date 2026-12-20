"""Service boundary for the sealed local research plan and per-use development reservations."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import runtime

from ..alpha_lab import identity, protocol, registry, service
from ..continuous import samples
from ..settlement_review import core
from ..strategy_rsi import journal
from . import clearing_history, experiments, factor_book, portfolio, predict, tape
from .filings_base import file_sha

KIND = "portfolio_research"
VERSION = "winter-11.0"
PACK_HASH = "b1c21b21c1a417b81f7581c64a97e2043e1c758e33380e33739264814d201103"
SOURCES_HASH = "19d795c06e89a46bb7cda71e110901370fbedc8f89b0c6fefb6fd448301faa3a"
WINDOWS = ("primary", "daily", "legacy", "early")
LABELS = dict(primary="主開發期", daily="較短暖機期", legacy="較早時期", early="早期資料")
LIMITS = dict(research_only=True, execution_authorized=False, paper_orders=False, cloud=False, post_hoc=True,
              independent_release=False, promotion_allowed=False, allow_witness=False, allow_short_orders=False)


def folder():
    root = runtime.storage_root().resolve()
    p = root/"data"/"strategy_rsi"/"phase11"
    if p.resolve() != p:
        raise ValueError("本機研究資料位置無效。")
    return p


def pack():
    return folder()/"input"


def engine_hash():
    here = Path(__file__).resolve().parent
    parent = here.parent
    files = [*here.glob("*.py"), *(parent/"quant_science").glob("*.py")]
    files += [parent/k for k in ("chan_structure.py", "strategy_rsi/signals.py", "strategy_rsi/higher.py",
              "strategy_rsi/machine.py", "quant_papers.py", "vibe_factor_worker.py", "strategy_rsi/journal.py",
              "lab_data_sources.py", "lab_data_calendar.py", "evidence_forward_cost.py")]
    deps = {p.relative_to(parent).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(files) if p.name not in ("console.py", "views.py", "console_detail.py")}
    return protocol.digest(dict(code=deps, selection_and_settlement=core.engine_hash()))


def policy():
    return dict(capital_usd=100000, ledger="次一交易日開盤成交，前收市才可下達指令。倒數第二天收市要求清倉。",
                model_rules=portfolio.rules(), models=predict.TITLES, accounts=list(experiments.ARMS),
                scenarios={k:list(v) for k,v in experiments.CASES.items()},
                transaction_cost="前二十日美元成交額、對數波動與買賣差價。雙倍摩擦、四分一流動性為各自獨立路徑。",
                settlement="嚴格情境無券商入帳證據不得動用。條件為現金加五、股份加二交易日及保留零碎。"
                           "外部接續股須至少二十一個同身分已過交易日，未核對者凍結。不得新增買入。",
                actions_sha256=protocol.digest(clearing_history.catalog()), factor_inventory=factor_book.BOOK_SHA,
                features="合資格成分收市時計算、原生模型最初訓練期後凍結。外部因子按十日一次、260 日歷史上限，"
                         "截面百分位同組等權，須至少三分一可用，不看績效挑因子。三項每股比率只觀察。",
                learning="原有公式、十日持有期標籤及費率不變。每折只採測試前空出一個交易日以前已成熟的結果。"
                         "原池全量訓練和通過公式的子群訓練各一個，評分後只允許正分。",
                primary="X/regime", reference=["D/fixed", "X/fixed", "A/fixed"],
                scope="四段均為已見開發樣本。按前一收市市況配對，二十階 HAC 只描述誤差。"
                      "禁止以補充結果改寫過往失敗、突破試驗限制或視作獨立樣本。預先固定處理，所有結果保留。",
                risk="零市場 β 多空因子只測暴露。長倉只驗證相對指定基準的行業與 β，另列實際持倉偏離。",
                trials="帳戶、診斷、因子、校準、訓練及欄位檢查均累計。失敗者保留已登記的預留上限。",
                separate_fixtures="以已知事件前一開盤或已確認最後交易日開盤強制持倉，事後測試不產生策略績效。")


def describe(key, doc):
    if key not in WINDOWS:
        raise ValueError("未登記的歷史窗口。")
    core.check_source(doc, [])
    cfg = doc["config"]
    names = sorted(set(doc["registration"]["names"])-set(doc["registration"]["witness"]))
    if cfg["mode"] != "daily" or cfg["horizon"] != 10 or len(names) != 154:
        raise ValueError("原始開發期或選股時鐘不符。")
    return dict(id=doc["id"], signature=doc["signature"], title=LABELS[key],
                start=cfg["start"], end=cfg["end"], protected_from=doc["registration"]["selection"]["protected_from"],
                first_scored=doc["days"][0], sessions=len(doc["days"]), folds=cfg["folds"],
                train_days=cfg["train_days"], count=len(names), names_hash=protocol.digest(names),
                witness_excluded=len(doc["registration"]["witness"]), settlement_only=tape.successors(names, doc["days"]),
                snapshot=doc["coverage"]["version"], original_features=doc["coverage"]["features"])


def make_plan(sources, directory, tick=lambda: None):
    if set(sources) != set(WINDOWS):
        raise ValueError("缺少歷史窗口。")
    factor_book.load(directory)
    files = {p.name: file_sha(p, tick) for p in sorted(Path(directory).iterdir()) if p.is_file()}
    if protocol.digest(files) != PACK_HASH or protocol.digest({
            k: {field: sources[k][field] for field in ("id", "signature")} for k in WINDOWS}) != SOURCES_HASH:
        raise ValueError("研究來源未對應已核定的公開資料與四段歷史。")
    return dict(kind=KIND, version=VERSION, **LIMITS, rules=policy(), engine=engine_hash(),
                files=files, windows={k: describe(k, sources[k]) for k in WINDOWS})


def read_plan():
    path = folder()/"plan.json"
    if not path.is_file() or path.resolve() != path or path.stat().st_size > 200_000:
        raise ValueError("找不到本機鎖定的歷史研究方案。")
    raw = path.read_bytes()
    doc = json.loads(raw)
    if (doc.get("kind") != KIND or doc.get("version") != VERSION or set(doc.get("windows", {})) != set(WINDOWS)
            or protocol.digest(doc.get("files")) != PACK_HASH
            or protocol.digest({k:{f: doc["windows"][k].get(f) for f in ("id", "signature")} for k in WINDOWS}) != SOURCES_HASH
            or any(doc.get(k) is not v for k, v in LIMITS.items())
            or protocol.digest(doc.get("rules")) != protocol.digest(policy())):
        raise ValueError("研究版本、限制或方案不符合固定規則。")
    return doc, hashlib.sha256(raw).hexdigest()


def check(key, expected=None, *, tick=lambda: None):
    plan, digest = read_plan()
    if key not in WINDOWS or (expected and digest != expected) or plan["engine"] != engine_hash():
        raise ValueError("登記的研究窗口、程式或方案指紋不一致。")
    win = plan["windows"][key]
    source = registry.read(win["id"])
    if describe(key, source) != win:
        raise ValueError("歷史研究來源不一致。")
    folder0 = pack()
    if folder0.resolve() != folder0 or not plan["files"] or {p.name for p in folder0.iterdir()} != set(plan["files"]):
        raise ValueError("研究用申報與目錄資料包不完整。")
    for k, value in plan["files"].items():
        target = folder0/k
        if target.resolve() != target or target.parent != folder0 or not target.is_file() or file_sha(target, tick) != value:
            raise ValueError("本機申報版本或指紋不符。")
    factor_book.load(folder0)
    return source, plan, digest


def reserve(rid, doc, win):
    """Atomically reject collisions, including ticker aliases, before opening a quote or any training row."""
    root = service.market_root()
    cal = core.use_boundary(doc, root)
    reg = doc["registration"]
    names = sorted(set(reg["names"])-set(reg["witness"]))
    lo, hi = win["protected_from"], cal[-1]
    aliases = identity.aliases(root, lo, hi)
    def keys(names0):
        return {k for sym in names0 for k in identity.keys(sym, aliases)}
    ordinary, witness, settlement = keys(names), keys(reg["witness"]), keys(win["settlement_only"])
    if not ordinary or (ordinary | settlement) & witness or (ordinary & settlement):
        raise ValueError("接續代號、開發組或保留組的歷史身分有衝突。")
    all_keys = ordinary | settlement
    with journal.connection() as con:
        con.execute("BEGIN IMMEDIATE")
        samples.sync(con)
        for row in samples.rows(con):
            if row["role"] in protocol.ALLOW or row["hi"] < lo or row["lo"] > hi:
                continue
            sym = protocol._key(row["symbol"])
            if sym and identity.keys(sym, aliases) & all_keys:
                raise ValueError("與其他保留樣本重疊，不可讀取。")
        for symbol in sorted(all_keys):
            samples._append(con, rid, symbol, lo, hi, "alpha_dev")
        got = {r[0] for r in con.execute(
            "SELECT symbol FROM a3_external WHERE run=? AND role='alpha_dev' AND lo=? AND hi=?", (rid, lo, hi))}
        if got != all_keys:
            raise ValueError("歷史樣本用途與開發登記不吻合。")
    receipt = dict(coverage_start=lo, coverage_end=hi, names=len(names), development_keys=len(ordinary),
                   settlement_only=win["settlement_only"], settlement_keys=len(settlement),
                   protected_keys=len(witness), excluded_names=len(reg["witness"]),
                   credential_free=True, witness_quotes=0, hash=protocol.digest(sorted(all_keys)))
    return cal, names, receipt


def budget(win):
    # Conservative reservation for interrupted attempts. Successful stages reconcile the actual schedule.
    fits = len(predict.MODELS) * (1 + 2*win["folds"]*(128+1))
    snapshots = 11 * (7*3 + 2*27)
    return 606 + fits + snapshots + 4*len(experiments.ARMS) + 4*17*6 + 14*2 + 41*2 + 2 + 1
