"""Stats que vlr no muestra (eventos de China) quedan vacias, no en 0."""

from bs4 import BeautifulSoup

from vlr_pipeline.parsers import get_player_stats

# fila del overview como la de 797957 (Radiant International Invitational 2026): rating, KAST y HS%
# vacios, kills solo con mod-both (sin split T/CT)
HTML = """
<div class="vm-stats-game" data-game-id="300376">
  <div class="map"><span style="position: relative;">Corrode</span><div class="map-duration">-</div></div>
  <div class="ovw-table"><div class="ovw-row">
    <div class="ovw-player-name">lukxo</div><div class="ovw-player-tag">LEV</div>
    <a href="/player/28716/lukxo"></a>
    <div data-col="rating2"><span class="side mod-both"></span><span class="side mod-t"></span><span class="side mod-ct"></span></div>
    <div data-col="acs"><span class="side mod-both">384</span><span class="side mod-t"></span><span class="side mod-ct"></span></div>
    <div data-col="kills"><span class="side mod-both">28</span></div>
    <div data-col="kast"><span class="side mod-both"></span></div>
  </div></div>
</div>
"""


def test_empty_cells_are_missing_not_zero():
    soup = BeautifulSoup(HTML, "html.parser")
    info = {"date": "2026-12-06 03:00:00", "event": "e", "source_url": "https://www.vlr.gg/797957/x"}
    stats = get_player_stats(soup, info)
    row = {key: values[0] for key, values in stats.items()}
    assert row["acsBoth"] == 384.0 and row["killsBoth"] == 28.0
    for key in ("ratingBoth", "acsT", "killsT", "killsCT", "kastBoth", "hsBoth"):
        assert row[key] is None, key
