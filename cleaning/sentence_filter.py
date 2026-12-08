"""Heuristic sentence counting for Persian comments."""
from __future__ import annotations

import re

# URLs are ignored while counting sentences so dots in links don't split text.
URL_RE = re.compile(r"(?:https?://|www\.)\S+", flags=re.IGNORECASE)
DOMAIN_RE = re.compile(r"\b(?:[a-z0-9-]+\.)+(?:com|net|org|ir|tv|io|co)\b", flags=re.IGNORECASE)

# Sentence-ending punctuation used in Persian and Latin-script text.
# A period between digits (e.g. 3.5) is not treated as a sentence boundary.
SENTENCE_BOUNDARY_RE = re.compile(
    r"[!?؟؛۔…]+|(?<!\d)\.(?!\d)|[\r\n]+",
    flags=re.UNICODE,
)


def count_sentences(text: str, count_line_breaks: bool = True) -> int:
    """Estimate sentence count using punctuation and optionally line breaks.

    This is a configurable heuristic, not a full Persian sentence parser.
    A non-empty comment without terminal punctuation is counted as one sentence.
    """
    if not text or not str(text).strip():
        return 0

    value = URL_RE.sub(" ", str(text))
    value = DOMAIN_RE.sub(" ", value).strip()

    if not count_line_breaks:
        value = value.replace("\r", " ").replace("\n", " ")

    pieces = SENTENCE_BOUNDARY_RE.split(value)
    return sum(1 for piece in pieces if piece.strip())


def is_within_sentence_limit(
    text: str,
    max_sentences: int,
    count_line_breaks: bool = True,
) -> bool:
    """Return True when a non-empty comment has no more than the limit."""
    if max_sentences < 1:
        raise ValueError("max_sentences must be at least 1")

    sentence_count = count_sentences(text, count_line_breaks)
    return 1 <= sentence_count <= max_sentences
