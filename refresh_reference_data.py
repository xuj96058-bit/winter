"""Refresh optional equity symbol/name lookups in this installation's local data directory."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime
import io
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
HKEX_URL = "https://www.hkex.com.hk/chi/services/trading/securities/securitieslists/ListOfSecurities_c.xlsx"


def hk_names(stream):
    from opencc import OpenCC
    from openpyxl import load_workbook

    convert = OpenCC("t2s").convert
    names = {}
    with closing(load_workbook(stream, read_only=True, data_only=True)) as workbook:
        sheet = workbook.active
        sheet.reset_dimensions()
        rows = iter(sheet.values)
        if next(rows)[0] != "證券名單":
            raise ValueError("Unexpected HKEX workbook title")
        published = datetime.strptime(next(rows)[0].split()[-1], "%d/%m/%Y").date()
        header = next(rows)
        required = ("股份代號", "股份名稱", "分類", "次分類", "交易貨幣")
        if tuple(header[i] for i in (0, 1, 2, 3, 16)) != required:
            raise ValueError("Unexpected HKEX workbook columns")
        for row in rows:
            if len(row) < 17 or row[2] != "股本" or row[3] not in {"股本證券(主板)", "股本證券(創業板)"}:
                continue
            code, name, currency = row[0], row[1], row[16]
            if not re.fullmatch(r"\d{5}", str(code)) or not name or code in names:
                raise ValueError("Invalid or duplicate HKEX security")
            entry = {"name": name}
            simplified = convert(name)
            if simplified != name:
                entry["simplified"] = simplified
            if currency == "RMB":
                entry["currency"] = currency
            elif len(row) > 17 and row[17]:
                entry["rmb_counter"] = row[17]
            names[code] = entry
    if len(names) < 1000 or any(names.get(i["rmb_counter"], {}).get("currency") != "RMB"
                                for i in names.values() if "rmb_counter" in i):
        raise ValueError("Incomplete HKEX list or missing RMB counter")
    return {"source": HKEX_URL, "as_of": published.isoformat(), "issuers": names}


def refresh_hk():
    maximum = 16 * 1024 * 1024
    with urlopen(Request(HKEX_URL, headers={"User-Agent": "Winter-Research/1.0"}), timeout=30) as response:
        body = response.read(maximum + 1)
    if len(body) > maximum:
        raise ValueError("HKEX workbook exceeds the size limit")
    snapshot = hk_names(io.BytesIO(body))
    dest = ROOT / "data/reference/hk_equity_names.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf8", dir=dest.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(snapshot, handle, ensure_ascii=False)
        except BaseException:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(dest)
    finally:
        temporary.unlink(missing_ok=True)
    print("HKEX:", len(snapshot["issuers"]), "equity counters, as of", snapshot["as_of"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("market", choices=["hk", "us"])
    args = parser.parse_args()
    if args.market == "hk":
        refresh_hk()
    else:
        import runtime
        runtime.configure()
        from early_winter_news.sec_universe import refresh_universe
        universe = refresh_universe(ROOT / "engine/modules/news/data/sec_universe.json")
        print("US:", len(universe["members"]), "index members / SEC ticker mappings")
    print("Restart Winter to reload the updated local directory.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, IndexError, StopIteration) as exc:
        raise SystemExit(f"Reference update failed: {exc}") from None
