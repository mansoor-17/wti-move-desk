"""Which articles are about oil (config/news.yaml).

GDELT's themes alone let in skincare tips; title words alone let in a guitarist called Brent. So
a title needs a clear oil phrase, or a vaguer word backed by a GDELT oil theme.

BigQuery applies the same patterns first, so that only matching rows are downloaded.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from functools import cache

from ingest import config


def _any_of(patterns: Iterable[str]) -> str:
    """Whole words, any case. This syntax means the same in Python and BigQuery."""
    return r"(?i)\b(" + "|".join(patterns) + r")\b"


@cache
def patterns() -> tuple[str, str, frozenset[str]]:
    f = config.load("news.yaml")["oil_filter"]
    return (
        _any_of(f["clear_phrases"]),
        _any_of(f["words_needing_a_theme"]),
        frozenset(f["themes"]),
    )


# Raise this when the way rows are stamped or parsed changes (ingest/sources/gdelt.py). Loaded days
# then count as not loaded, so a corrected rule can't be silently skipped.
LOAD_RULE = 1


@cache
def version() -> str:
    f = config.load("news.yaml")["oil_filter"]
    lists = hashlib.sha256(json.dumps(f, sort_keys=True).encode()).hexdigest()[:12]
    return f"{lists}.r{LOAD_RULE}"


def matched_by(title: str, themes: Iterable[str]) -> str | None:
    """Why an article is kept, or None when it isn't."""
    phrase, word, oil_themes = patterns()
    if re.search(phrase, title):
        return "clear_phrase"
    if re.search(word, title) and not oil_themes.isdisjoint(themes):
        return "word_and_theme"
    return None
