"""Match HKEX ordinary-equity short names against a dated local exchange directory."""
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata


_DIRECTORY = Path(__file__).resolve().parents[1] / "data/reference/hk_equity_names.json"
_BUNDLED_DIRECTORY = Path(__file__).resolve().parents[1] / "config/hk_equity_names.json"
# Common brand names whose official stock short name also contains a corporate suffix.
# Other names are matched as published. Dropping every corporate suffix creates
# false equity targets for ordinary phrases such as "金融" and "能源".
_BRANDS = {
    "00005": ("匯豐", "汇丰"),
    "00700": ("騰訊", "腾讯"),
    "01810": ("小米",),
    "09618": ("京東", "京东"),
    "09888": ("百度",),
}
_TAG = re.compile(r"-(?:w|s|sw|b|p|pf|ss)$")
_RMB = re.compile(r"(?:人民[幣币]|rmb)\s*(?:櫃[台檯]|柜台|counter)")
_RMB_BEFORE_NAME = re.compile(_RMB.pattern + r"\s*的?\s*$")
_DERIVATIVE = re.compile(r"認[購沽]證|认[购沽]证|窩輪|窝轮|牛熊[證证]|warrants?\b", re.I)
_CONTEXT_LEFT = re.compile(r"(?:分析|研究|比較|比较|查|看|買|买|賣|卖|和|跟|與|与|同埋|定係|定系|及|或|請問|请问|get|about)$")
_CONTEXT_RIGHT = re.compile(r"(?:的|和|跟|與|与|及|或|哪|邊|边|值|能|可|股|估值|走勢|走势|表現|表现|後市|后市)")


def _key(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


@lru_cache(maxsize=1)
def _directory():
    path = _DIRECTORY if _DIRECTORY.is_file() else _BUNDLED_DIRECTORY
    try:
        listings = json.loads(path.read_text(encoding="utf-8"))["issuers"]
    except FileNotFoundError:
        return {}, {}, None
    aliases = {}
    for code, listing in listings.items():
        names = {_key(listing["name"]), _key(listing.get("simplified", listing["name"]))}
        if listing.get("currency") != "RMB":
            names.update(_TAG.sub("", name) for name in tuple(names))
            names.update(_key(name) for name in _BRANDS.get(code, ()))
        for name in names:
            aliases.setdefault(name, []).append(code)
        counter = listing.get("rmb_counter")
        if counter:
            for brand in _BRANDS.get(code, ()):
                aliases.setdefault(_key(brand) + "-r", []).append(counter)
    expressions = []
    for name in sorted(aliases, key=lambda n: (-len(n), n)):
        # A Latin-only short name must not match inside a longer company or ticker.
        prefix = r"(?<![a-z0-9])" if name[0].isascii() and name[0].isalnum() else ""
        suffix = r"(?![a-z0-9])" if name[-1].isascii() and name[-1].isalnum() else ""
        expressions.append(prefix + re.escape(name) + suffix)
    return listings, aliases, re.compile("|".join(expressions))


def lookup_symbol(symbol: str) -> str | None:
    """Return the official short name for a qualified HK ticker in the directory."""
    match = re.fullmatch(r"(\d{1,5})\.hk", _key(symbol), re.ASCII) if isinstance(symbol, str) else None
    if not match:
        return None
    listing = _directory()[0].get(match[1].zfill(5))
    return listing["name"] if listing else None


def lookup_names(question: str) -> list[tuple[str, str]]:
    """Return every distinct matched counter, preserving ambiguity for the caller."""
    if not isinstance(question, str) or not question.strip() or _DERIVATIVE.search(question):
        return []
    text = _key(question)
    listings, aliases, pattern = _directory()
    if pattern is None:
        return []
    found = {}
    for match in pattern.finditer(text):
        name = match[0]
        # Short labels can occur accidentally inside a clause, e.g. 成長和盈利.
        left, right = text[:match.start()], text[match.end():]
        use_rmb = _RMB.match(right.lstrip(" 的")) or _RMB_BEFORE_NAME.search(left)
        if (len(name) == 2 and left and right and "\u3400" <= left[-1] <= "\u9fff"
                and "\u3400" <= right[0] <= "\u9fff"
                and not _CONTEXT_LEFT.search(left) and not _CONTEXT_RIGHT.match(right)):
            continue
        for code in aliases[name]:
            if use_rmb and listings[code].get("currency") != "RMB":
                code = listings[code].get("rmb_counter")
                if not code:
                    continue
            found[f"{int(code):04d}.HK"] = listings[code]["name"]
    return list(found.items())
