"""Traditional Chinese reading notes for Winter's pinned Alpha Zoo formulas."""
from functools import lru_cache
import json
from pathlib import Path
from typing import NamedTuple


class FactorGuide(NamedTuple):
    title: str
    measure: str
    reading: str
    caution: str


@lru_cache(maxsize=1)
def guides():
    directory = Path(__file__).with_name("factor_guides")
    result = {}
    for path in sorted(directory.glob("*.json")):
        for factor_id, notes in json.loads(path.read_text(encoding="utf-8")).items():
            result[factor_id] = FactorGuide(*notes)
    return result
