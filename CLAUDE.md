# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A scraping + data-processing pipeline for Valorant esports statistics from [vlr.gg](https://www.vlr.gg):
vlr -> `csv/` (raw, versioned) -> `tables/` (star-schema CSVs, gitignored, regenerated) -> Supabase Postgres upsert,
consumed by rktdata.ar and rviewer. All logic lives in the headless package `vlr_pipeline/`
(`python -m vlr_pipeline [--log-level X] {scrape,process,upload,all}`; global flags go before the subcommand).
Production runs daily in GitHub Actions (`.github/workflows/pipeline.yml`), which commits only `csv/` back to the repo.
Comments are frequently in Spanish.

## Detailed rules (`.claude/rules/`)

They load by themselves when a matching file is read. Read the relevant one by hand when working on a topic
without opening its files (e.g. answering a question, writing a new script):

- `scraping.md` — unplayed/repeated maps, new raw columns, idempotency and re-scrape, logs and economy tabs,
  closed stages, incomplete stats.
- `identidad.md` — `player_id_vlr`, `team_id_vlr`, tags renamed by vlr.
- `tablas.md` — XvY situations, tournament hierarchy, lookups, `table_players` / `table_teams`, `team_path`.
- `eventos.md` — `events.json` fields (`format`, `stage`, `region`, `end_date`, `slots`), `teams.relevant`.
- `upload-logs.md` — incremental upload and `--full`, Actions, logs archive, csv merge driver, credentials.
- `encoding.md` — latin-1 / utf-8 handling.

## Always true

- **The user handles every `git commit` and `git push`.** Never run them and don't offer to: leave the changes in the
  working tree and end by listing which files are left to commit.
- `main` is production (the daily cron runs whatever is there, and failing tests don't stop it). Before editing
  `parsers.py`, `tables.py`, `upload.py`, other pipeline logic, `sql/` or workflows while on `main`, say so and suggest
  a branch name (`fix/...`, `feat/...`). Not needed for `events.json`, `relevant_teams.json`, docs, small `lookups.py`
  additions or `csv/` data: those go straight to `main`.
- When finishing, propose the commit message (what changed and why, not "update events"), and split the files into
  separate commits when they cover different topics; never mix code with `csv/`.
- A player is `player_id_vlr` and a team is `team_id_vlr`; never identify or join by nick or tricode alone.
- `git pull` before running anything locally (the bot commits `csv/`). `logs pull` before working locally and
  `logs push` after scraping, and tell the user to commit
  `csv/logs_manifest.json` together with `csv/scrape_log.csv`.
- Text from vlr's html is utf-8 bytes decoded as latin-1: never call `lower()` / `upper()` / `strip()` / `split()`
  on it (use `parsers.html_text` / `html_words`). If team names fail to join, suspect encoding first.
- Upload is incremental: after changing table-building code or lookups, existing matches need `upload --full`.
- The upsert never deletes: changing a PK-forming rule leaves orphan rows in Supabase.
- Keep finished events in `events.json` (`"active": false`), or their stage/region overrides are lost.
- The csv own the columns they upload: fix values in code/lookups, not by hand in Supabase.
- **`basic_match_info`** — a dict produced by `get_basic_match_info(soup, url)` and threaded through every
  extractor and save function. It is the single source of match context (teams, event, date, source_url, bo).
- **ID scheme** — `series_id` is parsed from the match URL via `re.search(r"vlr\.gg/(\d+)", url)`;
  `map_id = f"{series_id}-{map}"`. Joins across tables rely on these. Region/tournament IDs (`reg_*`, `tour_id`)
  are assigned from the normalized tournament folder name.
- **`map == "all"` rows** are aggregate rows from vlr and must be filtered out before per-map processing.

## Environment & running

- `requirements.txt` is a **pip** file (what Actions installs; includes `supabase`, needed only by `upload`):
  `python -m pip install -r requirements.txt`. The old conda spec (Python 3.11, win-64) is `environment.conda.txt`:
  `conda create --name <env> --file environment.conda.txt` (it has no `supabase`; pip-install it on top).
- Core stack: `beautifulsoup4` + `urllib` (scraping), `pandas`/`numpy` (processing).
- Set `PYTHONIOENCODING=utf-8` on Windows (the console default mangles non-ASCII team names).
- `README.md` is the public overview; `COMMANDS.md` has the day-to-day commands.

## Package modules (`vlr_pipeline/`)

- **`scraper.py`** — driver: `linkExtractor` (event page -> completed matches), `scrape_event`, `process_match`.
- **`parsers.py`** — one extractor per vlr tab (overview, performance, economy, logs), all fed `basic_match_info`.
- **`save.py`** — per-tournament CSVs in `csv/<normalized_tournament>/` with prefixes `draft_`, `player_stats_`,
  `player_performance_`, `round_detail_`, `team_economy_`, `round_buy_`, `round_events_`, `error_match_`.
- **`tracking.py`** — `csv/scrape_log.csv`. **`fetch.py`** — `soup_open` (timeout, retries).
- **`tables.py`** — consolidation. `concat_csv_from_different_folders(folder, prefix)` reads every per-tournament
  CSV with a given prefix across `csv/*/`; the `build_*` functions write the dimension/fact tables in
  `tables/table_*.csv` (`build_all` runs them in dependency order). **`lookups.py`** — hand-kept lists.
- **`upload.py`** — Supabase upsert. `upload-grid` (local only, never in Actions) upserts dbt's GRID exports
  (`grid/exports/table_team_orbs.csv` → `team_orbs`, `GRID_FILES_TO_UPLOAD`) in full.
  **`logs_archive.py`** — logs csv in Supabase Storage. **`config.py`** — `events.json`, env file.
  **`cli.py`** — argparse entry point.
- **`grid.py`** — ingestion of the GRID API (Valorant, Open Access; `GRID_API_KEY`): `python -m vlr_pipeline grid
  {catalog,states,sync}` writes raw JSON to `grid/raw/` (gitignored, licensed data): `series_catalog.jsonl`
  (Central Data) and `series_state/<id>.json.gz`. Extraction only; modelling is dbt's (`dbt/`). API quirks
  (null fields are omitted, rate limit comes as a GraphQL error with HTTP 200, version-gated fields) are in
  `handoff/GRID_NOTES.md`; plan in `handoff/DBT_PLAN.md`.
- **`scripts/export_groups.py`** — group-stage `standings.csv` / `h2h.csv` into `intermediate/groups/` from
  `tables/` plus a hand-made `tables/table_groups.csv` (contract in `handoff/archivado/INPUT_CONTRACT.md`). It was the last
  section of `csv_process.ipynb`; not part of `process`, run it by hand.

## Tests

`python -m pytest` (pytest isn't in requirements.txt; CI installs it in `.github/workflows/tests.yml`, which also runs
after each pipeline run). `test_parsers.py` runs `process_match` offline on gzipped html in `tests/fixtures/html/<series_id>/`
and compares with `tests/fixtures/expected/`; `test_lookups.py` fails when `csv/` has a map/agent missing from
`lookups.py`; `test_primary_keys.py` builds tables from `csv/` and applies `upload.validate_rows` to every PK in
`FILES_TO_UPLOAD`. CLI exit codes: partial scrape failure returns 0 plus a `::warning::` under Actions; 2 is argparse only.

What to run (the full suite takes ~12 min, almost all of it `test_primary_keys.py`; the rest takes ~35 s):

- Only `events.json` / `relevant_teams.json`: `test_match_format.py test_tournament_hierarchy.py
  test_tournament_slots.py test_relevant_teams.py`.
- Any other code change: `python -m pytest --ignore=tests/test_primary_keys.py`.
- `tables.py`, `lookups.py`, `upload.py`, or anything that affects PKs or raw csv columns: the full suite, in background.

## Data layout

- `csv/<tournament>/` — raw per-tournament scraper output (one subfolder per event).
- `tables/` — consolidated star-schema output (the deliverable; not in git, uploaded to Supabase).
- `backup/` — archived older tournaments and prior `tables/` snapshots.
- `ROADMAP.md` — done/pending work; update it when finishing or adding a feature.
- `handoff/` — docs exchanged with other repos (rktdata, rviewer, GroupCalculator: contracts, change notices).
  Gitignored on purpose: every new doc of this kind goes there, never at the root or in git.
  Only pending docs and live references (DBT/GRID plan, tournament hierarchy contract) stay at its root; docs already
  processed or no longer used go to `handoff/archivado/`.
