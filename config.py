"""Configuration for the DigiMoviez comment-cleaning pipeline."""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent

# Input is the original crawler output. This file is only read, never edited.
INPUT_CSV = PROJECT_ROOT / "data" / "movie_comments.csv"

# Set this to 1, 2, or 3 depending on how many sentences you want to allow.
MAX_SENTENCES_PER_COMMENT = 1

# The output filename changes automatically when the sentence limit changes.
OUTPUT_CSV = (
    PROJECT_ROOT
    / "data"
    / "processed"
    / f"movie_comments_finglish_max_{MAX_SENTENCES_PER_COMMENT}_sentences.csv"
)

FINGLISH_WORDS_FILE = PROJECT_ROOT / "lexicons" / "finglish_words.txt"

# CSV settings
TEXT_COLUMN = "text"
INPUT_ENCODING = "utf-8-sig"
OUTPUT_ENCODING = "utf-8-sig"

# Count line breaks as sentence boundaries as well as punctuation.
COUNT_LINE_BREAKS_AS_SENTENCES = True

# Match words with common attached Persian endings, e.g. "اسپویلرها" -> "اسپویلر".
MATCH_COMMON_PERSIAN_SUFFIXES = True

# The lexicon is for English-origin words written in Persian script.
# Latin-only words such as "movie" are not matched by this lexicon.
REQUIRE_PERSIAN_SCRIPT_IN_LEXICON = True

# Keep every original column (source_url, comment_id, text, etc.) in the output.
PRESERVE_ALL_INPUT_COLUMNS = True

# Safer default: refuse to overwrite a previous cleaned output.
# Change to True only when you deliberately want to replace OUTPUT_CSV.
ALLOW_OVERWRITE_OUTPUT = False

# Print progress every N input rows.
LOG_EVERY_N_ROWS = 5_000
