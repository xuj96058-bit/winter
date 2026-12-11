"""Public Invesco stock roster. A refresh adds a dated version; it never replaces a draft."""
from datetime import date
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen
import html
import json
import os
import re

ROOT = Path(__file__).resolve().parents[1] / 'data' / 'qqq_holdings'
PAGE = 'https://www.invesco.com/qqq-etf/en/about.html'
URL = ('https://dng-api.invesco.com/cache/v1/accounts/en_US/shareclasses/'
       'QQQ/holdings/fund?idType=ticker&interval=monthly&productType=ETF')
EQUITIES = {'Common Stock', 'American Depository Receipt', 'American Depository Receipt - NY'}
EXCLUDE = {'Currency', 'Currency Collateral', 'Synthetic Cash', 'Index Future'}

def _decode(raw):
    data = json.loads(raw)
    rows = data.get("holdings", [])
    if data.get("cusip") != "QQQ" or data.get("totalNumberOfHoldings") != len(rows):
        raise ValueError("持倉表並非完整的 QQQ 名單。")
    day = date.fromisoformat(data["effectiveBusinessDate"])
    if day > date.today():
        raise ValueError("持倉表日期晚於本機日期。")
    names = {}
    for row in rows:
        kind = row["securityTypeName"]
        if kind in EXCLUDE:
            continue
        if kind not in EQUITIES:
            raise ValueError(f"持倉表出現尚未核對的證券種類 {kind}。")
        symbol = row['ticker'].replace('.', '-')
        if (not re.fullmatch(r'[A-Z]{1,6}(?:-[A-Z])?', symbol)
                or symbol in names or row['currency'] != 'USD'
                or not row['issuerName'] or row['units'] <= 0):
            raise ValueError("持倉表的股票代碼、股數或幣別異常。")
        names[symbol] = html.unescape(row['issuerName'])
    if not 95 <= len(names) <= 110:
        raise ValueError("QQQ 持股數目異常，請核實資料來源。")
    return dict(as_of=day.isoformat(), source="Invesco QQQ", url=PAGE,
                symbols=sorted(names), names=names, excluded=len(rows)-len(names),
                sha256=sha256(raw).hexdigest())

def load_verified(key):
    if not isinstance(key,str) or not re.fullmatch(r'[0-9a-f]{64}',key):
        raise ValueError("名單版本不符。")
    raw = (ROOT / (key + ".json")).read_bytes()
    if sha256(raw).hexdigest() != key:
        raise ValueError("成分股名單有改動。請重新核實及生成新草稿。")
    return _decode(raw)

def load_current():
    return load_verified((ROOT/'current.txt').read_text(encoding="ascii").strip())

def _write(path, raw):
    with NamedTemporaryFile(dir=ROOT, delete=False) as f:
        f.write(raw)
    os.replace(f.name, path)

def _install(raw):
    snap = _decode(raw)
    ROOT.mkdir(parents=True,exist_ok=True)
    current = ROOT/'current.txt'
    if current.exists() and load_current()['as_of'] > snap['as_of']:
        raise ValueError("名單日期早於已保存版本，保留原來名單。")
    key = snap['sha256']
    _write(ROOT/(key+'.json'), raw)
    _write(current, key.encode("ascii"))
    return snap

def refresh():
    with urlopen(Request(URL,headers={'User-Agent':'Mozilla/5.0','Accept':'application/json'}),timeout=25) as r:
        raw = r.read(1_000_001)
    if len(raw)>1_000_000:
        raise ValueError("持倉表過大，請核對來源。")
    return _install(raw)
