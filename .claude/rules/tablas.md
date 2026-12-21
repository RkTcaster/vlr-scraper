---
paths:
  - "vlr_pipeline/tables.py"
  - "vlr_pipeline/lookups.py"
  - "sql/**"
---

# Tablas

- **XvY situations** — `table_round_situations` (PK `team_map_round_id, seg_index, team`) has one row per
  (round, segment, team): a segment is a stretch of the round with the alive count already settled. Kills are
  grouped into chained clusters (a kill joins if it is <= `SETTLE_WINDOW` after the previous kill *of the cluster*)
  and the state only counts `SETTLE_WINDOW` s after the cluster's last kill, so a trade never produces a 5v4 that
  was never played; `seg_index` 0 is the opening 5v5. Alive counts come from the **set** of dead players
  (`victim_id_vlr`, nick only as fallback) grouped by `victim_team` (never by the legacy `victim_id`, which carries
  the player's most recent team); team kills count as deaths, and
  vlr does not log resurrects, so those rounds are flagged `has_revive` instead of yielding impossible counts.
  `round_win` always comes from `rndA`/`rndB`: **0 alive does not decide the round** (a wiped team wins if the
  planted spike detonates). Economy comes from `round_buy` (a round-start snapshot) in three sets: `*_start`,
  `*_alive` and `*_rival_alive`. `table_situation_stats` aggregates win rate per tournament/team/side/situation and
  is **not uploaded** (like `table_agent_info`); neither is `round_situations` yet — see `ROADMAP.md`.
- **Tournament hierarchy** — `table_tournament` has `year` / `stage` / `subregion` for rviewer's
  Year → Region → Subregion → Tournament filter (`tournament_hierarchy` in `tables.py`, contract in
  `handoff/VLR_SCRAPER_TOURNAMENT_HIERARCHY.md`). They are parsed from `tour_id`; `stage` is a fixed set
  (`STAGE_PATTERNS`), `subregion` only for qualifiers with chip texts from `lookups.subregion_names`;
  multi-subregion stages after the closed (`MULTI_SUBREGION_STAGES`: LATAM Final, Last Chance) are
  `final_qualifier` with no subregion (2026-12-21, rviewer's `handoff/VLR_SCRAPER_FINAL_QUALIFIER.md`; before that
  they were `closed_qualifier`), and the Americas "Last Chance Qualifier" is not renamed to "... Playoffs" by `stage_event`. An unknown
  stage goes null and a new subregion goes Title Case, both with a warning — add it and tell rviewer. The csv owns
  these columns (upsert overwrites manual edits), so they must always be computed; empty cells go as NULL
  (`tournament` is in `upload.EMPTY_AS_NULL`). `table_teams.subregion` (2026-11-17) follows the same vocabulary:
  the fixed value in `lookups.team_subregions` (partner teams, seeded from rviewer's manual Supabase values),
  else the subregion of the latest qualifier the team played (`team_subregions_played`), else NULL. The csv owns
  `teams.subregion` too: change a partner team in `lookups`, never in Supabase.
- **Manual lookup lists** — new maps and agents must be added by hand to the hardcoded lists in
  `vlr_pipeline/lookups.py` (map_info / agent_path_name), otherwise their rows won't get IDs/images
  (`tests/test_lookups.py` fails when one is missing).
- `table_players`: one row per `player_id_vlr` (see "Player identity"); nick, `team_id` and the legacy
  `player_id = <team>_<player>` come from the player's most recent match;
  `table_teams` includes draft `team` and `rival`, plus `team_path = teams/<letters and digits of team_id>.png` (logos in
  rviewer; `tables.logo_key`, 2026-11-26: `GEN.GC` -> `GENGC.png`, `100%MIRA` -> `100MIRA.png`, `#BR01` -> `BR01.png`;
  accents stay; `team_id` keeps the raw tag; a tag that collides once cleaned goes by `team_id_vlr` like a shared tag; see `handoff/archivado/SCRAPER_TEAM_PATH.md`). `find_files_by_prefix` sorts files so output doesn't depend on OS
  (os.walk order differs on Linux). Changing a PK-forming rule leaves orphan rows in Supabase (upsert never deletes);
  see `handoff/archivado/RKTDATA_CAMBIO_PLAYERS.md` for the 2026-09-14 players change handed off to the rktdata repo.
