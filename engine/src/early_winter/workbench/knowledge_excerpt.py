"""Choose query-relevant, exact source slices without normalized-offset drift.

Matching uses the retrieval engine's normalization and phrase boundaries. Only
matching coordinates are transformed; the returned prose is always a contiguous
substring of the original. Window scores count distinct terms, not repetition.
"""
from __future__ import annotations

from itertools import islice
import unicodedata

from .knowledge_retrieval import normalize, phrase_pattern


MAX_TERMS = 256


def _hangul_continues(previous, following):
    if not previous or not following:
        return False
    last, first = ord(previous[-1]), ord(following[0])
    return (0x1100 <= last <= 0x1112 and 0x1161 <= first <= 0x1175
            or 0xAC00 <= last <= 0xD7A3 and (last - 0xAC00) % 28 == 0
            and 0x11A8 <= first <= 0x11C2)


def _normalized_coordinates(text):
    """Map normalized code points to complete original normalization clusters.

    NFKC/casefold can expand a ligature or sharp s, or compose a base plus marks.
    Combining marks, compatibility marks (e.g. halfwidth dakuten), and Hangul
    Jamo stay with their original starter. Mapping a hit to the whole cluster
    also avoids losing an original combining mark from a quoted matched term.
    """
    chunks, starts, ends = [], [], []
    start = 0

    def append(end):
        value = normalize(text[start:end])
        chunks.append(value)
        starts.extend([start] * len(value))
        ends.extend([end] * len(value))

    for index, character in enumerate(text):
        if index == 0:
            continue
        current = normalize(character)
        is_mark = bool(current) and (unicodedata.combining(current[0])
                                     or unicodedata.category(current[0]).startswith("M"))
        if is_mark:
            continue
        # Only Hangul can compose across the ordinary starter boundaries used
        # here. Avoid normalizing an ever-growing combining sequence per mark.
        if current and 0x1161 <= ord(current[0]) <= 0x11C2:
            if _hangul_continues(normalize(text[start:index]), current):
                continue
        append(index)
        start = index
    append(len(text))
    normalized = "".join(chunks)
    if normalized != normalize(text):
        # If a future normalizer adds a nonlocal transformation, do not use
        # uncertain offsets to quote the wrong passage. The caller falls back
        # to the original prefix, preserving its exact-text/length contract.
        return normalized, None, None
    return normalized, starts, ends


def _term_intervals(text, starts, ends, term, limit, maximum_start):
    """Union feasible window starts for one term; repetition has no extra vote."""
    previous = None
    for match in phrase_pattern(term).finditer(text):
        if match.end() <= match.start():
            continue
        left, right = starts[match.start()], ends[match.end() - 1]
        if right - left > limit:
            continue
        interval = (max(0, right - limit), min(maximum_start, left))
        if previous is None:
            previous = interval
        elif interval[0] <= previous[1] + 1:
            previous = (previous[0], max(previous[1], interval[1]))
        else:
            yield previous
            previous = interval
    if previous is not None:
        yield previous


def select_excerpt(text, terms, limit):
    """Return ``(original_substring, truncated)`` within ``limit`` characters.

    At most 256 supplied terms participate. A sweep over feasible window-start
    intervals maximizes distinct matches, with longer phrases weighted higher.
    It avoids testing every possible window against every hit: matching is
    linear in source length for each bounded literal pattern, and the sweep is
    O(N log N) with at most N + 2 distinct event coordinates. Ties favor the
    first equally relevant passage and leave roughly a quarter-window before
    the matches. At document boundaries, retain the beginning or ending rather
    than clipping adjacent qualifiers. No hit returns the original prefix;
    no ellipsis is inserted.
    """
    if not isinstance(text, str) or type(limit) is not int or limit < 1:
        raise ValueError("Excerpt text and positive character limit are required.")
    if len(text) <= limit:
        return text, False
    selected = list(dict.fromkeys(normalize(term).strip() for term in islice(terms, MAX_TERMS)
                                  if isinstance(term, str) and term.strip()))
    if not selected:
        return text[:limit], True
    normalized, starts, ends = _normalized_coordinates(text)
    if starts is None:
        return text[:limit], True
    maximum_start = len(text) - limit
    events = {0: 0, maximum_start + 1: 0}
    for term in selected:
        weight = 8 + min(24, sum(not character.isspace() for character in term))
        for left, right in _term_intervals(normalized, starts, ends, term, limit, maximum_start):
            events[left] = events.get(left, 0) + weight
            events[right + 1] = events.get(right + 1, 0) - weight
    positions = sorted(events)
    score, best_score, best_start = 0, 0, 0
    for index, position in enumerate(positions[:-1]):
        score += events[position]
        if score > best_score:
            best_score = score
            right = positions[index + 1] - 1
            best_start = (maximum_start if right == maximum_start else 0 if position == 0
                          else position + (right - position) * 3 // 4)
    return text[best_start:best_start + limit], True
