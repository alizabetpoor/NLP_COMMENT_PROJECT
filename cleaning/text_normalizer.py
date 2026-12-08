"""Normalization helpers used only for matching, not for changing saved text."""
from __future__ import annotations

import re
import unicodedata

# Arabic variants that commonly appear in Persian user-generated text.
CHAR_TRANSLATION = str.maketrans({
    "ي": "ی",
    "ى": "ی",
    "ك": "ک",
    "ۀ": "ه",
    "ة": "ه",
    "ؤ": "و",
    "إ": "ا",
    "أ": "ا",
})

DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
NON_WORD_RE = re.compile(r"[^\w\s]", flags=re.UNICODE)
WHITESPACE_RE = re.compile(r"\s+")
TOKEN_RE = re.compile(r"[^\W_]+", flags=re.UNICODE)


def normalize_for_matching(text: str) -> str:
    """Normalize spelling and separators for dictionary matching only.

    The original CSV text is never replaced with this value.
    ZWNJ/ZWJ are converted to spaces so both spaced and half-spaced compounds
    can match the same lexicon entry (e.g. "پلات‌تویست" / "پلات تویست").
    """
    if not text:
        return ""

    value = unicodedata.normalize("NFKC", str(text))
    value = value.translate(CHAR_TRANSLATION)
    value = DIACRITICS_RE.sub("", value)
    value = value.replace("\u200c", " ")  # ZWNJ
    value = value.replace("\u200d", " ")  # ZWJ
    value = value.replace("\u200e", " ")  # LRM
    value = value.replace("\u200f", " ")  # RLM
    value = value.casefold()
    value = NON_WORD_RE.sub(" ", value)
    value = WHITESPACE_RE.sub(" ", value)
    return value.strip()


def tokenize_for_matching(text: str) -> list[str]:
    """Return normalized word/number tokens."""
    normalized = normalize_for_matching(text)
    return TOKEN_RE.findall(normalized)
