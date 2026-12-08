# DigiMoviez Comment Collection + Finglish Cleaning Project

This project contains the existing DigiMoviez crawler and a separate, modular cleaning pipeline.

## Project structure

```text
project/
├── digimoviez_comments_crawler.py  # Existing crawler; retained
├── urls.txt                       # Existing URL list; retained
├── requirements.txt               # Crawler dependencies
├── config.py                      # Cleaning settings
├── clean_dataset.py               # Cleaning entry point
├── cleaning/                      # Reusable cleaning modules
│   ├── text_normalizer.py
│   ├── sentence_filter.py
│   ├── finglish_matcher.py
│   └── pipeline.py
├── lexicons/
│   └── finglish_words.txt          # Editable Finglish dictionary
├── tests/
│   └── test_cleaning.py
└── data/
    ├── movie_comments.csv          # Original crawler output; never modified by cleaner
    ├── crawl_state.json             # Crawler checkpoint
    └── processed/                   # New cleaned outputs are written here
```

## 1. Install dependencies

From this project directory:

```bash
pip install -r requirements.txt
```

## 2. Run the crawler

Edit `urls.txt` and add one authorized movie/series URL per line, then run:

```bash
python digimoviez_comments_crawler.py
```

The existing crawler writes comments to `data/movie_comments.csv` and stores its checkpoint in `data/crawl_state.json`.

## 3. Run the cleaner

After collection, run:

```bash
python clean_dataset.py
```

The cleaner reads `data/movie_comments.csv` and writes a new file under `data/processed/`. It does not modify the crawler, `urls.txt`, the crawl checkpoint, or the original CSV.

## 4. Configure cleaning

Edit `config.py`:

```python
MAX_SENTENCES_PER_COMMENT = 1
```

Change this to `2` or `3` when needed. The output filename reflects the chosen limit.

Edit `lexicons/finglish_words.txt` to add or remove Persian-script transliterations of English words. One entry per line. Lines starting with `#` are ignored.

## 5. Run tests

```bash
python -m unittest discover -s tests -v
```

## Important data-safety behaviour

- `data/movie_comments.csv` is the original crawler output and is read-only from the cleaner's perspective.
- Cleaned data is written to `data/processed/`.
- Existing cleaned output is not overwritten by default. See `ALLOW_OVERWRITE_OUTPUT` in `config.py`.
- The cleaner preserves the original columns and original text for retained rows.
