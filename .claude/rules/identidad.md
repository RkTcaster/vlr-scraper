---
paths:
  - "vlr_pipeline/tables.py"
  - "vlr_pipeline/parsers.py"
  - "vlr_pipeline/lookups.py"
  - "scripts/backfill_*.py"
  - "sql/*team_id*"
  - "sql/*player_id*"
---

# Identidad de jugadores y equipos

- **Player identity (`player_id_vlr`, 2026-11-07)** — a player is vlr's `/player/<id>/`, never the nick: two
  players can share a nick on the same team (785988, LATAM South: two "Splotza" in RADI, 69551 and 50487).
  Only the overview links to the player, so `get_player_stats` writes `player_id_vlr` to `player_stats_`, and
  performance / logs rows get it at table-build time from `player_keys` + `resolve_player_ids` (`tables.py`): by
  `map_id + nick`, and when the nick repeats in that map, by agent (raw `agent` in performance, `by_agent` /
  `victim_agent` in round_events, `agent` in round_buy; agent names are compared lowercased because the overview
  says `Jett` and the logs JSON `jett`). Old performance/events csv have no agent column, which is fine: repeated
  nicks only exist in series scraped after it was added. `table_players` has one row per `player_id_vlr` (PK);
  `player_id = <team>_<nick>` stays as a non-unique legacy column for rktdata. Supabase PKs: `players
  (player_id_vlr)`, `player_stats` / `player_performance (map_id, player_id_vlr)`; logs tables add `*_id_vlr`
  columns (`player_N_team_x_id` in round_buy). Schema change: `sql/player_id_vlr.sql` (empties the three tables,
  then `upload --full`). Some qualifier players have no vlr profile (nick with `mod-tbd`, no link):
  `raw_player_ids` gives them the real id of the same `(team, nick)` if vlr created the profile later and there
  is exactly one, else `tbd_<team>_<nick>`. Nicks are matched with `match_nick` (all whitespace collapsed:
  the overview keeps double spaces, performance does not). Performance/logs rows that still resolve to no id
  are dropped with a warning (`drop_without_player_id`); raw `player_stats_` with an empty id column (scraped
  before it existed) are filled by `scripts/backfill_player_ids.py` (1 overview request per match; run for every
  match on 2026-11-07). Split html text with `parsers.html_words` (ASCII whitespace only), never `str.split()`:
  latin-1-decoded utf-8 contains `\xa0`/`\x85` bytes that `split()` treats as spaces.
- **Team identity (`team_id_vlr`, 2026-11-10, phase 1)** — a team is vlr's `/team/<id>/`, never the tricode:
  20 tags are shared by unrelated teams (`THE` in four qualifiers, `FUR` = FURIA and a Brazil qualifier team) and
  785082 is `FAKE` vs `FAKE`. `get_team_ids` reads the match header (`a.match-header-link` `mod-1`/`mod-2`);
  `round_detail_` stores `team_a_id_vlr`, `team_b_id_vlr`, `team_a_name`, `team_b_name` and `player_stats_`
  stores `team_id_vlr` **by ovw-table position** (first table of each map = team_a), never by tag. At build time
  `team_keys` + `resolve_team_ids` (`tables.py`) give the id by `(series_id, tag)` when the tag is unique in that
  series; anything without an id becomes `tbd_<TAG>` (team without a vlr page, or csv not backfilled:
  `scripts/backfill_team_ids.py`, 1 overview request per series). `table_teams` has one row per `team_id_vlr`
  (Supabase PK) with `team_id` (tag, no longer unique) and `name` from the team's latest match; `players`,
  `player_stats` and `round_info` (`team_a_id_vlr`/`team_b_id_vlr`) carry the id. Schema change:
  `sql/team_id_vlr.sql` (paso A, `upload --full`, paso B restores rviewer's manual `teams.relevant`).
  **Phase 2 (2026-11-13, rviewer's request)** adds id columns *next to* every tag column, without touching
  `team_map_round_id`: `draft` (`team_id_vlr`, `rival_id_vlr`), `team_economy` / `round_buy` / `round_summary`
  (`team_a_id_vlr`, `team_b_id_vlr`, plus `fb_team_id_vlr`), `round_events` (`team_id_vlr`,
  `victim_team_id_vlr`), `player_performance` (`team_id_vlr`), and `tournament_played` whose PK is now
  `(tour_id, team_id_vlr)` (`teamA` = the team's latest tag in that tournament). A player's team comes from
  `player_keys` (`player_team_ids`: overview position, by `map_id + player_id_vlr`), falling back to the tag
  against round_info (`side_team_ids`); events compare teams by id (side, team kill, trades, kills per team), and
  round_buy's `which` uses the player's team, so 785082 works. Drafts that carry the team name instead of the tag
  get the other team of the series (`draft_team_ids`). `team_path` is `teams/<TAG>.png` for the team with the
  most series under a tag and `teams/<team_id_vlr>.png` for the others. `team_economy` PK is
  `team_map_round_id`. Schema change: `sql/team_id_vlr_fase2.sql` + `upload --full`. Tags are still in the
  PKs, so `team_aliases` / `canonical_teams` stay.
- **Team tags renamed by vlr** — `round_detail` was scraped months ago, so `round_info` holds the tricode the
  team had back then, while a tab scraped today brings the current one (DRX -> KRX, 6 series of
  `vct_2026_pacific_kickoff`). Every logs table therefore takes `team_map_round_id` **and** `team_a`/`team_b` from
  `round_info` (join on `map_id + round`), never from its own raw tags — what is kept from the raw file is vlr's
  positional order (its team 1 is `teamA` in every tab), which is what makes `player_N_team_a` line up.
  `canonical_teams` (`tables.py`, list in `lookups.py: team_aliases`) rewrites a tag **only when it matches
  neither team of that round**: the rename happened mid-season, so old series legitimately say DRX and new ones
  KRX, and a global replace breaks one or the other. A tag that survives unmapped is logged as a warning by
  `build_round_events` and `build_round_situations` — that is the signal to add it to `team_aliases`.
