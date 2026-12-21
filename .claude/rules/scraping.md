---
paths:
  - "vlr_pipeline/parsers.py"
  - "vlr_pipeline/scraper.py"
  - "vlr_pipeline/save.py"
  - "vlr_pipeline/tracking.py"
  - "tests/test_parsers.py"
---

# Scraping y parsers

- **Unplayed maps** — vlr shows the next map of a series that ended early (map 3 of a 2-0) and maps never
  played (W.O., `TBD`) with an empty round grid and 0 stats. `parsers.game_was_played` (grid present, no
  `rnd-sq mod-win`) drops them from `player_stats_` and from round_detail's map list; before that, an unplayed
  map *before* a played one gave its name to the played map's rounds (787286, 787408, 788432, 788465).
  `tables.drop_unplayed_maps` drops player_stats/performance rows whose `map_id` has no round_detail.
- **Repeated maps (2026-12-06)** — vlr sometimes loads a map as a copy of an earlier one (794846: map 3 "Abyss"
  = map 1, same duration, score, rounds and stats, different `data-game-id`). Both would get the same `map_id`
  and break every PK on upload. `parsers.drop_repeated_maps` removes a played game whose map name already
  appeared in the series (its `vm-stats-game` div and nav item), on the overview, performance and economy
  pages, with a warning in `process_match`. If vlr later loads the real map, force a re-scrape of the series.
- **New raw columns** — the `save_*` functions append through `save.append_dict_rows`, which rewrites an
  existing csv once (byte-safe, latin-1) adding any column the parser now produces, so a parser can gain a column
  without leaving appended rows misaligned under an old header. Add new columns at the **end** of the parser's
  dict: that keeps existing columns in place and the fixtures diff readable.
- **Idempotency** — `csv/scrape_log.csv` (`vlr_pipeline/tracking.py`) has one
  row per match keyed by `series_id` (never the full URL: vlr changes the slug when a `tbd-...` match gets teams)
  with `status` ok/error/skipped, last error, attempts. `linkExtractor` only returns `Completed` cards from the event
  page; `scrape_event` skips ok/skipped (and errors after 3 attempts) without fetching the match. `process_match`
  purges the match's rows from its tournament CSVs before extracting, so retries never duplicate. If the log is
  missing it is bootstrapped from `draft_*.csv` (ok) and legacy `error_match_*.csv` (error).
- **Logs tab** — `get_round_logs` requests `?game=<game_id>&tab=logs` once per played map (each page holds every
  round of that map). `round_buy_` is long (one row per player-round, `slot` = vlr's order); `round_events_` has
  kills/plant/defuse (`pos` = victim/spike, `from` = killer). `table_round_buy` pivots buys to one row per round,
  PK `team_map_round_id` (same `sort_teams` rule as round_info). `table_round_events` (PK `team_map_round_id, ev_index`) and
  `table_round_summary` (per round: first blood, plant, defuse, kills/trades) come from `round_events_` joined to
  round_info on `map_id + round`; trades use a 3 s window (`TRADE_WINDOW`), team kills (spike/fall) are excluded. Matches scraped before this have `has_logs` empty
  in scrape_log: `python -m vlr_pipeline backfill-logs [--limit N] [--tournament X]` fills them without touching
  status/attempts. The Supabase tables are created by hand from `sql/round_buy.sql` and `sql/round_events.sql`.
- **Economy tab** — since 2026-10 vlr renders it as a div grid (`vlr-rounds-row-col`, `ecc-c`/`ecr-bank` with
  `mod-t1` = team_a); `add_economy_rounds_grid` parses it, the old `mod-econ` table parser stays for old fixture html.
  vlr now rounds the loadout value to 0.1k and shows only 24 rounds (no overtime economy). If `process_match` fails
  midway it purges the rows it already saved, so partial matches never reach the upload.
- **Closed stage inside a qualifier event (2026-11-22)** — vlr puts some closed qualifiers as a stage of the
  open's event (MENA/Türkiye/South Asia "Playoffs", Oceania "Main Event"). `parsers.stage_event` reads the stage
  from the match `<title>` (3rd field, never the slug: vlr truncates it) and, for an event that says "Qualifier"
  but not "Playoffs", saves the match under `<event> Playoffs` (own `tour_id`, `closed_qualifier`, same
  subregion), like Americas' separate "Qualifier Playoffs" events. `CLOSED_STAGES` holds the stage names.
  `process_match` also purges the match from the open's folder (`purge_open_folder`), so re-scraping a match
  saved under the open moves it.
- **Incomplete stats (China events, 2026-12-14)** — vlr shows events played in China (Radiant International
  Invitational 2026) with the overview only: no performance/economy/logs, no rating/KAST/HS% and no T/CT split,
  and Bo1s without draft note. `get_player_stats` writes a stat vlr leaves empty as `MISSING_STAT` (None, an
  empty cell; it used to be 0.0, which polluted averages), `build_player_stats` casts ints as nullable `Int64`,
  and `player_stats` is in `upload.EMPTY_AS_NULL`. Rows scraped before 2026-12-14 keep their 0s.
