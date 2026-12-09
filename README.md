# DigiMoviez Persian comment collection and Finglish filtering

Python 3.10+ project for authorized academic collection of Persian-script movie/series comments. The crawler and Finglish cleaner are independent. Emotion annotation and classification are not implemented.

## Structure

```text
project/
├── digimoviez_comments_crawler.py   # Original command entry point
├── crawler_config.py               # All crawler settings
├── urls.txt                        # Manual URLs, one per line
├── crawler/
│   ├── http_client.py               # Private sessions, global pacing, retries, redirects
│   ├── discovery.py                 # Listing entries and same-listing pagination
│   ├── url_resolver.py              # IMDb lookups, canonical URLs, job metadata
│   ├── comment_extractor.py         # Comment IDs and bodies; no author metadata
│   ├── ajax_pagination.py           # Sequential comment pages for one title
│   ├── storage.py                   # Locked batch writes, deduplication, process lock
│   ├── checkpoint.py                # Atomic per-title checkpoints and legacy backup
│   ├── parallel_runner.py           # Bounded title workers and progress
│   └── logger.py                    # Console and UTF-8 file logging
├── config.py                       # Cleaning settings, separate from crawler settings
├── clean_dataset.py
├── cleaning/                       # Existing reusable filtering components
├── lexicons/finglish_words.txt      # Editable candidate lexicon
├── tests/
│   ├── test_cleaning.py
│   └── test_crawler.py              # Offline tests; temporary data only
├── data/
│   ├── movie_comments.csv          # Existing dataset; appended, never reset
│   ├── crawl_state.json            # Existing checkpoint; compatible upgrade on write
│   ├── discovery_metadata.json     # Generated title/IMDb/lookup/canonical metadata
│   ├── crawler.lock                # OS-managed single-run lock; may remain after exit
│   └── processed/                  # Existing cleaner outputs
└── logs/crawler.log                # Generated progress and failures
```

The existing `what I had/` backup is left untouched. No new dependencies are required:

```bash
pip install -r requirements.txt
```

## Configure and run the crawler

Edit **crawler_config.py**, then use the original command:

```bash
python digimoviez_comments_crawler.py
```

All default paths are anchored to the project directory, independent of the terminal's working directory. Importing the entry point or crawler modules performs no requests or data writes.

### Modes

```python
CRAWL_MODE = "manual"     # Direct page URLs or ?findmovie=tt... URLs in urls.txt
CRAWL_MODE = "discovery"  # Default: configured listing pages
CRAWL_MODE = "both"       # Discover and combine with urls.txt
```

Keep one authorized URL per line in `urls.txt`. Blank lines and lines beginning with `#` are ignored. Direct manual URLs remain supported; unresolved aliases are checked through normal redirects and canonical metadata. Non-site URLs are rejected.

Discovery reads these configured sources:

- https://digimoviez.com/top-250-movies/
- https://digimoviez.com/top-250-tv-series/
- Mini-series category (`/category/مینی-سریال/`)
- Most-viewed series category (`/category/پربازدیدترین-سریال-ها/`)
- https://digimoviez.com/list/25573/

Discovery supports `.loop_item_list` (top-250 and custom lists) and `.item_def_loop` (category archives). It extracts both `?findmovie=tt...` lookup URLs and direct movie/series URLs from cover, title, and read-more anchors. It deduplicates anchors, IMDb IDs when available, and canonical URLs, follows ordinary HTTP redirects, and checks canonical/OG URL metadata. External IMDb title links supply optional ID metadata only; they are never requested. Actor, director, genre, country, archive, and unrelated links are excluded. Entries without an IMDb ID remain supported and are deduplicated by URL. The discovery metadata field `lookup_url` holds the submitted entry URL, which can be a direct URL as well as an IMDb lookup. Every redirect destination must belong to `ALLOWED_HOSTS`. Unresolved lookups and unexpected pages are logged and do not become comment sources. No JavaScript redirect guessing or access-control bypass is implemented.

Read-only inspection on 2026-12-08 found 250 unique lookup URLs in each top-250 source's initial HTML, without standard pagination links or listing load-more controls. A representative `tt0903747` lookup resolved normally to `/serie/breaking-bad-1/`. The category layouts returned 10 title entries each on their first page; the custom list returned 50. All three expose standard `/page/N/` links. A read-only second-page check on the mini-series category returned 10 different entries.

To add a listing with either supported layout, append its URL to `DISCOVERY_SOURCE_URLS`; no per-source code change is needed. Use `DISCOVERY_ENTRY_SELECTOR`, `DISCOVERY_LINK_SELECTOR`, `DISCOVERY_TITLE_SELECTOR`, and `DISCOVERY_IMDB_LINK_SELECTOR` to adjust extraction for other templates. `DISCOVERY_EXCLUDED_PATH_PREFIXES` controls navigation-link exclusions. Standard next/numeric pagination is supported through `DISCOVERY_NEXT_SELECTOR`, same-listing path/query checks, visited URLs, repeated-entry fingerprints, and `DISCOVERY_MAX_PAGES_PER_SOURCE`. `/page/N/` and `page`/`paged` query pagination are configurable. Decoded Persian paths are compared so uppercase/lowercase percent escapes and literal Persian spelling identify the same listing. Visited-page identities also normalize query order. Unrelated paths and changed non-pagination query filters are not followed. Unverified listing AJAX mechanisms are not invented: inspect a new source and add a verified adapter before relying on such a source.

Entry URL resolution is a paced preparation phase before comment workers start. Hundreds of lookups can take several minutes; listing and failure progress is logged.

### Concurrency and limits

| Setting | Default | Meaning |
|---|---|---|
| `MAX_WORKERS` | `4` | Maximum simultaneous title jobs; one private session per job |
| `MAX_TOTAL_COMMENTS` | `None` | Maximum total CSV rows, including existing data |
| `MAX_COMMENTS_PER_MOVIE` | `None` | Maximum rows for each canonical source, including existing data |
| `MAX_AJAX_PAGES_PER_MOVIE` | `None` | Maximum AJAX pages per title per invocation |
| `DISCOVERY_MAX_PAGES_PER_SOURCE` | `None` | Maximum listing pages visited per source |
| `RECRAWL_COMPLETED` | `False` | Explicitly revisit completed jobs when enabled |

`None` means unlimited. There is no 100,000-row cap. Each worker handles one title at a time and requests its older comment pages sequentially. Once it finishes, the executor takes another job. Pending futures are bounded by `MAX_WORKERS`.

A limited job is **paused**, not completed. Raise/remove the relevant limit and rerun to continue. A response only partially saved because of a comment limit retains its current page cursor; the remainder is safely replayed on resume.

### Network controls

| Setting | Default |
|---|---|
| `REQUEST_TIMEOUT_SECONDS` | `30` |
| `MAX_RETRIES` | `3` total attempts |
| `RETRY_BACKOFF_SECONDS` | `2` |
| `MAX_RETRY_BACKOFF_SECONDS` | `60` |
| `RETRY_JITTER_SECONDS` | `1` |
| `GLOBAL_MIN_REQUEST_INTERVAL_SECONDS` | `0.5` |
| `REQUEST_DELAY_MIN_SECONDS` / `REQUEST_DELAY_MAX_SECONDS` | `0.5` / `1.5` |
| `MAX_REDIRECTS` | `10` |

One scheduler governs discovery, workers, redirects, and retries. The global gap is at least the configured minimum and a random configured delay. Redirect hops are followed explicitly with Requests so they cannot escape pacing or domain validation. Sessions are not shared across worker threads.

Timeouts, connection errors, and configured temporary HTTP errors retry with backoff. `Retry-After` seconds and HTTP dates create a shared cooldown. **The first 403 stops the run** conservatively; verify access with the operator before retrying. Other title failures are recorded independently and allow remaining jobs to continue. Disk/checkpoint failures stop collection.

Selectors, AJAX endpoint/action, sort (`COMMENT_SORT="newest"`), pagination attributes/offset, permitted domains, encodings, paths, logging levels, and progress interval are also centralized in `crawler_config.py`.

## Comment extraction and storage

The existing mechanism is retained: initial HTML plus WordPress `load_more_comments` AJAX POSTs with `post_id`, descending `cpage`, and configurable `sort`. Post IDs/page numbers come from each page's Load More button; no title-specific IDs are hard-coded.

`COMMENT_CONTAINER_SELECTOR` identifies the top-level structure; `COMMENT_SELECTOR="li.comment"` supports replies and AJAX fragments. Each body must belong to its own comment rather than a nested reply. Author names, profile links, dates, and reaction controls outside the body are excluded. `<br>` newlines are retained. The Persian-only option remains a broad Arabic Unicode-block presence check, not language identification.

Initial pages without a visible Load More button complete after their comments are committed. AJAX fragments commonly omit that button, so its absence in a fragment alone does not end pagination; page numbers continue descending. A hidden button, exhausted page numbers, or recognized empty AJAX response ends pagination. Unexpected non-comment HTML fails the job instead of silently marking it completed.

An all-duplicate AJAX response pauses after advancing past that fully processed page. It does **not** mark all older pages complete: duplicates can be replayed after a crash between CSV and checkpoint commits. Rerunning continues at the next older page.

The schema is unchanged:

```text
source_url,comment_id,text
```

A shared storage lock covers duplicate checks, row limits, complete batch writes, flush, and fsync. Only one worker writes at a time. Real comment IDs are unique across sources/workers. Missing IDs use a SHA-256 hash of canonical source URL plus NFKC/whitespace-normalized text. Existing legacy text-hash IDs are recognized without rewriting their rows.

The CSV is scanned once at startup. Only identities and per-source counts remain in memory; text payloads are processed one response at a time. New rows are appended incrementally, with synchronization once per response batch. Existing duplicates are not removed.

A process lock prevents concurrent crawler instances using the same configured lock path. It is released by the OS after a crash; the lock file itself can remain. Keep the same lock path for runs writing the same dataset.

## Checkpoints and resume

Rerun the same command after interruption. Completed jobs are skipped unless `RECRAWL_COMPLETED=True`. Unfinished jobs fetch current initial HTML, deduplicate it, and resume the saved descending AJAX cursor when the post ID and sort still agree.

Version 2 retains `completed_urls`, the historical `in_progress` field, unknown metadata, and a `jobs` map keyed by canonical URL. Per-job state includes status, completed flag, IMDb ID/title when known, post ID, next page, sort, committed source-row count, and any error/stop reason. The jobs map is authoritative for current progress.

The existing version-1 checkpoint is read without modification. **Before its first version-2 write**, an atomic byte-for-byte `crawl_state.json.v1.bak` backup is created. Existing backup files are never overwritten. No production checkpoint migration is performed by tests.

CSV batches are flushed and fsynced **before** the next-page checkpoint is atomically replaced. A crash in between replays the page; shared deduplication skips committed rows. Checkpoint counters are reconciled from the CSV's per-source counts.

Ctrl+C stops new dispatches and waits for in-flight requests/commits; network waits remain bounded by configured request timeouts. Abrupt termination leaves the last durable cursor available. Corrupt checkpoints and incomplete/malformed CSV tails are refused rather than silently reset or truncated; back up and inspect such files before repair. Physical storage failure cannot be repaired automatically.

The old one-column CSV migration is now explicit: `ALLOW_LEGACY_CSV_MIGRATION=False` by default. If such a file is encountered, collection stops with instructions. Opting in creates a `.csv.legacy.bak` backup before a streaming migration; every legacy row is preserved. The current three-column dataset requires no migration.

Numbered website pages are not immutable snapshots. New comments added while crawling can shift page boundaries; checkpoints/deduplication do not guarantee snapshot completeness. Completed pages are not periodically refreshed automatically.

## Progress and logs

`CONSOLE_LOG_LEVEL`, `FILE_LOG_LEVEL`, `LOG_FILE`, `LOG_FORMAT`, and `PROGRESS_INTERVAL_SECONDS` control reporting. Periodic output includes durable CSV totals, new unique saves, duplicates, completed/failed jobs, active URLs, and committed per-source totals. No per-comment text is logged.

The final summary reports discovered/scheduled URLs, completed/failed/paused/skipped URL lists, logical AJAX pages requested (retries are logged separately), comments received, unique comments saved this run, duplicate skips, total CSV rows, elapsed seconds, and output path. Received comments are extracted Persian-eligible candidates and may include replays; saved counts refer only to successful durable commits. Lookup/listing failures are reported separately from comment-job failures.

## Offline testing and a small test mode

```bash
python -B -m unittest discover -s tests -v
python -B digimoviez_comments_crawler.py --self-test
```

`--self-test` runs three small smoke tests: mocked discovery-to-CSV, bounded parallel workers, and legacy-cursor resume. It makes no live requests and never opens production data for writing.

The complete suite covers discovery, redirects, pagination, retries/pacing, extraction, thread-safe storage, limits, atomic checkpoints, migration backups, resume, worker isolation/failure handling, and cleaning compatibility. A synthetic incremental storage test writes 100,005 rows **only in a temporary directory**; it is not a live crawl.

## Independent Finglish cleaner

The existing workflow is unchanged:

```bash
python clean_dataset.py
```

Configure cleaning in **config.py**, not `crawler_config.py`. The cleaner reads `data/movie_comments.csv`, preserves original retained text/columns by default, and writes a separate `data/processed/movie_comments_finglish_max_{limit}_sentences.csv`. It refuses existing output unless `ALLOW_OVERWRITE_OUTPUT=True` and never modifies crawler checkpoints or the original dataset.

Do not run cleaning against a CSV actively being appended: wait for collection to finish or use a separate stable snapshot.

The external lexicon is a high-recall candidate list, not validated evidence of code-switching. Latin-only English is outside its current matching policy. No annotation or emotion inference is performed.
