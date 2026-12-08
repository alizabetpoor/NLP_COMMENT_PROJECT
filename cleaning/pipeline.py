"""Apply comment-level filters in the requested order."""
from __future__ import annotations

from dataclasses import dataclass

from cleaning.finglish_matcher import FinglishLexicon
from cleaning.sentence_filter import count_sentences


@dataclass(frozen=True)
class FilterResult:
    keep: bool
    reason: str
    sentence_count: int
    finglish_matches: frozenset[str]


def evaluate_comment(
    text: str,
    lexicon: FinglishLexicon,
    max_sentences: int,
    count_line_breaks: bool = True,
    match_suffixes: bool = True,
) -> FilterResult:
    """Keep a comment only if it passes sentence and Finglish filters."""
    sentence_count = count_sentences(text, count_line_breaks)

    # Filter 1: drop empty comments and comments exceeding the sentence limit.
    if sentence_count == 0:
        return FilterResult(False, "empty", 0, frozenset())

    if sentence_count > max_sentences:
        return FilterResult(False, "too_many_sentences", sentence_count, frozenset())

    # Filter 2: the comment must contain at least one lexicon entry.
    matches = lexicon.find_matches(text, match_suffixes)
    if not matches:
        return FilterResult(False, "no_finglish", sentence_count, frozenset())

    return FilterResult(True, "kept", sentence_count, frozenset(matches))
