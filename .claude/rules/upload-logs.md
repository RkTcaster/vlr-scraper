---
paths:
  - "vlr_pipeline/upload.py"
  - "vlr_pipeline/logs_archive.py"
  - "vlr_pipeline/cli.py"
  - ".github/workflows/*.yml"
  - "scripts/backfill_all_logs.py"
  - "scripts/merge_csv.py"
  - ".gitattributes"
---

# Upload, Actions y archivo de logs

A scraping + data-processing pipeline for Valorant esports statistics from [vlr.gg](https://www.vlr.gg).
Output is a star-schema set of CSVs under `tables/` that is upserted into Supabase Postgres tables
(`vlr_pipeline/upload.py`, port of rktdata's `scripts/upload.mjs`: file → table → PK list) and consumed by rktdata.ar.
Credentials come from the environment or, locally, from `.env.local` (`config.load_env_file`, called by the CLI; accepts rktdata's `NEXT_PUBLIC_SUPABASE_URL` / `SUPABASE_SERVICE_ROLE_KEY` names, never overrides existing env vars; tests disable it via `VLR_ENV_FILE=""`). Upload is **incremental** by default: dimension tables go in full, fact tables only for `series_id`s missing from
Supabase's `match_id` or re-scraped (scrape_log `last_attempt`) after the last all-ok upload; `match_id` is uploaded
last and only for series whose facts succeeded, so failed chunks retry next run. `--full` (CLI, or the `full` input of
"Run workflow") re-uploads everything — needed after changing table-building code or lookups, since existing matches'
rows won't be re-sent otherwise. Every upload run appends one row per table to `csv/upload_log.csv` (mode, rows,
series, failed_rows, status, last error, GitHub run id). All logic lives in the headless package `vlr_pipeline/`
(`python -m vlr_pipeline [--log-level X] {scrape,process,upload,all}`; global flags go before the subcommand). The
notebooks it was ported from (`vlr_scraper.ipynb`, `csv_process.ipynb`, plus the legacy `Webscraper.ipynb` and
`round_process.ipynb`) were deleted on 2026-11-16 and only exist in git history: there is nothing to keep in sync.

Production runs in GitHub Actions (`.github/workflows/pipeline.yml`, cron `0 5 * * *` = 05:00 UTC, although GitHub
has been starting it hours late, ~12:00 UTC; cron always incremental): `logs pull`, scrapes the `active` events in
`events.json`, rebuilds `tables/`, uploads to Supabase, `logs push`, and commits only `csv/` back to the repo. `csv/`
(including `csv/scrape_log.csv`) is versioned; `tables/` is gitignored because it is fully regenerated from `csv/`.
**Logs archive (2026-11-15):** the logs-tab csv (`round_buy_`, `round_events_`, ~83% of `csv/`, NA's `round_buy_` was
54 MB and GitHub rejects files over 100 MB) are **not in git**: the full copy lives in the private Supabase Storage bucket
`vlr-logs`, one `.csv.gz` per file and version (sha in the object name, never overwritten), handled by
`vlr_pipeline/logs_archive.py` (`python -m vlr_pipeline logs {status,pull,push,prune,init}`). `csv/logs_manifest.json`
(in git) says which object is current; `csv/.logs_synced.json` (gitignored, per machine) is what tells "remote is newer"
(pull downloads) from "local changes" (push uploads); both changed = `ConflictError`, nothing is overwritten unless
`--force`. On disk the files stay at `csv/<tournament>/round_buy_*.csv`, so scrape/process/upload are unchanged:
**`logs pull` before working locally** (`process` / `all` warn if csv/ is behind the manifest) **and `logs push` after
scraping**, then commit the manifest with `scrape_log.csv`. Invariant: `has_logs=True` means the match's rows are in the
archive version the committed manifest points to — that is why Actions only commits `csv/` if `logs push` succeeded
(from 2026-10-20 to 11-07 the logs were gitignored with no archive and 55 matches lost their logs with the runner).
`scripts/backfill_all_logs.py --sync-has-logs` rebuilds `has_logs` from the csv on disk, with no requests to vlr, and
`--redo <series_id...>` re-downloads specific matches. Old versions of the logs csv remain in git history (not rewritten).
`.gitattributes` keeps `*.csv` line endings untouched.
Pull before running anything locally to avoid conflicts with the bot's commits. `.gitattributes` maps
`csv/**/*.csv` to the `vlr-csv` merge driver (`scripts/merge_csv.py`: 3-way merge per series, local wins when both
sides changed one; must be registered once per clone with `git config`, see `COMMANDS.md`); `--resolve` fixes a
merge that is already conflicted. Comments are frequently in Spanish.
