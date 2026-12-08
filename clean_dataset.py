"""Create a Finglish-filtered CSV without changing the original dataset."""
from __future__ import annotations

import csv
import os
from pathlib import Path

import config
from cleaning.finglish_matcher import FinglishLexicon
from cleaning.pipeline import evaluate_comment


def validate_paths() -> None:
    input_path = config.INPUT_CSV.resolve()
    output_path = config.OUTPUT_CSV.resolve()

    if input_path == output_path:
        raise ValueError(
            "Safety check failed: INPUT_CSV and OUTPUT_CSV point to the same file. "
            "Choose a different OUTPUT_CSV in config.py."
        )

    if not input_path.exists():
        raise FileNotFoundError(
            f"Input dataset not found: {input_path}\n"
            "Put your original crawler CSV at data/movie_comments.csv, "
            "or update INPUT_CSV in config.py."
        )

    if output_path.exists() and not config.ALLOW_OVERWRITE_OUTPUT:
        raise FileExistsError(
            f"Output already exists: {output_path}\n"
            "To protect previous results, the script will not overwrite it. "
            "Change OUTPUT_CSV in config.py or set ALLOW_OVERWRITE_OUTPUT = True."
        )


def run_cleaning() -> None:
    validate_paths()

    lexicon = FinglishLexicon.load(
        config.FINGLISH_WORDS_FILE,
        require_persian_script=config.REQUIRE_PERSIAN_SCRIPT_IN_LEXICON,
    )

    config.OUTPUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    temporary_output = config.OUTPUT_CSV.with_suffix(
        config.OUTPUT_CSV.suffix + ".tmp"
    )

    total_rows = 0
    kept_rows = 0
    removed_too_many_sentences = 0
    removed_no_finglish = 0
    removed_empty = 0
    rows_with_multiple_matches = 0
    all_matched_terms: dict[str, int] = {}

    try:
        with config.INPUT_CSV.open(
            "r", encoding=config.INPUT_ENCODING, newline=""
        ) as input_file:
            reader = csv.DictReader(input_file)
            fieldnames = reader.fieldnames

            if not fieldnames:
                raise ValueError("The input CSV is empty or has no header row.")
            if config.TEXT_COLUMN not in fieldnames:
                raise KeyError(
                    f"TEXT_COLUMN={config.TEXT_COLUMN!r} not found. "
                    f"Available columns: {fieldnames}"
                )

            output_fields = (
                list(fieldnames)
                if config.PRESERVE_ALL_INPUT_COLUMNS
                else [config.TEXT_COLUMN]
            )

            with temporary_output.open(
                "w", encoding=config.OUTPUT_ENCODING, newline=""
            ) as output_file:
                writer = csv.DictWriter(
                    output_file,
                    fieldnames=output_fields,
                    extrasaction="ignore",
                )
                writer.writeheader()

                for row in reader:
                    total_rows += 1
                    text = row.get(config.TEXT_COLUMN) or ""

                    result = evaluate_comment(
                        text=text,
                        lexicon=lexicon,
                        max_sentences=config.MAX_SENTENCES_PER_COMMENT,
                        count_line_breaks=config.COUNT_LINE_BREAKS_AS_SENTENCES,
                        match_suffixes=config.MATCH_COMMON_PERSIAN_SUFFIXES,
                    )

                    if result.keep:
                        writer.writerow(row)
                        kept_rows += 1
                        if len(result.finglish_matches) > 1:
                            rows_with_multiple_matches += 1
                        for term in result.finglish_matches:
                            all_matched_terms[term] = all_matched_terms.get(term, 0) + 1
                    elif result.reason == "too_many_sentences":
                        removed_too_many_sentences += 1
                    elif result.reason == "no_finglish":
                        removed_no_finglish += 1
                    else:
                        removed_empty += 1

                    if (
                        config.LOG_EVERY_N_ROWS > 0
                        and total_rows % config.LOG_EVERY_N_ROWS == 0
                    ):
                        print(
                            f"Processed {total_rows:,} rows | "
                            f"kept {kept_rows:,}"
                        )

                output_file.flush()
                os.fsync(output_file.fileno())

        # Atomic rename: the final output appears only after a successful run.
        os.replace(temporary_output, config.OUTPUT_CSV)

    except Exception:
        # Leave the original dataset untouched and remove an incomplete temp file.
        if temporary_output.exists():
            temporary_output.unlink()
        raise

    print("\n========== CLEANING SUMMARY ==========")
    print(f"Input file:                       {config.INPUT_CSV}")
    print(f"Output file:                      {config.OUTPUT_CSV}")
    print(f"Finglish dictionary entries:      {lexicon.entry_count:,}")
    print(f"Maximum sentences per comment:    {config.MAX_SENTENCES_PER_COMMENT}")
    print(f"Total input rows:                 {total_rows:,}")
    print(f"Kept rows:                        {kept_rows:,}")
    print(f"Removed (too many sentences):     {removed_too_many_sentences:,}")
    print(f"Removed (no Finglish match):      {removed_no_finglish:,}")
    print(f"Removed (empty):                  {removed_empty:,}")
    print(f"Kept with 2+ matched terms:       {rows_with_multiple_matches:,}")

    if all_matched_terms:
        print("\nMost frequent matched dictionary entries:")
        for term, count in sorted(
            all_matched_terms.items(), key=lambda item: item[1], reverse=True
        )[:20]:
            print(f"  {term}: {count:,}")

    print("\nDone. The original CSV was not modified.")


def main() -> None:
    run_cleaning()


if __name__ == "__main__":
    main()
