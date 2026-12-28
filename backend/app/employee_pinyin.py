"""Supplemental name keys for the staff picker. Never used for identity matching."""
from __future__ import annotations

from functools import lru_cache
import re


# Keep the dictionary reading as well. These are search aliases, not name changes.
_SURNAME_READINGS = {
    "单": "shan", "曾": "zeng", "解": "xie", "仇": "qiu", "区": "ou",
    "查": "zha", "尉": "yu", "朴": "piao", "乐": "yue", "翟": "zhai",
}
_HAN = re.compile(r"[\u3400-\u9fff\U00020000-\U000323af]+")


@lru_cache(maxsize=4096)
def _keys(chinese: str) -> tuple[str, ...]:
    # Lazy import keeps dictionary loading out of application start and digit searches.
    from pypinyin import lazy_pinyin

    syllables = lazy_pinyin(chinese, errors="ignore")
    if not syllables:
        return ()
    initials = "".join(word[0] for word in syllables)
    full = "".join(syllables)
    surname = _SURNAME_READINGS.get(chinese[0])
    if surname and surname != syllables[0]:
        return full, initials, surname + "".join(syllables[1:]), surname[0] + initials[1:]
    return full, initials


def pinyin_rank(name: str, keyword: str) -> int | None:
    """SQL NULL excludes a non-match. Literal names and employee numbers rank 0–4."""
    chinese = "".join(_HAN.findall(name or ""))
    if not chinese:
        return None
    try:
        keys = _keys(chinese)
    except (ImportError, ValueError, IndexError, TypeError):
        # One unreadable name must not prevent literal searches in the same query.
        return None
    if keyword in keys:
        return 5
    if any(key.startswith(keyword) for key in keys):
        return 6
    return None
