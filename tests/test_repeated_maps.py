"""Mapa repetido en una serie: vlr cargo el mapa 3 de 794846 como copia del mapa 1 (Abyss).

Las filas de los dos mapas tendrian el mismo map_id (794846-Abyss) y el upload falla por PK
duplicada; process_match tiene que quedarse solo con el primero. El fixture no tiene
logs_298917.html.gz: si algun parser pidiera los logs del mapa repetido, el test falla.
"""

import pandas as pd

from vlr_pipeline.scraper import process_match

URL = "https://www.vlr.gg/794846/university-war-vs-el-legado-vct-2027-america-kickoff-latam-south-qualifier-playoffs-lbf"


def read_prefix(folder, prefix):
    (path,) = folder.rglob(f"{prefix}*.csv")
    return pd.read_csv(path, encoding="utf-8", dtype=str, keep_default_na=False)


def test_repeated_map_is_dropped(offline_vlr, tmp_path):
    result = process_match(URL, folder=str(tmp_path), encoding="iso-8859-1")
    assert result["status"] == "ok", result["error"]

    round_detail = read_prefix(tmp_path, "round_detail_")
    assert sorted(round_detail["map"].unique()) == ["Abyss", "Haven"]
    assert not round_detail.duplicated(["map", "round"]).any()

    stats = read_prefix(tmp_path, "player_stats_")
    assert set(stats["map_id_vlr"]) == {"298915", "298916", "all"}

    performance = read_prefix(tmp_path, "player_performance_")
    per_map = performance[performance["map"] != "all"]
    assert not per_map.duplicated(["map", "player"]).any()

    economy = read_prefix(tmp_path, "team_economy_")
    assert not economy.duplicated(["map", "round"]).any()

    events = read_prefix(tmp_path, "round_events_")
    assert set(events["map_id_vlr"]) == {"298915", "298916"}
