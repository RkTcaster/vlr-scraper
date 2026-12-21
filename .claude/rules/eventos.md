---
paths:
  - "events.json"
  - "relevant_teams.json"
  - "vlr_pipeline/config.py"
  - "scripts/relevant_teams.py"
  - "sql/relevant_teams.sql"
  - "sql/tournament_slots.sql"
---

# Eventos y equipos relevantes

- **Match format** — an event in `events.json` may carry `"format": "reduced"` (default `full`) for qualifiers
  where vlr has no draft (no bans, no decider map). `scrape_event` writes it to scrape_log's `match_format`
  (and re-syncs already-logged matches with no requests); `build_ids` / `build_region_tournament` read it into
  `table_match_id.match_format` (full/reduced) and `table_tournament.match_format` (full/reduced/mixed). Supabase
  columns come from `sql/match_format.sql`. Reduced matches have no `draft_` rows, so `table_teams` also takes
  teams from `round_detail`. Forfeits (`forfeited by X`) are `skipped` with error `forfeit`, and any rows from an earlier scrape are
  purged (vlr can turn a played match into a forfeit after a disqualification, 784786; the tournament comes from
  `scraper.title_event` because the page has no tricodes). Small teams' logs tab
  can bring the tag in another case (`Rvan` vs `RVAN`). **Team tags are always uppercase in `tables/`**
  (2026-11-07): `upper_tag` runs on every tag column (`TEAM_TAG_COLUMNS`) when raw csv are read
  (`concat_csv_from_different_folders`, round_buy/round_events), so every PK, join and `team_path` uses the
  uppercase tricode while raw `csv/` keeps vlr's case. It decodes the html form first (`MÃ¶rk` -> `MÖRK`).
  `same_team_case` stays as a no-op safety net before `team_aliases` (whose keys must be uppercase).
- **Off-season events (2026-12-14, rviewer's request)** — an event may carry `"stage": "off_season"`
  (`config.EVENT_STAGES`) and `"region": "<lookups.region_name>"`; `tables.event_overrides` matches them to the
  `tour_id` by `event_key` (all events, active or not) and they override `STAGE_PATTERNS` / `region_by_id` in
  `table_tournament`. Never inferred from "no pattern matched": rviewer reads a null stage as an unclassified
  circuit event. Keep finished events in `events.json`, or the next upsert nulls the stage.
- **Event end date** — an event may carry `"end_date": "YYYY-MM-DD"`; `config.load_events(only_active=True)` drops it
  once today (UTC) is past `end_date + END_DATE_GRACE_DAYS` (3), even with `"active": true` (`is_active`).
  `events.json` is never rewritten (the bot only commits `csv/`).
- **Event slots** — an event in `events.json` may carry `"slots": N` and `"relevant_teams": [tricodes]` (hand-written,
  in order, at most N; validated in `config.validate_slots`). `build_tournament_slots` writes
  `table_tournament_slots` (PK `tour_id, slot`, `team_id` empty = slot not decided yet), matching the event to its
  `tour_id` by `event_key` (ascii alphanumerics of the url slug vs the tour_id). Supabase table from
  `sql/tournament_slots.sql`. It never writes `teams.relevant` (the upload doesn't either: it's not in `table_teams.csv`).
- **`teams.relevant` (2026-11-15)** — relevant = teams that will play the next important tournament: during
  qualifiers, the ones advancing; once the tournament starts, its teams; every change is a full reset. Kept in
  `relevant_teams.json` (groups with a manual `teams` list of `{id, name}` and/or an `event` vlr url whose
  `/team/<id>/` links are read; `"active": false` parks a group). `scripts/relevant_teams.py` validates it against
  `tables/table_teams.csv` (duplicate id = error; id missing from teams or name not matching = warning), writes
  `sql/relevant_teams.sql` (one line per id with generated commas, in a transaction) and prints who enters/leaves
  vs Supabase; the SQL is pasted by hand in the SQL editor. Hand-written lists failed silently: a missing comma
  makes Postgres concatenate `'25222'` `'12889'` into one id.
