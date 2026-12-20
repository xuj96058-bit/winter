"""Fetch public data only. No cookies, account headers, remote code or broker access."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests

HF = "https://huggingface.co"
SEC_DATA = "syncster-data/economic-data"
SEC_REV = "10990903244941e14a354db9882057f32968a2a7"
AUTO = "floyds1995/Auto-Index-Constituents-Tracker"
SP = "thuningxu/sp500nq100"
HK = "alo54/hong-kong-equity-analysis"
REVS = {
    AUTO: "78010247997057145e1d39f39ce53663d180fd73",
    SP: "1cc1de2770874293597a418b41b079e5337b260c",
    HK: "542c0e4073048a03fedab7bdd30fe4a67728e21c",
}
SEC_DIRS = (
    "financial_statements/sub",
    "financial_statements/num",
    "insider_transactions/submission",
    "insider_transactions/nonderiv_trans",
    "insider_transactions/reportingowner",
    "insider_transactions/deriv_trans",
    "form13f/coverpage",
    "form13f/submission",
    "form13f/infotable",
    "form13f/summarypage",
)


def digest(p, git=False):
    sha = hashlib.sha1() if git else hashlib.sha256()
    if git:
        sha.update(b"blob %d\0" % p.stat().st_size)
    with p.open("rb") as f:
        for block in iter(lambda: f.read(2**20), b""):
            sha.update(block)
    return sha.hexdigest()


def fetch(url, dest, *, limit=16_000_000, size=None, checksum=None):
    """Content is atomically published and verified even on resume."""
    if urlsplit(url).scheme != "https" or urlsplit(url).hostname not in {
        "github.com",
        "api.github.com",
        "raw.githubusercontent.com",
        "media.githubusercontent.com",
        "huggingface.co",
    }:
        raise ValueError("Unexpected data host")
    if (
        dest.is_file()
        and (size is None or dest.stat().st_size == size)
        and (not checksum or digest(dest, len(checksum) == 40) == checksum)
    ):
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(dest.parent).free < (size or limit) + 4 * 1024**3:
        raise OSError("Insufficient free disk space")
    temp = dest.with_name(dest.name + "." + uuid.uuid4().hex[:8] + ".part")
    for attempt in range(4):
        try:
            with requests.Session() as s:
                s.trust_env = False
                with s.get(
                    url, headers={"User-Agent": "WinterResearch/1.0"}, stream=True, timeout=(15, 100)
                ) as r:
                    if r.status_code != 200:
                        raise ValueError(f"HTTP {r.status_code}")
                    if r.url.split(":")[0] != "https":
                        raise ValueError("Redirect scheme")
                    with temp.open("wb") as out:
                        for chunk in r.iter_content(2**18):
                            if out.tell() + len(chunk) > (size or limit):
                                raise ValueError("Response too large")
                            out.write(chunk)
            if size is not None and temp.stat().st_size != size:
                raise ValueError("Short download")
            if checksum and digest(temp, len(checksum) == 40) != checksum:
                raise ValueError("Digest mismatch")
            temp.replace(dest)
            return
        except (OSError, ValueError, requests.RequestException) as err:
            if attempt == 3:
                raise ValueError(str(err) if type(err) is ValueError else type(err).__name__) from None
            time.sleep(2 ** (attempt + 1))
        finally:
            temp.unlink(missing_ok=True)


def batch(items, workers=3):
    failures = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(fetch, url, path, size=size, checksum=sha): path for url, path, size, sha in items
        }
        for i, f in enumerate(as_completed(futures), 1):
            try:
                f.result()
            except Exception as exc:
                failures.append(futures[f].name)
                print("failed", futures[f].parent.name, futures[f].name, str(exc)[:70], flush=True)
            if i % 10 == 0 or i == len(futures):
                print(f"checked {i}/{len(futures)}, failures: {len(failures)}", flush=True)
    if failures:
        raise ValueError(f"Incomplete batch: {len(failures)} files. Rerun to resume.")


def sec_items(raw, start=2006, download=True):
    for folder in SEC_DIRS:
        listing = raw / (folder.replace("/", "_") + ".list")
        if download:
            fetch(f"{HF}/api/datasets/{SEC_DATA}/tree/{SEC_REV}/sec/{folder}", listing)
        entries = json.loads(listing.read_bytes())
        if len(entries) < 40:
            raise ValueError("Short SEC file list")
        for obj in reversed(entries):
            path = obj["path"]
            if not re.fullmatch(
                "sec/" + folder + r"/(\d{4}q[1-4]|\d{2}[a-z]{3}\d{4}-\d{2}[a-z]{3}\d{4})\.parquet", path
            ):
                raise ValueError("Invalid SEC partition")
            if re.match(r"\d{4}q", Path(path).name) and int(Path(path).name[:4]) < start:
                continue
            if not 0 < obj["size"] <= 160_000_000 or not re.fullmatch("[0-9a-f]{64}", obj["lfs"]["oid"]):
                raise ValueError("Invalid SEC metadata")
            yield (
                f"{HF}/datasets/{SEC_DATA}/resolve/{SEC_REV}/{path}",
                raw / path,
                obj["size"],
                obj["lfs"]["oid"],
            )


def facts_items(raw, download=True):
    for d, n in (("submissions/filings", 92), ("companyfacts/facts", 420)):
        listing = raw / (d.split("/")[0] + ".list")
        if download:
            fetch(f"{HF}/api/datasets/{SEC_DATA}/tree/{SEC_REV}/sec/{d}", listing)
        data = json.loads(listing.read_bytes())
        if len(data) != n:
            raise ValueError("Incomplete SEC index")
        for item in reversed(data):
            path = item["path"]
            if (
                not re.fullmatch("sec/" + d + r"/part-\d{5}\.parquet", path)
                or not 0 < item["size"] < 25_000_000
            ):
                raise ValueError("Unexpected SEC index file")
            yield (
                f"{HF}/datasets/{SEC_DATA}/resolve/{SEC_REV}/{path}",
                raw / path,
                item["size"],
                item["lfs"]["oid"],
            )


def auto_items(raw, download=True):
    tree = raw / "auto_tree.json"
    if download:
        fetch(f"https://api.github.com/repos/{AUTO}/git/trees/{REVS[AUTO]}?recursive=1", tree)
    obj = json.loads(tree.read_bytes())
    if obj.get("truncated"):
        raise ValueError("Incomplete file tree")
    for e in obj["tree"]:
        path = e["path"]
        if re.fullmatch(
            r"us_data/raw_ohlcv/(parquet/[a-zA-Z0-9.\-]{1,18}\.parquet|ticker_aliases.csv|manifest.csv)",
            path,
        ):
            if not 0 < e["size"] < 5_000_000 or not re.fullmatch("[a-f0-9]{40}", e["sha"]):
                raise ValueError("Price file metadata")
            yield (
                f"https://raw.githubusercontent.com/{AUTO}/{REVS[AUTO]}/{path}",
                raw / path,
                e["size"],
                e["sha"],
            )


BARS_DATA = "Liangzhi-Li/quant-papers-vs-baselines-data"
BARS_REV = "79458172fb5190d72ab539e658e428c6810772f7"
PUB_REV = "78e6d243d30df70254f582239be84c1369c1297e"


def bars_items(raw, download=True):
    top = {
        "us": (
            "corp_actions.parquet",
            "membership.parquet",
            "daily_merged.parquet",
            "ticker_map.csv",
            "missing_members.csv",
        ),
        "us/build_alpaca": ("alpaca_daily.parquet",),
        "us_min": (
            "calendar.parquet",
            "symbol_map.csv",
            "events.csv",
            "MANIFEST_1m.csv",
            "MANIFEST_30m.csv",
        ),
        "us_min/qa": (
            "close_flags_1m.parquet",
            "close_flags_30m.parquet",
            "rth_counts_1m.parquet",
            "rth_counts_30m.parquet",
        ),
        "us_min/1m": (),
        "us_min/30m": (),
    }
    for d, names in top.items():
        listing = raw / ("price_" + d.replace("/", "_") + ".list")
        if download:
            fetch(f"{HF}/api/datasets/{BARS_DATA}/tree/{BARS_REV}/r3_data/{d}?limit=1000", listing)
        entries = json.loads(listing.read_bytes())
        if not names and len(entries) != {"us_min/1m": 210, "us_min/30m": 721}[d]:
            raise ValueError("Incomplete price catalog")
        for e in entries:
            path = e["path"]
            name = path.split("/")[-1]
            if names and name not in names:
                continue
            if (
                path != "r3_data/" + d + "/" + name
                or not names
                and not re.fullmatch(r"[A-Z0-9._~-]{1,22}\.parquet", name)
                or not 0 < e["size"] < 220_000_000
            ):
                raise ValueError("Invalid bar entry")
            checksum = e.get("lfs", e)["oid"]
            if not re.fullmatch("(?:[0-9a-f]{40}|[0-9a-f]{64})", checksum):
                raise ValueError("Missing file digest")
            yield (f"{HF}/datasets/{BARS_DATA}/resolve/{BARS_REV}/{path}", raw / path, e["size"], checksum)


def pub_items(raw, download=True):
    tree = raw / "pub.tree"
    if download:
        fetch(f"https://api.github.com/repos/Pubmarks/Datasets/git/trees/{PUB_REV}?recursive=1", tree)
    for e in json.loads(tree.read_bytes())["tree"]:
        path = e["path"]
        if re.fullmatch(r"data/stocks/[A-Z]{1,8}/combined\.csv", path) and 0 < e["size"] < 10_000_000:
            yield (
                f"https://raw.githubusercontent.com/Pubmarks/Datasets/{PUB_REV}/{path}",
                raw / "pub" / (path.split("/")[2] + ".csv"),
                e["size"],
                e["sha"],
            )


def pub_lfs(raw):
    for url, path, _, _ in pub_items(raw, download=False):
        if path.stat().st_size < 200:
            text = path.read_text("utf-8")
            match = re.fullmatch(
                r"version https://git-lfs.github.com/spec/v1\noid sha256:([0-9a-f]{64})\nsize (\d+)\s*",
                text,
            )
            if not match or not 0 < int(match[2]) < 5_000_000:
                raise ValueError("Invalid LFS pointer")
            yield (
                url.replace("raw.githubusercontent.com/", "media.githubusercontent.com/media/"),
                raw / "pubdata" / path.name,
                int(match[2]),
                match[1],
            )


def base(raw):
    files = {
        "th_ndx.csv": (SP, "nasdaq100_components_history.csv"),
        "th_spx.csv": (SP, "sp500_components_history.csv"),
        "auto_ndx.csv": (AUTO, "NDX100/Nasdaq 100 Historical Components & Changes.csv"),
        "auto_spx.csv": (AUTO, "SNP500/S&P 500 Historical Components & Changes.csv"),
        "hk.csv": (HK, "hk_market_5y.csv"),
    }
    for name, (repo, path) in files.items():
        url = f"https://raw.githubusercontent.com/{repo}/{REVS[repo]}/{quote(path)}"
        fetch(url, raw / name, limit=80_000_000)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("group", choices=["base", "us", "sec", "bars", "pub", "facts"])
    parser.add_argument("--from-year", type=int, default=2006, choices=range(2006, 2027))
    args = parser.parse_args()
    if args.group == "base":
        base(args.folder)
    elif args.group == "facts":
        batch(list(facts_items(args.folder)))
    elif args.group == "bars":
        batch(list(bars_items(args.folder)))
    elif args.group == "pub":
        batch(list(pub_items(args.folder)))
        batch(list(pub_lfs(args.folder)))
    elif args.group == "us":
        batch(list(auto_items(args.folder)))
    else:
        items = list(sec_items(args.folder, args.from_year))
        items.sort(key=lambda r: 0 if "2026q3" in r[0] or "01jun2026" in r[0] else 1)
        print("SEC public archive", len(items), sum(i[2] for i in items), flush=True)
        batch(items)
