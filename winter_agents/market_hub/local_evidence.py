"""Read-only Market Hub adapters for Winter's public observations and dated consensus."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from .. import evidence_consensus_archive as archive
from .. import evidence_market as market


KEYS = {
    "off_exchange": "美股場外成交及賣空成交量",
    "borrow": "指示借券費率與數量",
    "estimates": "季度及年度每股盈利預期",
    "earnings": "業績日曆與已公布每股盈利",
    "consensus_archive": "業績公布前的一致預期存檔",
    "execution_spreads": "交易所執行價差月報",
}

# Date of the observation, intentionally distinct from the time Winter could read it.
_SOURCES = {
    "off_exchange": (
        ("finra",), "FINRA TRF", "o.period",
        "按交易日統計場外成交與賣空股數。無法由此推算未平倉空倉或各暗池成交。",
    ),
    "borrow": (
        ("ib", "borrow"), "IBDesk / ChartExchange · IBKR", "substr(o.period,1,10)",
        "按來源變更日列示，費率為年化基點。單一券商的指示數量不保證可借。",
    ),
    "estimates": (
        ("fc",), "Nasdaq", "substr(b.stamp,1,10)",
        "日期為本機接收日，預測財期另見 period。每股盈利以美元計，保留各財期最近可見的一版。",
    ),
    "earnings": (
        ("nasdaq", "eps"), "Nasdaq", "coalesce(json_extract(o.detail,'$.reported_date'),"
        "json_extract(o.detail,'$.scheduled_date'))",
        "按公布日或排期日列示。預期與實績為事後取得，不能當作公布前已知的一致預期。",
    ),
    "execution_spreads": (
        ("nyse", "605"), "NYSE / Cboe BZX · Rule 605", "date(o.period||'-01','+1 month','-1 day')",
        "日期為月末。按交易所、訂單類型與規模分組的已成交價差，不能代替即時買賣報價。",
    ),
}
_ARCHIVE_NOTE = "按原文件刊登日列示。資料事後收錄，僅供回顧。保留各版本及原會計口徑。"


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("查詢時間須包含時區。")
    return value.astimezone(UTC)


def _stamp(raw):
    return _utc(datetime.fromisoformat(raw)).isoformat(timespec="microseconds")


def _files(root):
    root = Path(root).resolve()
    path = root / "data/evidence_market/public.sqlite3"
    wal = path.with_name(path.name + "-wal")
    for item in (path, wal, path.with_name(path.name + "-shm")):
        if item.is_symlink() or not item.resolve().is_relative_to(root):
            raise ValueError("資料檔案路徑不安全。")
    return path, wal


def _version(file):
    try:
        stat = file.stat()
        return stat.st_ino, stat.st_size, stat.st_mtime_ns
    except FileNotFoundError:
        return None


@contextmanager
def _read_path(path, wal):
    # SQLite can create or change a -shm even in mode=ro. For a WAL database, let
    # SQLite rebuild its index only on a private copy. immutable=1 would miss the WAL.
    with path.open("rb") as stream:
        wal_mode = stream.read(20)[18:20] == b"\x02\x02"
    if not wal_mode and not wal.exists():
        yield path
        return
    with TemporaryDirectory(prefix="winter-read-") as directory:
        before = _version(path), _version(wal)
        copy = Path(directory) / path.name
        shutil.copyfile(path, copy)
        if before[1]:
            shutil.copyfile(wal, copy.with_name(wal.name))
        if before != (_version(path), _version(wal)):
            raise ValueError("資料正在更新，請稍後重試。")
        yield copy


@contextmanager
def _reader(root):
    path, wal = _files(root)
    if not path.is_file():
        yield None
        return
    with _read_path(path, wal) as local:
        with closing(sqlite3.connect(local.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.create_function("utc_stamp", 1, _stamp)
            db.execute("BEGIN")
            yield db


def _select(db, key, cutoff, symbol=None, limit=None):
    """Pick the last complete batch per scope, then the latest version per observation."""
    feeds, _, day, _ = _SOURCES[key]
    params = [*feeds, cutoff.isoformat(timespec="microseconds")]
    condition = ""
    if symbol:
        condition = "WHERE o.sym=?"
        params.append(symbol)
    # FINRA and venue reports key their scope by day/month, so the latest
    # complete batch already includes at most one row per observation.
    rank = "1"
    if key in ("borrow", "earnings"):
        rank = """row_number() OVER (PARTITION BY b.feed,o.sym,o.metric,o.period
                                     ORDER BY b.stamp DESC,b.id DESC)"""
    output = "count(*),count(DISTINCT sym),min(day),max(day),max(stamp)"
    tail = ""
    if limit is not None:
        output = "*"
        tail = "ORDER BY day DESC,stamp DESC,period DESC,batch_id DESC,sym,metric LIMIT ?"
        params.append(limit)
    return db.execute(f"""
        WITH receipts AS MATERIALIZED (
            SELECT id,feed,scope,raw_hash,utc_stamp(received) stamp
            FROM batch WHERE feed IN ({','.join('?' for _ in feeds)})
        ), visible AS (
            SELECT *,row_number() OVER (PARTITION BY feed,scope ORDER BY stamp DESC,id DESC) revision
            FROM receipts WHERE stamp<=?
        ), observations_at_cutoff AS (
            SELECT o.*,b.stamp,b.raw_hash,b.feed,{day} day,{rank} choice
            FROM visible b JOIN observations o ON o.batch_id=b.id AND b.revision=1
            {condition}
        )
        SELECT {output} FROM observations_at_cutoff
        WHERE choice=1 AND day<=substr(stamp,1,10) {tail}
    """, params)


def _record(row, key, cutoff):
    detail = json.loads(row["detail"])
    identity = [row["sym"], row["period"], row["metric"], detail]
    if market._digest(identity) != row["digest"] or not isinstance(detail, dict):
        raise ValueError("本機市場觀察值校驗失敗。")
    if any(type(v) not in (str, bool, int, float, type(None)) for v in detail.values()):
        raise ValueError("本機市場觀察值格式有誤。")
    stamp = datetime.fromisoformat(row["stamp"])
    if key == "borrow" and _utc(datetime.fromisoformat(row["period"])) > stamp:
        raise ValueError("借券變更時間晚於接收時間。")
    if "basis" in detail:
        detail["source_basis"] = detail.pop("basis")
    if key == "borrow":
        detail["locate_confirmed"] = False
        detail["historical_only"] = row["feed"] != "ib" or cutoff > stamp + timedelta(hours=24)
    return {
        **detail, "symbol": row["sym"], "day": row["day"], "period": row["period"],
        "provider": market.FEEDS[row["feed"]], "received_at": row["stamp"],
        "metric": row["metric"], "source_sha256": row["raw_hash"], "batch_id": row["batch_id"],
        "basis": _SOURCES[key][3], "retrospective_only": key == "earnings" or row["feed"] == "borrow",
        "point_in_time_verified": False, "trade_approved": False, "execution_approved": False,
    }


def _archived(root, cutoff, symbol=None):
    rows = archive.observations(root, symbol=symbol, known_at=cutoff)
    for row in rows:
        row.update(day=row["published_date"], source_basis=row["basis"], basis=_ARCHIVE_NOTE,
                   source_sha256=row["source_hash"], execution_approved=False)
    return sorted(rows, key=lambda row: (row["day"], row["period"]), reverse=True)


def fetch(root: Path, key: str, symbol: str | None, cutoff: datetime, limit: int) -> list[dict]:
    """Read the latest records actually received by cutoff. An empty symbol selects all."""
    if key not in KEYS or type(limit) is not int or not 1 <= limit <= 10000:
        raise ValueError("資料類別或筆數上限有誤。")
    cutoff = min(_utc(cutoff), datetime.now(UTC))
    ticker = symbol.strip().upper().removeprefix("US.") if symbol else None
    if symbol and not ticker:
        raise ValueError("請提供有效的股票代號。")
    try:
        if key == "consensus_archive":
            return _archived(root, cutoff, ticker)[:limit]
        with _reader(root) as db:
            if db is None:
                return []
            return [_record(row, key, cutoff) for row in _select(db, key, cutoff, ticker, limit)]
    except (OSError, sqlite3.Error) as exc:
        raise ValueError("本機市場資料暫時無法讀取。") from exc


def inventory(root: Path) -> list[dict]:
    """Return coverage without reading the network or advancing collection cursors."""
    now = datetime.now(UTC)
    summaries = {}
    errors = set()
    try:
        with _reader(root) as db:
            if db is not None:
                for key in _SOURCES:
                    try:
                        summaries[key] = tuple(_select(db, key, now).fetchone())
                    except sqlite3.Error:
                        errors.add(key)
    except (ValueError, OSError, sqlite3.Error):
        errors.update(_SOURCES)
    try:
        rows = _archived(root, now)
        if rows:
            summaries["consensus_archive"] = (
                len(rows), len({r["symbol"] for r in rows}), rows[-1]["day"], rows[0]["day"],
                max(r["received_at"] for r in rows),
            )
    except (OSError, ValueError):
        errors.add("consensus_archive")
    result = []
    for key, label in KEYS.items():
        _, provider, _, note = _SOURCES.get(key, ((), "FactSet / Tesla IR", "", _ARCHIVE_NOTE))
        count, symbols, start, end, stamp = summaries.get(key, (0, 0, "", "", ""))
        if key in errors:
            note = "讀取或校驗失敗，請檢查本機資料。" + note
        elif not count:
            note = "尚無可見資料。" + note
        result.append(dict(key=key, label=label, provider=provider, rows=count, symbols=symbols,
                           start=start or "", end=end or "", as_of=stamp or "", note=note))
    return result
