"""Load an editable Persian-script English-origin lexicon and match comments."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from cleaning.text_normalizer import normalize_for_matching, tokenize_for_matching

PERSIAN_CHAR_RANGE = range(0x0600, 0x06FF + 1)

# Common Persian inflection/possessive suffixes that may be attached to a
# Finglish stem. The suffixes are stripped only for matching; saved text stays
# exactly as it appeared in the input CSV.
MIN_STEM_LENGTH_AFTER_SUFFIX = 4

PERSIAN_SUFFIXES = (
    "هایی", "های", "هامون", "هاتون", "هاشون",
    "مان", "تان", "شان", "شون", "مون", "تون",
    "ترین", "تر", "ها", "هایی",
    "ام", "ات", "اش", "م", "ت", "ش", "ه",
)


def contains_persian_script(value: str) -> bool:
    return any(ord(char) in PERSIAN_CHAR_RANGE for char in value)


def _token_forms(token: str, match_suffixes: bool) -> set[str]:
    """Return the token and possible stems after removing known suffixes."""
    forms = {token}
    if not match_suffixes:
        return forms

    current = token
    suffixes = sorted(set(PERSIAN_SUFFIXES), key=len, reverse=True)

    # Strip one or more suffixes, but keep a stem of at least four characters.
    # This avoids false matches such as Persian "فیلم" -> "فیل" after stripping م.
    changed = True
    while changed:
        changed = False
        for suffix in suffixes:
            if current.endswith(suffix) and len(current) - len(suffix) >= MIN_STEM_LENGTH_AFTER_SUFFIX:
                current = current[:-len(suffix)]
                forms.add(current)
                changed = True
                break

    return forms


@dataclass(frozen=True)
class FinglishLexicon:
    single_words: frozenset[str]
    phrases_by_first_token: dict[str, tuple[tuple[str, ...], ...]]
    entry_count: int

    @classmethod
    def load(
        cls,
        path: Path,
        require_persian_script: bool = True,
    ) -> "FinglishLexicon":
        if not path.exists():
            raise FileNotFoundError(
                f"Finglish lexicon not found: {path}. Create the file or check config.py."
            )

        single_words: set[str] = set()
        phrases: set[tuple[str, ...]] = set()
        skipped_non_persian: list[str] = []

        for line_number, raw_line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue

            normalized = normalize_for_matching(line)
            if not normalized:
                continue

            if require_persian_script and not contains_persian_script(normalized):
                skipped_non_persian.append(f"line {line_number}: {line}")
                continue

            parts = tuple(normalized.split())
            if len(parts) == 1:
                single_words.add(parts[0])
            else:
                phrases.add(parts)

        if not single_words and not phrases:
            raise ValueError(f"No active Finglish entries found in {path}")

        phrase_index: dict[str, list[tuple[str, ...]]] = {}
        for phrase in phrases:
            phrase_index.setdefault(phrase[0], []).append(phrase)

        # Prefer longer phrases first when there are overlapping candidates.
        frozen_index = {
            first: tuple(sorted(items, key=len, reverse=True))
            for first, items in phrase_index.items()
        }

        if skipped_non_persian:
            print(
                f"Warning: skipped {len(skipped_non_persian)} lexicon entries "
                "without Persian-script characters."
            )

        return cls(
            single_words=frozenset(single_words),
            phrases_by_first_token=frozen_index,
            entry_count=len(single_words) + len(phrases),
        )

    def find_matches(
        self,
        text: str,
        match_suffixes: bool = True,
    ) -> set[str]:
        """Return the lexicon entries found in a comment.

        Matching supports exact terms, multi-word phrases, Arabic/Persian letter
        variants, ZWNJ/space variants, and common attached Persian suffixes.
        """
        tokens = tokenize_for_matching(text)
        if not tokens:
            return set()

        forms_by_token = [
            _token_forms(token, match_suffixes)
            for token in tokens
        ]

        matches: set[str] = set()

        # Single-word entries.
        for forms in forms_by_token:
            matches.update(forms.intersection(self.single_words))

        # Multi-word entries, such as "پلات تویست" or "باکس آفیس".
        for start, first_forms in enumerate(forms_by_token):
            for first_form in first_forms:
                candidate_phrases = self.phrases_by_first_token.get(first_form, ())
                for phrase in candidate_phrases:
                    end = start + len(phrase)
                    if end > len(forms_by_token):
                        continue
                    if all(
                        phrase[offset] in forms_by_token[start + offset]
                        for offset in range(1, len(phrase))
                    ):
                        matches.add(" ".join(phrase))

        return matches

    def has_match(self, text: str, match_suffixes: bool = True) -> bool:
        return bool(self.find_matches(text, match_suffixes))
