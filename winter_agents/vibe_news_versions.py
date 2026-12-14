"""Immutable public headline versions observed by Winter's publisher collector."""
import json
import re

from early_winter_news.news_store import _signature
from . import vibe_news as news
from .investment_research import CIK_BY_SYMBOL


HOSTS = {
    "apple": ("apple.com",), "nvidia": ("nvidia.com",), "costco_ir": ("investor.costco.com",),
    **dict.fromkeys(("fed_monetary", "fed_scoos", "fed_z1", "fed_notes"), ("federalreserve.gov",)),
    **dict.fromkeys(("finra_news", "finra_notices"), ("finra.org",)),
    "sec_press": ("sec.gov",),
    **{"sec_" + symbol.lower(): ("sec.gov",) for symbol in CIK_BY_SYMBOL},
    "cftc_press": ("cftc.gov",), "state_street_signals": ("omny.fm", "statestreet.com", "omnycontent.com"),
    "bls_cpi": ("bls.gov",), "bls_employment": ("bls.gov",), "bea": ("bea.gov",),
    "ecb": ("ecb.europa.eu",), "eia": ("eia.gov",), "nbs": ("stats.gov.cn",), "pboc": ("pbc.gov.cn",),
    **dict.fromkeys(("cnbc_top", "cnbc_earnings", "cnbc_economy"), ("cnbc.com",)),
    "bbc_business": ("bbc.com", "bbc.co.uk"), "rthk_finance": ("rthk.hk",),
    "ft_global_economy": ("ft.com",), "hkex": ("hkex.com.hk", "hkexnews.hk"),
    "hkex_announcements": ("hkexnews.hk",), "hkma": ("hkma.gov.hk",),
    "apollo_daily_spark": ("apollo.com",), "ubs_cio": ("ubs.com",),
    "blackrock_bii": ("blackrock.com",), "jpm_guide": ("jpmorgan.com",),
}
TABLE = "winter_vibe_public_news_versions"
_FIELDS = ("source_id","source_name","source_kind","url","published_at","title","summary","content")
_SCHEMA = """CREATE TABLE IF NOT EXISTS winter_vibe_public_news_versions(
 source_id TEXT NOT NULL, url TEXT NOT NULL, observed_at TEXT NOT NULL,
 version_sha256 TEXT NOT NULL, public_json TEXT NOT NULL,
 PRIMARY KEY(source_id,url,observed_at))"""


def _project(raw):
    if not isinstance(raw, dict) or news._private(raw):
        return None
    sid = raw.get("source_id")
    if sid not in HOSTS:
        return None
    url = news._public(raw.get("url"))
    host = news._host(url)
    direct_pdf = (sid == "costco_ir" and re.fullmatch(
        r"https://s201\.q4cdn\.com/287523651/files/doc_news/"
        r"Costco-Wholesale-Corporation-Reports-[A-Za-z]+-Sales-Results-[0-9]{4}\.pdf", url))
    if direct_pdf and raw.get("supporting_url") != url:
        return None
    if not direct_pdf and (not url.startswith("https://") or not any(
            host == h or host.endswith("." + h) for h in HOSTS[sid])):
        return None
    b = {k:raw.get(k) or "" for k in _FIELDS}
    b["url"] = url
    if raw.get("supporting_url"):
        supporting = news._public(raw["supporting_url"])
        digest = raw.get("supporting_sha256", "")
        valid = sid == "costco_ir" and supporting.startswith("https://s201.q4cdn.com/287523651/files/doc_news/")
        if sid == "hkex_announcements":
            from .publisher_documents import HKEX_DOC
            valid = HKEX_DOC.fullmatch(url) and (supporting == url if url.endswith(".pdf") else re.fullmatch(
                re.escape(url.rsplit("/", 1)[0]) + r"/[0-9]{5,12}/[0-9]{12,17}\.pdf", supporting))
        if not valid or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid publisher attachment")
        b.update(supporting_url=supporting, supporting_sha256=digest)
    if (not all(isinstance(v,str) for v in b.values()) or not b["title"].strip()
            or len(b["title"])>5000 or len(b["summary"])+len(b["content"])>150000):
        raise ValueError("Invalid publisher evidence")
    news._stamp(b["published_at"], end=True)
    return b


def _put(db, b, when):
    stamp = news._stamp(when).isoformat(timespec="microseconds")
    digest = news._digest(b)
    last = db.execute(f"""SELECT observed_at,version_sha256 FROM {TABLE}
        WHERE source_id=? AND url=? ORDER BY observed_at DESC LIMIT 1""",
        (b["source_id"],b["url"])).fetchone()
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_news_expired_versions'").fetchone():
        key = news._digest([b["source_id"],b["url"]])
        expired = db.execute("SELECT observed_at,digest FROM daily_news_expired_versions WHERE source_key=?",
                             (key,)).fetchone()
        if expired and (not last or news._stamp(expired[0]) >= news._stamp(last[0])):
            if stamp < expired[0] or expired[1] == digest:
                return 0
            if stamp == expired[0]:
                raise ValueError("Conflicting observation at retention boundary")
            # An older leased row may still be present: the expired tail was the actual last version.
            last = None
            db.execute("DELETE FROM daily_news_expired_versions WHERE source_key=?",(key,))
    if last:
        if stamp < last[0] or (last[0]==stamp and last[1]!=digest):
            raise ValueError("Out-of-order or conflicting feed observation")
        if last[1]==digest:
            return 0
    db.execute(f"INSERT INTO {TABLE} VALUES(?,?,?,?,?)",
               (b["source_id"], b["url"], stamp, digest,
                json.dumps(b,ensure_ascii=False,sort_keys=True,separators=(",",":"))))
    return 1


def capture(db, rows, captured_at):
    """Call immediately before NewsStore.ingest on the same connection/transaction.

    On migration, seed the prior retained version only at its proven last_seen.
    Repeated identical fetches leave the version's first known timestamp intact.
    An A→B→A sequence creates three distinct observations rather than merging it.
    """
    stamp = news._stamp(captured_at)
    db.execute(_SCHEMA)
    count = 0
    for raw in rows:
        now = _project(raw)
        if not now:
            continue
        sid, url = now["source_id"], now["url"]
        known = db.execute(f"SELECT 1 FROM {TABLE} WHERE source_id=? AND url=? LIMIT 1",
                           (sid,url)).fetchone()
        if not known:
            old = db.execute("""SELECT content_hash,metadata_json,raw_metadata_json,last_seen
                         FROM article_sources WHERE source_id=? AND canonical_url=?""",(sid,url)).fetchone()
            if old:
                version, normalized, original, seen = old
                try:
                    previous = _project(json.loads(original))
                    if (previous and previous["source_id"]==sid and previous["url"]==url
                            and _signature(json.loads(normalized))==version and news._stamp(seen)<=stamp):
                        count += _put(db,previous,seen)
                except (ValueError, TypeError, KeyError):
                    # Never assign an earlier capture time when migration evidence is incomplete.
                    pass
        count += _put(db,now,stamp)
    return count


def read(db, reject):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone():
        return
    for sid, url, seen, digest, raw in db.execute(
            f"SELECT source_id,url,observed_at,version_sha256,public_json FROM {TABLE}"):
        try:
            b = _project(json.loads(raw))
            if (not b or digest != news._digest(b) or b["url"] != url or b["source_id"] != sid):
                raise ValueError("Changed feed version")
            pub=b["published_at"]
            body = " ".join(news._clean(b[k], 5000) for k in ("summary","content"))
            row = news._record("public_feed", sid, b["title"], body, url,
                               b["source_name"], pub, pub, seen, seen, digest,
                               precision="date" if len(pub)==10 else "timestamp")
            yield row
        except (KeyError,ValueError,TypeError,AttributeError,OverflowError):
            reject["invalid"] += 1
