"""year / stage / subregion de table_tournament (handoff/VLR_SCRAPER_TOURNAMENT_HIERARCHY.md)."""

import pytest

from vlr_pipeline.tables import tournament_hierarchy

# valores cargados a mano en Supabase el 2026-11-08: el scraper tiene que producir lo mismo
EXPECTED = {
    **{f"vct_2026_{r}_kickoff": (2026, "kickoff", None) for r in ("americas", "emea", "pacific", "china")},
    **{f"vct_2026_{r}_stage_1": (2026, "stage_1", None) for r in ("americas", "emea", "pacific", "china")},
    **{f"vct_2026_{r}_stage_2": (2026, "stage_2", None) for r in ("americas", "emea", "pacific", "china")},
    "valorant_masters_santiago_2026": (2026, "masters", None),
    "valorant_masters_london_2026": (2026, "masters", None),
    "esports_world_cup_2026": (2026, "ewc", None),
    "valorant_champions_2026": (2026, "champions", None),
    # tour_id en forma html ("são" leido como latin-1), como queda en build_region_tournament
    "game_changers_2026_championship_sÃ£o_paulo": (2026, "game_changers", None),
    "vct_2027_america_kickoff_-_north_america_open_qualifier": (2027, "open_qualifier", "North America"),
    "vct_2027_america_kickoff_-_latam_north_open_qualifier": (2027, "open_qualifier", "LATAM North"),
    "vct_2027_america_kickoff_-_latam_south_open_qualifier": (2027, "open_qualifier", "LATAM South"),
    "vct_2027_emea_kickoff_-_europe_qualifier": (2027, "open_qualifier", "Europe"),
    # agregados 2026-11-09 (no estaban en la tabla de rviewer)
    "vct_2027_emea_kickoff_-_mena_qualifier": (2027, "open_qualifier", "MENA"),
    "vct_2027_america_kickoff_-_brazil_open_qualifier": (2027, "open_qualifier", "Brazil"),
    # 2026-11-11: tour_id y subregion en forma html ("ü" leido como latin-1); lower() sobre el tour_id
    # sin decodificar daba "tã¼rkiye" y la subregion salia "Tã¼Rkiye"
    "vct_2027_emea_kickoff_-_tÃ¼rkiye_qualifier": (2027, "open_qualifier", "TÃ¼rkiye"),
}


def test_normalize_filename_html_form():
    """La carpeta / tour_id sale del event en forma html: decodificar antes de lower()."""
    from vlr_pipeline.save import normalize_filename

    assert normalize_filename("VCT 2027: EMEA Kickoff - TÃ¼rkiye Qualifier") == (
        "vct_2027_emea_kickoff_-_türkiye_qualifier"
    )
    assert normalize_filename("Game Changers 2026: Championship SÃ£o Paulo") == (
        "game_changers_2026_championship_são_paulo"
    )
    # ya decodificado (nombre de carpeta): no cambia
    assert normalize_filename("vct_2027_emea_kickoff_-_türkiye_qualifier") == (
        "vct_2027_emea_kickoff_-_türkiye_qualifier"
    )


@pytest.mark.parametrize("tour_id, expected", EXPECTED.items())
def test_current_tournaments(tour_id, expected):
    assert tournament_hierarchy(tour_id) == expected


def test_closed_qualifier():
    assert tournament_hierarchy("vct_2027_america_kickoff_-_latam_south_closed_qualifier") == (
        2027, "closed_qualifier", "LATAM South",
    )
    # 2026-11-22: "Qualifier Playoffs" es el closed (antes caia en open_qualifier por "qualifier")
    assert tournament_hierarchy("vct_2027_america_kickoff_-_north_america_qualifier_playoffs") == (
        2027, "closed_qualifier", "North America",
    )
    assert tournament_hierarchy("vct_2027_america_kickoff_-_brazil_qualifier_playoffs") == (
        2027, "closed_qualifier", "Brazil",
    )


def test_unknown_stage_and_subregion_warn(caplog):
    assert tournament_hierarchy("challengers_2027_ascension_americas") == (2027, None, None)
    assert tournament_hierarchy("vct_2027_pacific_kickoff_-_mongolia_open_qualifier") == (
        2027, "open_qualifier", "Mongolia",
    )
    # 2026-11-17: las de Pacific ya estan en lookups, sin numero de qualifier
    assert tournament_hierarchy("vct_2027_pacific_kickoff_-_southeast_asia_qualifier_1")[2] == "Southeast Asia"
    assert "stage desconocido" in caplog.text
    assert "subregion nueva" in caplog.text


def test_explicit_stage_wins_over_patterns(caplog):
    """Un offseason se marca a mano (handoff/VLR_SCRAPER_OFF_SEASON.md) y pisa a STAGE_PATTERNS."""
    assert tournament_hierarchy("red_bull_home_ground_2026", "off_season") == (2026, "off_season", None)
    assert tournament_hierarchy("spike_masters_invitational_2026", "off_season") == (2026, "off_season", None)
    assert "stage desconocido" not in caplog.text


def test_off_season_reaches_table_tournament(tmp_path, caplog):
    import json

    from vlr_pipeline.tables import build_region_tournament

    url = "https://www.vlr.gg/event/matches/{id}/{slug}/?series_id={series}"
    events = [
        {"name": "RB", "url": url.format(id=3121, slug="red-bull-home-ground-2026", series=6014),
         "active": False, "stage": "off_season"},
        {"name": "Regional", "url": url.format(id=9, slug="some-cup-2026", series="all"),
         "active": True, "stage": "off_season", "region": "emea"},
        {"name": "Regional 2", "url": url.format(id=9, slug="some-cup-2026", series=1),
         "active": True, "region": "pacific"},  # contradice al anterior: queda emea
    ]
    events_file = tmp_path / "events.json"
    events_file.write_text(json.dumps({"events": events}), encoding="utf-8")
    csv_dir = tmp_path / "csv"
    for folder in ("red_bull_home_ground_2026", "some_cup_2026", "vct_2026_emea_stage_1"):
        (csv_dir / folder).mkdir(parents=True)
    tables_dir = tmp_path / "tables"
    tables_dir.mkdir()

    _, df = build_region_tournament(str(csv_dir), str(tables_dir), str(events_file))
    rows = df.set_index("tour_id")[["reg_id", "stage", "subregion"]].to_dict("index")
    assert rows["red_bull_home_ground_2026"] == {"reg_id": "reg_4", "stage": "off_season", "subregion": None}
    assert rows["some_cup_2026"] == {"reg_id": "reg_1", "stage": "off_season", "subregion": None}
    assert rows["vct_2026_emea_stage_1"] == {"reg_id": "reg_1", "stage": "stage_1", "subregion": None}
    assert "queda 'reg_1'" in caplog.text


@pytest.mark.parametrize("extra, message", [
    ({"stage": "masters"}, "stage invalido"),
    ({"region": "reg_1"}, "region invalido"),
])
def test_invalid_overrides_fail_on_load(tmp_path, extra, message):
    import json

    from vlr_pipeline.config import load_events

    path = tmp_path / "events.json"
    path.write_text(json.dumps({"events": [{"name": "x", "url": "u", "active": True, **extra}]}), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_events(str(path))


@pytest.mark.parametrize("tour_id, expected", [
    # 2026-12-15: etapas finales hacia el Kickoff 2027, juntan subregiones (sin subregion) y no son kickoff.
    # 2026-12-21: stage propio, final_qualifier (rviewer, handoff/VLR_SCRAPER_FINAL_QUALIFIER.md)
    ("vct_2027_america_kickoff_-_latam_final", (2027, "final_qualifier", None)),
    ("vct_2027_america_kickoff_-_last_chance_qualifier", (2027, "final_qualifier", None)),
    ("vct_2027_pacific_kickoff_-_last_chance", (2027, "final_qualifier", None)),
    ("vct_2027_pacific_kickoff_-_sea_qualifier_playoffs", (2027, "closed_qualifier", "Southeast Asia")),
    ("vct_2027_pacific_kickoff_-_thailand_qualifier_2", (2027, "open_qualifier", "Thailand")),
])
def test_final_qualifier_stages(tour_id, expected, caplog):
    assert tournament_hierarchy(tour_id) == expected
    assert not caplog.records
