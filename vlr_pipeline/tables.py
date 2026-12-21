"""Consolidacion csv/<torneo>/*.csv -> tables/table_*.csv.

Cada build_* arma una tabla (o un grupo de tablas) y mantiene encoding iso-8859-1 en
lecturas y escrituras: ver "Encoding" en CLAUDE.md.
"""

import logging
import os
import re
from collections import Counter

import numpy as np
import pandas as pd

from vlr_pipeline.config import DEFAULT_EVENTS_FILE, DEFAULT_MATCH_FORMAT, load_events
from vlr_pipeline.lookups import (
    agent_path_name, map_info, region_id, region_name, subregion_names, team_aliases, team_subregions,
)
from vlr_pipeline.parsers import json_text
from vlr_pipeline.save import normalize_filename

logger = logging.getLogger(__name__)


def convert_k(valor):
    "remove k in money columns and change the format to int"
    try:
        if type(valor) == str:
            if 'k' in valor:
                return int(float(valor.replace('k', '')) * 1000)
        else:
            return int(valor)

    except:
        return int(valor)


def find_files_by_prefix(root_folder, prefix):
    matched_files = []
    for dirpath, dirnames, filenames in os.walk(root_folder):
        # os.walk no garantiza orden (en Linux/GitHub Actions depende del filesystem):
        # ordenamos para que las tablas salgan iguales en Windows y en Actions
        dirnames.sort()
        for file in sorted(filenames):
            if file.startswith(prefix):
                full_path = os.path.join(dirpath, file)
                matched_files.append(full_path)
    return matched_files


def concat_from_list(file_list, encoding='iso-8859-1'):
    dataframes = []
    for file in file_list:
        try:
            # solo la celda vacia es NaN: por defecto pandas tambien lee "NULL", "NA", "nan", "None"...
            # como NaN, y hay un equipo con tag NULL (Team Null, 24932, Europe Qualifier #2)
            df = pd.read_csv(file, encoding=encoding, keep_default_na=False, na_values=[""])
            if not df.empty:
                dataframes.append(df)
            else:
                logger.warning(f"empty file: {file}")
        except Exception as e:
            logger.warning(f"Error reading {file}: {e}")

    if dataframes:
        return pd.concat(dataframes, ignore_index=True)
    else:
        logger.warning("Load file fail")
        return pd.DataFrame()


# columnas con el tricode de un equipo en los csv crudos (draft, player_stats, performance,
# round_detail, team_economy, round_buy, round_events)
TEAM_TAG_COLUMNS = ("team", "rival", "teamA", "teamB", "team_a", "team_b", "by_team", "victim_team")


def upper_tag(tag):
    """Tricode en mayusculas: es la forma canonica de un equipo en todas las tablas (2026-11-07).

    vlr no es consistente: en los qualifiers el overview trae "Risi" y round_detail "RISI", la
    solapa logs "Rvan" y round_detail "RVAN", y algunos equipos tienen el tricode en mixto ("Sun").
    El tag viaja en la forma html (utf-8 leido como latin-1, ver "Encoding" en CLAUDE.md): se
    decodifica antes de upper() para que "MÃ¶rk" de "MÖRK" y no "MÃ¶RK".
    """
    if not isinstance(tag, str):
        return tag
    try:
        text = tag.encode("iso-8859-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return tag.upper()
    return text.upper().encode("utf-8").decode("iso-8859-1")


def logo_key(tag):
    """Nombre del logo de un tag en teams/: solo letras y digitos (2026-11-26).

    El path va a una url de rviewer y vlr permite cualquier cosa en el tricode: "100%MIRA" ("%"
    se lee como un escape), "#BR01" (fragmento), "R/VA", "RE:H", "7Z E", "GEN.GC". Se decodifica
    la forma html antes de filtrar (isalnum sobre "Ã\\x9c" cortaria el "Ü" de "KRÜ" a la mitad)
    y se devuelve en forma html, como el resto de la tabla. Vacio si el tag no tiene ninguno.
    """
    try:
        text = tag.encode("iso-8859-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        text = tag
    return "".join(c for c in text if c.isalnum()).encode("utf-8").decode("iso-8859-1")


def upper_team_tags(df):
    """upper_tag en todas las columnas de TEAM_TAG_COLUMNS que tenga df."""
    for column in TEAM_TAG_COLUMNS:
        if column in df:
            df[column] = df[column].map(upper_tag)
    return df


def concat_csv_from_different_folders(folder="csv", prefix=None):
    if prefix is None:
        logger.warning("Add a prefix")

    file_list = find_files_by_prefix(root_folder=folder, prefix=prefix)
    df_concat = concat_from_list(file_list)
    return upper_team_tags(df_concat)


def text_to_index(df, name, number=0, extra_id=""):
    name_id = name + '_id'
    df[name_id] = df.index + number
    df[name_id] = name + "_" + df[name_id].astype(str) + extra_id
    return df


def tournament_names(folder='csv'):
    tournament_list = []
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if os.path.isdir(path):
            tournament_list.append(name)
    return tournament_list


def region_by_id(touranment_name, region):
    # vlr a veces nombra la region en singular ("VCT 2027: America Kickoff - North America Open
    # Qualifier"): sin esto el torneo cae en global (reg_4). \b deja intacto "americas".
    name = re.sub(r"\bamerica\b", "americas", touranment_name.lower())
    for _, row in region.iterrows():
        if row['region'].lower() in name:
            return row['reg_id']
    return "reg_4"


# Etapas de rviewer en orden de chequeo: los qualifiers primero (su nombre trae "kickoff") y
# game changers antes que champions ("game_changers_2026_championship")
# etapas que juntan equipos de varias subregiones despues de los closed: final_qualifier sin subregion
# (2026-12-21, pedido de rviewer, handoff/VLR_SCRAPER_FINAL_QUALIFIER.md)
MULTI_SUBREGION_STAGES = r"\blast chance\b|\blatam final\b"

STAGE_PATTERNS = [
    ("closed_qualifier", r"\bclosed qualifier\b"),
    # vlr llama "Qualifier Playoffs" a los closed de Americas 2027 (NA 3179, Brazil 3183, LATAM 3184/3185);
    # los open dicen "Open Qualifier" y los que dicen solo "Qualifier" (MENA, Oceania...) siguen siendo open
    ("closed_qualifier", r"\bqualifier playoffs\b"),
    # 2026-12-15: ultimas etapas antes del Kickoff 2027 (LATAM Final 3188, Last Chance 3180 / 3236). Van
    # antes de "qualifier" y de "kickoff": "pacific kickoff - last chance" no es el kickoff
    ("final_qualifier", MULTI_SUBREGION_STAGES),
    ("open_qualifier", r"\bqualifier\b"),  # "open qualifier" y "europe qualifier" (2027)
    ("game_changers", r"\bgame changers\b"),
    ("ewc", r"\besports world cup\b"),
    ("champions", r"\bchampions\b"),
    ("masters", r"\bmasters\b"),
    ("kickoff", r"\bkickoff\b"),
    ("stage_1", r"\bstage 1\b"),
    ("stage_2", r"\bstage 2\b"),
]


def tournament_hierarchy(tour_id, stage=None):
    """(year, stage, subregion) del torneo para el filtro de rviewer.

    year es la temporada del nombre (los qualifiers del Kickoff 2027 se juegan en 2026),
    stage uno de STAGE_PATTERNS o None, subregion solo en qualifiers. Ver
    handoff/VLR_SCRAPER_TOURNAMENT_HIERARCHY.md. Un stage explicito (el "stage" del evento en
    events.json, como off_season) pisa a STAGE_PATTERNS: un offseason con "masters" en el nombre
    no es masters.
    """
    # tour_id llega en forma html ("tÃ¼rkiye"): lower() sobre eso rompe los bytes y la subregion no
    # se encontraba en subregion_names, que tiene texto real. La subregion vuelve en forma html
    # porque table_tournament.csv se escribe con iso-8859-1 (ver "Encoding" en CLAUDE.md)
    try:
        name = tour_id.encode("iso-8859-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        name = tour_id
    name = name.lower().replace("_", " ")
    year_match = re.search(r"\b(20\d\d)\b", name)
    year = int(year_match.group(1)) if year_match else None
    if year is None:
        logger.warning(f"tournament {tour_id}: sin year en el nombre")

    if stage is None:
        stage = next((stage for stage, pattern in STAGE_PATTERNS if re.search(pattern, name)), None)
    if stage is None:
        logger.warning(f"tournament {tour_id}: stage desconocido (va null, avisar a rviewer)")

    subregion = None
    if stage in ("open_qualifier", "closed_qualifier"):
        sub_match = re.search(r" - (.+?) (?:open |closed )?qualifier\b", name)
        if sub_match:
            raw = sub_match.group(1).strip()
            subregion = subregion_names.get(raw)
            if subregion is None:
                subregion = raw.title()
                logger.warning(
                    f"tournament {tour_id}: subregion nueva {subregion!r} "
                    "(agregar a lookups.subregion_names y avisar a rviewer)"
                )
        else:
            logger.warning(f"tournament {tour_id}: qualifier sin subregion en el nombre")
    return year, stage, json_text(subregion)


def sort_teams(team_string):
    split_teams = team_string.split("-", 2)
    map_info = split_teams[-1]
    sorted_teams = sorted(split_teams[0:2], key=str.lower)
    return "-".join(sorted_teams) + "-" + map_info


def tag_key(tag):
    """Tag en mayusculas para comparar. Los tags viajan en forma html (utf-8 leido como latin-1,
    ver CLAUDE.md): "Mörk" es "MÃ¶rk" y upper() da "MÃ¶RK", no "MÖRK" ("MÃRK"); se pasa a
    texto real antes de upper()."""
    if not isinstance(tag, str):
        return tag
    try:
        tag = tag.encode("iso-8859-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return tag.upper()


def same_team_case(tags, team):
    """Pone el tag como en team cuando solo difieren en mayusculas ("Rvan" -> "RVAN")."""
    differs = tags.notna() & (tags != team) & (tags.map(tag_key) == team.map(tag_key))
    return tags.mask(differs, team)


def canonical_teams(tags, team_a, team_b):
    """Tricodes renombrados por vlr -> los de round_info (ver team_aliases en lookups.py).

    Las solapas que se bajan hoy traen el tag actual, pero round_detail se scrapeo cuando el
    equipo se llamaba distinto, y round_info es la fuente de team_map_round_id y del lado.

    El alias se aplica **solo si el tag no es ninguno de los dos equipos de esa ronda**: vlr
    renombro a DRX en KRX a mitad de temporada, asi que las series viejas tienen DRX en
    round_info y las nuevas KRX, y un replace global rompe unas o las otras.

    Antes del alias se corrige la capitalizacion: en equipos chicos (qualifiers) la solapa logs
    trae el tag como "Rvan" y round_detail como "RVAN".
    """
    tags = same_team_case(tags, team_a)
    tags = same_team_case(tags, team_b)
    unknown = tags.notna() & (tags != team_a) & (tags != team_b)
    return tags.mask(unknown, tags.replace(team_aliases))


def match_id_vlr(url):
    match = re.search(r"vlr\.gg/(\d+)", url)
    if match:
        vlr_id = match.group(1)
        return vlr_id


def load_match_formats(csv_dir="csv"):
    """series_id -> match_format desde csv/scrape_log.csv (lo escribe scrape_event segun el
    "format" del evento en events.json). Sin log, o con la celda vacia, el match es full.

    Returns:
        pd.DataFrame: columnas series_id, tournament (forma html, = tour_id) y match_format
    """
    path = os.path.join(csv_dir, "scrape_log.csv")
    columns = ["series_id", "tournament", "match_format"]
    if not os.path.exists(path):
        return pd.DataFrame(columns=columns)
    df_log = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="iso-8859-1")
    if "match_format" not in df_log.columns:
        df_log["match_format"] = ""
    # scrape_log guarda tournament como texto real ("türkiye") y el tour_id de las tablas va en forma
    # html: sin esto un torneo no-ASCII no encontraba su formato y table_tournament decia full
    df_log["tournament"] = df_log["tournament"].map(json_text)
    df_log["match_format"] = df_log["match_format"].replace("", DEFAULT_MATCH_FORMAT)
    return df_log[columns]


def tournament_format(formats):
    """Formato de un torneo a partir de los de sus matches: el unico que haya, o mixed."""
    values = sorted(set(formats))
    if not values:
        return DEFAULT_MATCH_FORMAT
    return values[0] if len(values) == 1 else "mixed"


def vlr_id_text(values):
    """Ids de vlr como texto ("69551"); read_csv los trae float ("69551.0") si hay vacios."""
    def one(value):
        if pd.isna(value) or value == "":
            return pd.NA
        try:
            return str(int(float(value)))
        except (TypeError, ValueError):
            return str(value)
    return pd.Series([one(value) for value in values], index=values.index, dtype="object")


def agent_key(values):
    """Agente comparable entre fuentes: overview/round_buy dicen "Jett", performance/logs "jett"."""
    return values.map(lambda value: str(value).strip().lower() if isinstance(value, str) and value else pd.NA)


def nick_text(values):
    """Nick como texto: read_csv convierte un nick numerico ("333") en int en un csv y no en otro."""
    return values.map(lambda value: value if pd.isna(value) else str(value))


def raw_player_ids(df):
    """player_id_vlr de las filas crudas de player_stats, con fallback para jugadores sin perfil.

    Algunos jugadores de qualifiers no tienen pagina en vlr (el overview muestra el nick con
    "mod-tbd" y sin link /player/): no hay id que bajar. Si el mismo (team, nick) tiene un unico id
    real en otro partido (vlr le creo el perfil despues), se usa ese; si no, "tbd_<team>_<nick>",
    que no choca con los ids numericos de vlr. df tiene que traer todas las filas (todos los
    torneos) para que el resultado no dependa de que parte se pase.
    """
    ids = df["player_id_vlr"] if "player_id_vlr" in df else pd.Series(pd.NA, index=df.index)
    ids = vlr_id_text(ids)
    team = df["team"].astype(str)
    nick = nick_text(df["player"]).astype(str)
    known = pd.DataFrame({"team": team, "nick": nick, "id": ids}).dropna(subset=["id"])
    n_known = known.groupby(["team", "nick"])["id"].transform("nunique")
    single = known[n_known == 1].drop_duplicates(subset=["team", "nick"]).set_index(["team", "nick"])["id"]
    same_player = single.reindex(pd.MultiIndex.from_arrays([team, nick])).to_numpy()
    fallback = pd.Series(same_player, index=df.index, dtype="object")
    fallback = fallback.where(fallback.notna(), "tbd_" + team + "_" + nick)
    return ids.where(ids.notna(), fallback)


def match_nick(values):
    """Nick para cruzar fuentes: el overview conserva espacios dobles ("No  Я") y performance los
    colapsa; el performance viejo ademas tiene el nbsp de un caracter utf-8 cambiado por espacio
    (ver parsers.html_words). Se comparan con todo espacio (nbsp incluido) colapsado a uno."""
    return nick_text(values).map(lambda value: value if pd.isna(value) else " ".join(value.split()))


def player_keys(csv_dir="csv"):
    """Una fila por (map_id, jugador) del overview: player, agent_key y player_id_vlr.

    Es el diccionario con el que performance y los logs (que no traen el id de vlr) encuentran el
    player_id_vlr de cada fila: por map_id + nick, y si el nick se repite en el mapa (785988: dos
    "Splotza" en RADI), por el agente, que en un mapa no se repite dentro de un equipo.
    """
    df = concat_csv_from_different_folders(folder=csv_dir, prefix="player_stats")
    df = df[df["map"] != "all"].copy()
    df["series_id"] = df["source_url"].apply(match_id_vlr)
    df["map_id"] = df["series_id"] + "-" + df["map"]
    df["player"] = nick_text(df["player"])
    df["agent_key"] = agent_key(df["agent"])
    df["player_id_vlr"] = raw_player_ids(df)
    # equipo del jugador en ese mapa: player_stats_ lo guarda por posicion de la tabla del overview,
    # asi que separa a los dos FAKE de 785082 y no depende de que vlr haya renombrado el tag
    df_round_detail = concat_csv_from_different_folders(folder=csv_dir, prefix="round_detail")
    df["team_id_vlr"] = resolve_team_ids(df, team_keys(df_round_detail), "team", raw_col="team_id_vlr")
    return df.loc[df["player_id_vlr"].notna(), PLAYER_KEYS_COLUMNS]


PLAYER_KEYS_COLUMNS = ["map_id", "player", "agent_key", "player_id_vlr", "team_id_vlr"]


def player_team_ids(df, keys, player_id_col="player_id_vlr", map_col="map_id"):
    """team_id_vlr de cada fila de df por (map_id, player_id_vlr) en player_keys; NA si no esta.

    Es como performance y los logs (que solo traen el tag) saben de que equipo de vlr es un
    jugador: el tag no alcanza cuando los dos equipos de la serie lo comparten (785082).
    """
    if keys is None or keys.empty or df.empty or "team_id_vlr" not in keys:
        return pd.Series(pd.NA, index=df.index, dtype="object")
    lookup = (
        keys.dropna(subset=["team_id_vlr"])
        .drop_duplicates(subset=["map_id", "player_id_vlr"])
        .set_index(["map_id", "player_id_vlr"])["team_id_vlr"]
    )
    index = pd.MultiIndex.from_arrays([df[map_col], df[player_id_col]])
    return pd.Series(lookup.reindex(index).to_numpy(), index=df.index, dtype="object")


def side_team_ids(tags, team_a, team_b, id_a, id_b):
    """Id de vlr de un tag dentro de una ronda: el de team_a o team_b de round_info segun cual sea.

    Para cuando no hay jugador por el que resolverlo. Un tag que no es ninguno de los dos queda
    tbd_<TAG>, y uno vacio NA. Si los dos equipos comparten el tag (785082) gana team_a: por eso
    el tag es el ultimo recurso.
    """
    result = pd.Series(
        np.where(tags == team_a, id_a, np.where(tags == team_b, id_b, None)), index=tags.index, dtype="object"
    )
    unknown = result.isna() & tags.notna()
    result[unknown] = team_id_fallback(tags[unknown])
    return result.where(result.notna(), pd.NA)


def resolve_player_ids(df, keys, player_col, agent_col=None, map_col="map_id"):
    """player_id_vlr de cada fila de df (performance, round_buy, round_events) a partir de player_keys.

    Primero por (map_id, nick) cuando el nick es unico en el mapa; si no, por (map_id, nick, agente).
    Las filas viejas de performance/events no tienen agente, pero los nicks repetidos solo aparecen
    en series scrapeadas despues de agregarlo (2026-11-07). Sin match devuelve NA.
    """
    if keys is None:
        keys = pd.DataFrame(columns=PLAYER_KEYS_COLUMNS)
    if df.empty or keys.empty:
        return pd.Series(pd.NA, index=df.index, dtype="object")
    keys = keys.assign(player=match_nick(keys["player"]))
    players = match_nick(df[player_col])
    n_ids = keys.groupby(["map_id", "player"])["player_id_vlr"].transform("nunique")

    unique = keys[n_ids == 1].drop_duplicates(subset=["map_id", "player"]).set_index(["map_id", "player"])["player_id_vlr"]
    index = pd.MultiIndex.from_arrays([df[map_col], players])
    result = pd.Series(unique.reindex(index).to_numpy(), index=df.index, dtype="object")

    if agent_col is not None and agent_col in df:
        repeated = keys[n_ids > 1].drop_duplicates(subset=["map_id", "player", "agent_key"])
        repeated = repeated.set_index(["map_id", "player", "agent_key"])["player_id_vlr"]
        index = pd.MultiIndex.from_arrays([df[map_col], players, agent_key(df[agent_col])])
        by_agent = pd.Series(repeated.reindex(index).to_numpy(), index=df.index, dtype="object")
        result = result.where(result.notna(), by_agent)
    return result


TEAM_KEYS_COLUMNS = ["series_id", "tag", "team_id_vlr", "name", "date"]
TEAM_RAW_COLUMNS = ["team_a_id_vlr", "team_b_id_vlr", "team_a_name", "team_b_name"]


def team_id_fallback(tags):
    """Id para un equipo sin id de vlr (sin pagina, o csv viejo sin backfill): tbd_<TAG>."""
    return "tbd_" + tags.astype(str)


def text_or_na(values):
    return values.map(lambda value: value if isinstance(value, str) and value else pd.NA)


def team_keys(df_round):
    """Una fila por (serie, equipo) desde round_detail crudo: tag, team_id_vlr, nombre y fecha.

    round_detail_ guarda el id de vlr de los dos equipos (team_a_id_vlr / team_b_id_vlr, del header
    del match) desde 2026-11-10; es la identidad del equipo, el tag no: se repite entre equipos
    distintos ("THE" en cuatro qualifiers) y hasta en un mismo match (785082, FAKE vs FAKE). Sin id
    (equipo sin pagina en vlr, o csv sin backfill) queda tbd_<TAG>. df_round ya viene con los tags
    en mayusculas (concat_csv_from_different_folders).
    """
    if df_round.empty:
        return pd.DataFrame(columns=TEAM_KEYS_COLUMNS)
    df = df_round.reindex(columns=df_round.columns.union(TEAM_RAW_COLUMNS, sort=False))
    series_id = df["source_url"].apply(match_id_vlr)
    sides = []
    for side, tag_col in (("a", "teamA"), ("b", "teamB")):
        sides.append(pd.DataFrame({
            "series_id": series_id,
            "tag": df[tag_col],
            "team_id_vlr": vlr_id_text(df[f"team_{side}_id_vlr"]),
            "name": text_or_na(df[f"team_{side}_name"]),
            "date": df["date"],
        }))
    keys = pd.concat(sides, ignore_index=True).dropna(subset=["tag"])
    keys["team_id_vlr"] = keys["team_id_vlr"].where(keys["team_id_vlr"].notna(), team_id_fallback(keys["tag"]))
    keys = keys.drop_duplicates(subset=["series_id", "tag", "team_id_vlr"]).reset_index(drop=True)
    return keys[TEAM_KEYS_COLUMNS]


def resolve_team_ids(df, keys, tag_col, raw_col=None, series_col="series_id"):
    """team_id_vlr de cada fila de df: el crudo si lo trae, si no por (serie, tag) en team_keys.

    Un tag repetido en la misma serie (785082) no se resuelve por tag: ahi solo vale el crudo
    (player_stats_ lo guarda por posicion de la tabla del overview). Sin nada, tbd_<TAG>.
    """
    if raw_col is not None and raw_col in df:
        raw = vlr_id_text(df[raw_col])
    else:
        raw = pd.Series(pd.NA, index=df.index, dtype="object")
    n_ids = keys.groupby(["series_id", "tag"])["team_id_vlr"].transform("nunique")
    unique = keys[n_ids == 1].drop_duplicates(subset=["series_id", "tag"]).set_index(["series_id", "tag"])["team_id_vlr"]
    index = pd.MultiIndex.from_arrays([df[series_col].astype(str), df[tag_col]])
    by_tag = pd.Series(unique.reindex(index).to_numpy(), index=df.index, dtype="object")
    result = raw.where(raw.notna(), by_tag)
    return result.where(result.notna(), team_id_fallback(df[tag_col]))


def last_name(names):
    names = names.dropna()
    return names.iloc[-1] if len(names) else pd.NA


def drop_without_player_id(df, table, column="player_id_vlr"):
    """Saca (y avisa) las filas sin id de vlr: player_id_vlr es parte de la PK en Supabase."""
    missing = df[column].isna()
    if missing.any():
        series = sorted(set(df.loc[missing, "series_id"].astype(str)))
        logger.warning(
            f"{table}: descarto {int(missing.sum())} filas sin player_id_vlr (series {series[:10]}); "
            "correr scripts/backfill_player_ids.py"
        )
    return df[~missing]


def drop_unplayed_maps(df, df_maps_id, table):
    """Saca (y avisa) las filas de un mapa que no esta en maps_id (sin round_detail).

    Son mapas que no se jugaron (el mapa 3 de un 2-0, 787312 Sunset) y que el overview viejo
    traia con stats en 0: subian con tour_id vacio. El parser ya no los genera
    (parsers.game_was_played); esto cubre csv scrapeados antes.
    """
    unplayed = ~df["map_id"].isin(df_maps_id["map_id"])
    if unplayed.any():
        maps = sorted(set(df.loc[unplayed, "map_id"].astype(str)))
        logger.warning(f"{table}: descarto {int(unplayed.sum())} filas de mapas sin round_detail {maps[:10]}")
    return df[~unplayed]


def event_overrides(events_file=DEFAULT_EVENTS_FILE):
    """event_key del tour_id -> {"stage": ..., "reg_id": ...} de los eventos de events.json que
    marcan "stage" y/o "region" a mano (offseason). Se leen todos, activos o no: la marca tiene que
    seguir saliendo cuando el evento termina, porque el upsert pisa tournament con el csv.

    Varios eventos pueden dar el mismo tour_id (dias de un open con distinto series_id): si se
    contradicen gana el primero, con un warning.
    """
    if not events_file or not os.path.exists(events_file):
        return {}
    reg_by_name = dict(zip(region_name, region_id))
    overrides = {}
    for event in load_events(events_file, only_active=False):
        values = {}
        if event.get("stage") is not None:
            values["stage"] = event["stage"]
        if event.get("region") is not None:
            values["reg_id"] = reg_by_name[event["region"]]
        slug = event_slug(event.get("url"))
        if not values or not slug:
            continue
        current = overrides.setdefault(event_key(slug), {})
        for column, value in values.items():
            if current.setdefault(column, value) != value:
                logger.warning(
                    f"events.json: {event.get('name', slug)} marca {column}={value!r} pero otro evento "
                    f"del mismo torneo dice {current[column]!r}; queda {current[column]!r}"
                )
    return overrides


def build_region_tournament(csv_dir="csv", tables_dir="tables", events_file=DEFAULT_EVENTS_FILE):
    """table_region.csv y table_tournament.csv.

    stage y reg_id salen del nombre del torneo, salvo que su evento en events.json los marque a
    mano ("stage": "off_season", "region": "emea"; ver event_overrides).
    """
    region_data = {"region": region_name, "reg_id": region_id}

    df_region = pd.DataFrame(data=region_data)

    tournaments = tournament_names(csv_dir)
    df_tournaments = pd.DataFrame(data=tournaments, columns=["tournament_name"])

    # el nombre de carpeta viene como texto real ("são"); json_text lo pasa a la forma html para
    # que al escribir con iso-8859-1 el csv quede en utf-8 valido (si no, Supabase recibe "s?o")
    df_tournaments["tournament_name"] = df_tournaments["tournament_name"].apply(json_text)

    df_tournaments["event"] = df_tournaments["tournament_name"].apply(lambda x: x.replace("_", " "))

    df_tournaments['reg_id'] = df_tournaments['event'].apply(lambda x: region_by_id(x, df_region))

    df_tournaments['tour_id'] = df_tournaments['tournament_name']

    df_tournaments = df_tournaments.drop(["tournament_name"], axis=1)

    overrides = event_overrides(events_file)
    tour_overrides = df_tournaments["tour_id"].apply(lambda tour_id: overrides.get(event_key(tour_id), {}))
    df_tournaments["reg_id"] = [
        override.get("reg_id", reg_id) for override, reg_id in zip(tour_overrides, df_tournaments["reg_id"])
    ]

    # full / reduced (sin draft) / mixed, desde los matches ok del torneo en scrape_log
    df_formats = load_match_formats(csv_dir)
    formats_by_tour = df_formats.groupby("tournament")["match_format"].apply(tournament_format)
    df_tournaments["match_format"] = (
        df_tournaments["tour_id"].map(formats_by_tour).fillna(DEFAULT_MATCH_FORMAT)
    )

    # filtro Año -> Region -> Subregion -> Torneo de rviewer. Este csv es el unico dueño de las
    # tres columnas: el upsert pisa lo cargado a mano en Supabase, asi que tienen que venir
    # siempre calculadas (vacio = NULL, ver upload.EMPTY_AS_NULL)
    hierarchy = [
        tournament_hierarchy(tour_id, override.get("stage"))
        for tour_id, override in zip(df_tournaments["tour_id"], tour_overrides)
    ]
    df_tournaments["year"] = pd.array([h[0] for h in hierarchy], dtype="Int64")
    df_tournaments["stage"] = [h[1] for h in hierarchy]
    df_tournaments["subregion"] = [h[2] for h in hierarchy]

    df_region.to_csv(path_or_buf=os.path.join(tables_dir, 'table_region.csv'), index=False, encoding='iso-8859-1')
    df_tournaments.to_csv(path_or_buf=os.path.join(tables_dir, 'table_tournament.csv'), index=False, encoding='iso-8859-1')

    return df_region, df_tournaments


TEAMS_COLUMNS = ["team_id", "team_path", "team_id_vlr", "name", "subregion"]


def team_subregions_played(df_round_detail, df_tournaments):
    """team_id_vlr -> subregion del qualifier mas reciente que jugo el equipo (forma html).

    Misma fuente que tournament.subregion: el equipo hereda la del torneo, asi los dos chips de
    rviewer usan el mismo texto. Torneos sin subregion (liga, internacionales) no cuentan.
    """
    if df_tournaments is None or df_round_detail.empty or "event" not in df_round_detail:
        return pd.Series(dtype="object")
    by_tour = df_tournaments.set_index("tour_id")["subregion"].dropna()
    tour_id = df_round_detail["event"].apply(lambda x: json_text(normalize_filename(x)))
    ids = round_team_ids(df_round_detail)
    played = pd.concat(
        [
            pd.DataFrame({"team_id_vlr": ids[f"team_{side}_id_vlr"], "date": df_round_detail["date"],
                          "subregion": tour_id.map(by_tour)})
            for side in ("a", "b")
        ],
        ignore_index=True,
    ).dropna(subset=["subregion"])
    played = played.assign(order=range(len(played))).sort_values(["date", "order"], kind="stable")
    return played.groupby("team_id_vlr", sort=False)["subregion"].last()


def build_teams(csv_dir="csv", tables_dir="tables", df_tournaments=None):
    """table_teams.csv, una fila por equipo de vlr (team_id_vlr, la PK desde 2026-11-10).

    team_id (el tricode) y name son los del partido mas reciente del equipo: dos equipos con el
    mismo tag son dos filas con el mismo team_id. Todo partido procesado tiene round_detail, que
    trae los ids; un tag del draft que no este ahi solo se avisa.

    subregion (2026-11-17): la fija de lookups.team_subregions (equipos de partner) o, si no esta,
    la del qualifier mas reciente que jugo (team_subregions_played); si no, vacia (NULL). Este csv
    es el dueño de la columna en Supabase.
    """
    df_round_detail = concat_csv_from_different_folders(folder=csv_dir, prefix="round_detail")
    keys = team_keys(df_round_detail)

    df_team = (
        keys.assign(order=range(len(keys)))
        .sort_values(["date", "order"], kind="stable")
        .groupby("team_id_vlr", sort=False)
        .agg(
            team_id=("tag", "last"), name=("name", last_name), order=("order", "min"),
            n_series=("series_id", "nunique"),
        )
        .reset_index()
        .sort_values("order", kind="stable")
        .reset_index(drop=True)
    )

    df_draft_concat = concat_csv_from_different_folders(folder=csv_dir, prefix="draft_")
    df_draft_concat = df_draft_concat.reindex(columns=df_draft_concat.columns.union(["team", "rival"]))
    draft_tags = set(pd.concat([df_draft_concat["team"], df_draft_concat["rival"]]).dropna())
    unknown = sorted(draft_tags - set(keys["tag"]))
    if unknown:
        logger.warning(f"teams: tags del draft sin round_detail (sin team_id_vlr): {unknown}")

    # logo en rviewer/public/teams/: el path lleva solo letras y digitos del tag (GEN.GC ->
    # teams/GENGC.png, 100%MIRA -> teams/100MIRA.png, #BR01 -> teams/BR01.png); el team_id queda
    # igual (ver handoff/archivado/SCRAPER_TEAM_PATH.md y logo_key)
    df_team["logo_key"] = df_team["team_id"].map(logo_key)
    df_team["team_path"] = "teams/" + df_team["logo_key"] + ".png"
    # tag compartido (MIBR = MIBR y Made in Brampton) o que choca al limpiarlo (UNI- y UNI): el logo
    # por tag queda para el equipo con mas series (el de liga) y los demas van por id,
    # teams/<team_id_vlr>.png (handoff/VLR_SCRAPER_TEAM_ID_FASE_2.md, punto 2). Empate: el que
    # aparecio primero. Un tag sin letras ni digitos tambien va por id
    keeps_tag = (
        df_team[df_team["logo_key"] != ""]
        .sort_values(["n_series", "order"], ascending=[False, True], kind="stable")
        .drop_duplicates(subset=["logo_key"])
        .index
    )
    df_team = df_team.drop(columns=["logo_key"])
    by_id = ~df_team.index.isin(keeps_tag)
    df_team.loc[by_id, "team_path"] = "teams/" + df_team.loc[by_id, "team_id_vlr"] + ".png"

    # lookups tiene texto real ("Türkiye"); el csv va en forma html como tournament.subregion
    fixed = df_team["team_id_vlr"].map({k: json_text(v) for k, v in team_subregions.items()})
    played = df_team["team_id_vlr"].map(team_subregions_played(df_round_detail, df_tournaments))
    df_team["subregion"] = fixed.fillna(played)
    df_team = df_team[TEAMS_COLUMNS]

    repeated = df_team.loc[df_team["team_id"].duplicated(keep=False), "team_id"]
    if not repeated.empty:
        logger.info(f"teams: {repeated.nunique()} tags compartidos por mas de un equipo de vlr")

    df_team.to_csv(path_or_buf=os.path.join(tables_dir, 'table_teams.csv'), index=False, encoding='iso-8859-1')

    return df_team


TOURNAMENT_SLOTS_COLUMNS = ["tour_id", "slot", "team_id"]


def event_key(text):
    """Clave para cruzar un evento de events.json con su tour_id: solo [a-z0-9] ascii.

    El slug de vlr cambia cada caracter raro por "-" ("s-o-paulo") y el tour_id lo conserva en
    la forma html ("sÃ£o"): sacando lo no-ascii y la puntuacion los dos quedan "sopaulo".
    """
    return re.sub(r"[^a-z0-9]", "", text.lower().encode("ascii", "ignore").decode("ascii"))


def event_slug(url):
    """Slug del evento en la url de events.json (/event/matches/<id>/<slug>/...), o None."""
    match = re.search(r"/event/(?:matches/)?\d+/([^/?#]+)", url or "")
    return match.group(1) if match else None


def build_tournament_slots(df_tournaments, df_team=None, events_file=DEFAULT_EVENTS_FILE, tables_dir="tables"):
    """table_tournament_slots.csv: una fila por plaza (slot 1..N) de los eventos con "slots".

    Los equipos salen a mano de "relevant_teams" en events.json, en orden; las plazas sin equipo
    van con team_id vacio (NULL en Supabase). Se leen todos los eventos, activos o no: un
    qualifier terminado conserva sus plazas. Un evento que todavia no tiene tour_id (sin
    partidos scrapeados) se saltea con un warning.
    """
    events = load_events(events_file, only_active=False) if os.path.exists(events_file) else []
    tour_by_key = {event_key(tour_id): tour_id for tour_id in df_tournaments["tour_id"]}
    known_teams = set(df_team["team_id"]) if df_team is not None else None

    rows = []
    for event in events:
        if event.get("slots") is None:
            continue
        name = event.get("name", event.get("url"))
        slug = event_slug(event.get("url"))
        tour_id = tour_by_key.get(event_key(slug)) if slug else None
        if tour_id is None:
            logger.warning(f"tournament_slots: {name} no tiene tour_id en tables (sin partidos?), lo salteo")
            continue
        teams = [upper_tag(json_text(team.strip())) for team in event.get("relevant_teams", [])]
        for team in teams:
            if known_teams is not None and team not in known_teams:
                logger.warning(f"tournament_slots: {name}: {team!r} no esta en table_teams (typo?)")
        for slot in range(1, event["slots"] + 1):
            rows.append({
                "tour_id": tour_id,
                "slot": slot,
                "team_id": teams[slot - 1] if slot <= len(teams) else "",
            })

    df_slots = pd.DataFrame(rows, columns=TOURNAMENT_SLOTS_COLUMNS)
    df_slots.to_csv(
        path_or_buf=os.path.join(tables_dir, "table_tournament_slots.csv"), index=False, encoding="iso-8859-1"
    )
    return df_slots


def build_players(df_team, csv_dir="csv", tables_dir="tables"):
    """table_players.csv."""
    df_players_stats = concat_csv_from_different_folders(folder=csv_dir, prefix="player_stats")
    df_players_stats["player_id_vlr"] = raw_player_ids(df_players_stats)
    df_players_stats["series_id"] = df_players_stats["source_url"].apply(match_id_vlr)
    df_players_stats = drop_without_player_id(df_players_stats, "players")
    df_round_detail = concat_csv_from_different_folders(folder=csv_dir, prefix="round_detail")
    df_players_stats["team_id_vlr"] = resolve_team_ids(
        df_players_stats, team_keys(df_round_detail), "team", raw_col="team_id_vlr")
    # una fila por jugador de vlr (player_id_vlr, la PK): dos jugadores con el mismo nick son dos
    # filas (785988). Nick y equipo son los de su partido mas reciente (un jugador que cambio de
    # equipo, o de nick, queda con el ultimo). player_id (<team>_<nick>) queda como columna legacy
    # para rktdata y ya no es unico
    df_players = (
        df_players_stats[['player', 'team', 'date', 'player_id_vlr', 'team_id_vlr']]
        .sort_values('date', kind='stable')
        .drop_duplicates(subset=['player_id_vlr'], keep='last')
        .sort_index()
        .drop(columns=['date'])
        .reset_index(drop=True)
    )
    df_players["player_id"] = df_players["team"] + "_" + df_players["player"].astype(str)

    # team_id = el tag si esta en teams (antes un merge con df_team, que con tags repetidos en teams
    # duplicaba al jugador). El equipo de verdad es team_id_vlr
    df_players["team_id"] = df_players["team"].where(df_players["team"].isin(set(df_team["team_id"])))
    df_players_id = df_players[["player", "player_id", "team_id", "player_id_vlr", "team_id_vlr"]]

    df_players_id.to_csv(path_or_buf=os.path.join(tables_dir, 'table_players.csv'), index=False, encoding='iso-8859-1')

    return df_players_id


def build_ids(df_tournaments, csv_dir="csv", tables_dir="tables"):
    """table_maps_id.csv, table_match_id.csv y table_tournament_played.csv.

    Devuelve df_maps_id, consumido por casi todas las tablas siguientes.
    """
    df_round_detail = concat_csv_from_different_folders(folder=csv_dir, prefix="round_detail")

    df_filter_map = df_round_detail["map"] != "all"
    df_round_detail_filter = df_round_detail[df_filter_map]
    df_round_detail_filter["vlr_id"] = df_round_detail_filter["source_url"].apply(
        match_id_vlr
    )
    df_round_detail_filter["vlr_id-map"] = (
        df_round_detail_filter["vlr_id"] + "-" + df_round_detail_filter["map"]
    )

    df_maps_id = pd.DataFrame(
        df_round_detail_filter["vlr_id-map"].unique(), columns=["vlr_id-map"]
    )

    df_maps_id["map_id"] = df_maps_id["vlr_id-map"]

    df_maps_id[["vlr_id", "map"]] = df_maps_id["vlr_id-map"].str.rsplit(
        "-", n=1, expand=True
    )

    df_match_id = pd.DataFrame(data=df_maps_id["vlr_id"].unique(), columns=["vlr_id"])

    df_match_id["series_id"] = df_match_id["vlr_id"]

    # se une por la carpeta (tour_id), que sale de normalize_filename(event): unir por el event en
    # minuscula fallaba con no-ASCII ("São" llega como "SÃ£o", lower() -> "sã£o" vs carpeta "são")
    df_round_detail_filter["tour_id"] = df_round_detail_filter["event"].apply(
        lambda x: json_text(normalize_filename(x))
    )
    df_round_detail_filter = pd.merge(
        df_round_detail_filter.drop(columns=["event"]),
        df_tournaments[["event", "reg_id", "tour_id"]],
        how="left",
        on="tour_id",
    )

    df_match_id = pd.merge(
        df_match_id,
        df_round_detail_filter[["vlr_id", "reg_id", "tour_id"]],
        how="left",
        left_on="vlr_id",
        right_on="vlr_id",
    )

    df_match_id.drop_duplicates(inplace=True, ignore_index=True)

    df_maps_id = pd.merge(
        df_maps_id,
        df_match_id,
        how="left",
        left_on="vlr_id",
        right_on="vlr_id",
    )

    # una fila por (tour_id, team_id_vlr), la PK desde la fase 2: dos equipos con el mismo tag en
    # un torneo (FAKE/FAKE, los THE) son dos filas. teamA es el tag del ultimo partido del equipo
    # en el torneo (XXXM -> MPMT en el Europe Qualifier, mismo id)
    df_ids = round_team_ids(df_round_detail_filter)
    df_played = pd.concat(
        [
            df_round_detail_filter[[tag, "date", "event", "reg_id", "tour_id"]]
            .rename(columns={tag: "teamA"})
            .assign(team_id_vlr=df_ids[f"team_{side}_id_vlr"])
            for side, tag in (("a", "teamA"), ("b", "teamB"))
        ],
        ignore_index=True,
    )
    df_tournament_played = (
        df_played.assign(order=range(len(df_played)))
        .sort_values(["date", "order"], kind="stable")
        .drop_duplicates(subset=["tour_id", "team_id_vlr"], keep="last")
        .sort_values("order", kind="stable")
        [["teamA", "event", "reg_id", "tour_id", "team_id_vlr"]]
        .reset_index(drop=True)
    )

    df_maps_id = df_maps_id.drop(["vlr_id-map", "vlr_id"], axis=1)

    df_maps_id.to_csv(path_or_buf=os.path.join(tables_dir, 'table_maps_id.csv'), index=False, encoding='iso-8859-1')

    df_match_id = df_match_id.drop(["vlr_id"], axis=1)

    # despues del merge con df_maps_id, para que maps_id no herede la columna. full (con draft) / reduced (qualifiers sin picks/bans), segun events.json via scrape_log
    df_formats = load_match_formats(csv_dir)[["series_id", "match_format"]].drop_duplicates("series_id")
    df_match_id = pd.merge(df_match_id, df_formats, how="left", on="series_id")
    df_match_id["match_format"] = df_match_id["match_format"].fillna(DEFAULT_MATCH_FORMAT)

    df_match_id.to_csv(path_or_buf=os.path.join(tables_dir, 'table_match_id.csv'), index=False, encoding='iso-8859-1')

    df_tournament_played.to_csv(path_or_buf=os.path.join(tables_dir, 'table_tournament_played.csv'), index=False, encoding='iso-8859-1')

    return df_maps_id


def build_player_performance(df_maps_id, df_player_keys=None, csv_dir="csv", tables_dir="tables"):
    """table_player_performance.csv. player_id_vlr sale del overview (resolve_player_ids)."""
    df_player_performance = concat_csv_from_different_folders(folder=csv_dir, prefix="player_performance")

    df_filter_map = df_player_performance["map"] != "all"
    df_player_performance = df_player_performance[df_filter_map]
    df_player_performance["series_id"] = df_player_performance["source_url"].apply(
        match_id_vlr
    )
    df_player_performance["map_id"] = (
        df_player_performance["series_id"] + "-" + df_player_performance["map"]
    )

    df_player_performance["player_id_vlr"] = resolve_player_ids(
        df_player_performance, df_player_keys, "player", agent_col="agent"
    )
    df_player_performance = drop_without_player_id(df_player_performance, "player_performance")
    df_player_performance = df_player_performance.drop(columns=["agent"], errors="ignore")
    df_player_performance = drop_unplayed_maps(df_player_performance, df_maps_id, "player_performance")

    df_player_performance = pd.merge(df_player_performance, df_maps_id[["map_id", "reg_id", "tour_id"]], how="left", left_on="map_id", right_on="map_id")
    # equipo de vlr del jugador en ese mapa (overview); sin el, por el tag dentro de la serie
    team_ids = player_team_ids(df_player_performance, df_player_keys)
    df_round_detail = concat_csv_from_different_folders(folder=csv_dir, prefix="round_detail")
    by_tag = resolve_team_ids(df_player_performance, team_keys(df_round_detail), "team")
    df_player_performance["team_id_vlr"] = team_ids.where(team_ids.notna(), by_tag)

    df_player_performance.to_csv(path_or_buf=os.path.join(tables_dir, 'table_player_performance.csv'), index=False, encoding='iso-8859-1')


def build_player_stats(df_maps_id, csv_dir="csv", tables_dir="tables"):
    """table_player_stats.csv.

    Las stats que vlr no muestra quedan vacias (NaN), no en 0: los eventos de China (Radiant
    International Invitational 2026) no traen rating, KAST, HS% ni el split T/CT. Por eso las
    columnas enteras son Int64 (entero con nulos) y no int, que fallaba con NaN.
    """
    df_player_stats = concat_csv_from_different_folders(folder=csv_dir, prefix="player_stats")

    df_filter_map = df_player_stats["map"] != "all"
    df_player_stats = df_player_stats[df_filter_map]
    df_player_stats["series_id"] = df_player_stats["source_url"].apply(
        match_id_vlr
    )
    df_player_stats["map_id"] = (
        df_player_stats["series_id"] + "-" + df_player_stats["map"]
    )

    df_player_stats["player_id_vlr"] = raw_player_ids(df_player_stats)
    df_player_stats = drop_without_player_id(df_player_stats, "player_stats")
    df_round_detail = concat_csv_from_different_folders(folder=csv_dir, prefix="round_detail")
    df_player_stats["team_id_vlr"] = resolve_team_ids(
        df_player_stats, team_keys(df_round_detail), "team", raw_col="team_id_vlr")
    df_player_stats = drop_unplayed_maps(df_player_stats, df_maps_id, "player_stats")

    df_player_stats = pd.merge(df_player_stats, df_maps_id[["map_id", "reg_id", "tour_id"]], how="left", left_on="map_id", right_on="map_id")

    df_player_stats_types = df_player_stats.astype(
        {
            "acsBoth": "Int64",
            "acsT": "Int64",
            "acsCT": "Int64",
            "killsBoth": "Int64",
            "killsT": "Int64",
            "killsCT": "Int64",
            "deadBoth": "Int64",
            "deadT": "Int64",
            "deadCT": "Int64",
            "assistsBoth": "Int64",
            "assistsT": "Int64",
            "assistsCT": "Int64",
            "k-dBoth": "Int64",
            "k-dT": "Int64",
            "k-dCT": "Int64",
            "adrBoth": "Int64",
            "adrT": "Int64",
            "adrCT": "Int64",
            "fkBoth": "Int64",
            "fkT": "Int64",
            "fkCT": "Int64",
            "fdBoth": "Int64",
            "fdT": "Int64",
            "fdCT": "Int64",
            "fk-fdBoth": "Int64",
            "fk-fdT": "Int64",
            "fk-fdCT": "Int64",
        }
    )

    df_player_stats_types.to_csv(path_or_buf=os.path.join(tables_dir, 'table_player_stats.csv'), index=False, encoding='iso-8859-1')


def build_draft(df_maps_id, csv_dir="csv", tables_dir="tables"):
    """table_draft.csv."""
    df_draft_concat = concat_csv_from_different_folders(folder=csv_dir, prefix="draft_")
    df_draft_concat["match_instance"] = df_draft_concat["source_url"].apply(
        lambda x: x[-3:].lstrip("-")
    )
    df_draft_concat["series_id"] = df_draft_concat["source_url"].apply(match_id_vlr)

    df_draft_concat = pd.merge(
        df_draft_concat,
        df_maps_id[["series_id", "reg_id", "tour_id"]],
        how="left",
        left_on="series_id",
        right_on="series_id",
    )
    df_draft_concat_filter = df_draft_concat["order"] == "A"
    df_draft_concat = df_draft_concat[df_draft_concat_filter]
    df_draft_concat.drop_duplicates(inplace=True, ignore_index=True)

    df_round_detail = concat_csv_from_different_folders(folder=csv_dir, prefix="round_detail")
    df_draft_concat["team_id_vlr"], df_draft_concat["rival_id_vlr"] = draft_team_ids(
        df_draft_concat, team_keys(df_round_detail))

    df_draft_concat.to_csv(path_or_buf=os.path.join(tables_dir, 'table_draft.csv'), index=False, encoding='iso-8859-1')


def draft_team_ids(df_draft, keys):
    """team_id_vlr / rival_id_vlr de cada fila del draft.

    Por (serie, tag) como el resto. Algunos drafts del NA Open Qualifier traen el nombre en vez del
    tag (785036 "BABOONS", 785006 "ARCHAIC"): si un lado se resolvio y la serie tiene dos equipos,
    el otro lado es el equipo que queda. Sin eso, tbd_<TAG>.
    """
    team = resolve_team_ids(df_draft, keys, "team")
    rival = resolve_team_ids(df_draft, keys, "rival")
    pairs = keys.groupby("series_id")["team_id_vlr"].agg(lambda ids: tuple(dict.fromkeys(ids)))
    pairs = pairs[pairs.map(len) == 2]

    def other(known, series_id):
        pair = pairs.get(str(series_id))
        if pair is None or known not in pair:
            return pd.NA
        return pair[1] if pair[0] == known else pair[0]

    for unresolved, known in ((team, rival), (rival, team)):
        missing = unresolved.str.startswith("tbd_") & ~known.str.startswith("tbd_")
        for index in unresolved[missing].index:
            value = other(known[index], df_draft.at[index, "series_id"])
            if not pd.isna(value):
                unresolved[index] = value
    return team, rival


def build_maps_and_round_info(df_maps_id, csv_dir="csv", tables_dir="tables"):
    """table_maps_name_id.csv y table_round_info.csv.

    Devuelve df_round_concat, que consume build_team_economy.
    Nota: round_info se escribe "iso-8859-1" pero los bytes en disco quedan utf-8
    validos; el consumidor (scripts/export_groups.py) lo relee como utf-8.
    """
    df_round_concat = concat_csv_from_different_folders(folder=csv_dir, prefix="round_detail")

    df_maps_name_id = pd.DataFrame(map_info)

    text_to_index(df_maps_name_id, "map")

    df_maps_name_id.to_csv(
        path_or_buf=os.path.join(tables_dir, "table_maps_name_id.csv"), index=False, encoding="iso-8859-1"
    )

    df_round_concat["series_id"] = df_round_concat["source_url"].apply(match_id_vlr)
    df_round_concat["map_id"] = df_round_concat["series_id"] + "-" + df_round_concat["map"]

    df_round_concat = pd.merge(
        df_round_concat,
        df_maps_id[["map_id", "reg_id", "tour_id"]],
        how="left",
        left_on="map_id",
        right_on="map_id",
    )

    df_round_concat = df_round_concat.drop_duplicates(subset=["map_id", "round"])

    df_round_concat["team_map_round_id"] = (
        df_round_concat["teamA"]
        + "-"
        + df_round_concat["teamB"]
        + "-"
        + df_round_concat["map_id"]
        + "-"
        + df_round_concat["round"].astype(str)
    )

    df_round_concat["team_map_round_id"] = df_round_concat["team_map_round_id"].apply(
        sort_teams
    )

    # ids de vlr de los dos equipos (crudo, o tbd_<TAG>), al final; el nombre completo va solo en teams
    df_round_concat = df_round_concat.drop(columns=TEAM_RAW_COLUMNS, errors="ignore").join(
        round_team_ids(df_round_concat))

    df_round_concat.to_csv(
        path_or_buf=os.path.join(tables_dir, "table_round_info.csv"), index=False, encoding="iso-8859-1"
    )

    return df_round_concat


def round_team_ids(df_round):
    """team_a_id_vlr / team_b_id_vlr de cada fila de round_detail (crudo, o tbd_<TAG>)."""
    result = pd.DataFrame(index=df_round.index)
    for side, tag_col in (("a", "teamA"), ("b", "teamB")):
        column = f"team_{side}_id_vlr"
        raw = df_round[column] if column in df_round else pd.Series(pd.NA, index=df_round.index)
        ids = vlr_id_text(raw)
        result[column] = ids.where(ids.notna(), team_id_fallback(df_round[tag_col]))
    return result


def build_team_economy(df_maps_id, df_round_concat, csv_dir="csv", tables_dir="tables"):
    """table_team_economy.csv. Excluye reg_2 (China): vlr no siempre tiene esa data."""
    df_team_economy = concat_csv_from_different_folders(folder=csv_dir, prefix="team_economy")

    columns_update = ["team_a_economy", "team_b_economy", "team_a_bank", "team_b_bank"]

    for column_name in columns_update:
        df_team_economy[column_name] = df_team_economy[column_name].apply(convert_k)

    df_team_economy["series_id"] = df_team_economy["source_url"].apply(
        match_id_vlr
    )
    df_team_economy["map_id"] = (
        df_team_economy["series_id"] + "-" + df_team_economy["map"]
    )

    df_team_economy = pd.merge(df_team_economy, df_maps_id[["map_id", "reg_id", "tour_id"]], how="left", left_on="map_id", right_on="map_id")

    df_team_economy["team_map_round_id"] = df_team_economy["team_a"] + "-" + df_team_economy["team_b"] + "-" + df_team_economy["map_id"] + "-" + df_team_economy["round"].astype(str)

    df_team_economy["team_map_round_id"] = df_team_economy["team_map_round_id"].apply(sort_teams)

    df_team_economy = df_team_economy[df_team_economy["reg_id"] != "reg_2"]

    df_team_economy = pd.merge(
        df_team_economy,
        df_round_concat[
            ["teamA", "teamB", "rndA", "rndB", "team_map_round_id", "winCon", "side", "team_a_id_vlr", "team_b_id_vlr"]
        ].rename(columns={"team_a_id_vlr": "round_a_id", "team_b_id_vlr": "round_b_id"}),
        how="left", left_on="team_map_round_id", right_on="team_map_round_id",
    )
    # vlr a veces muestra rondas de mas en la grilla de economia (p.ej. 784646 Sunset, rondas 10-13
    # en 0) que no existen en round_info: sin win_A, la columna pasaba a float ("0.0") y el upsert a
    # la columna smallint fallaba para toda la tabla
    no_round = df_team_economy["rndA"].isna()
    if no_round.any():
        logger.warning(
            f"team_economy: descarto {int(no_round.sum())} filas sin ronda en round_info "
            f"(series {sorted(df_team_economy.loc[no_round, 'series_id'].unique())})"
        )
        df_team_economy = df_team_economy[~no_round]
        # el NaN del merge dejo rndA/rndB en float: volver a int para que win_A no salga "0.0"
        df_team_economy = df_team_economy.astype({"rndA": int, "rndB": int})
    df_team_economy["side_b"] = np.where(df_team_economy["side"] == "atk", "def", "atk")
    df_team_economy["eco_side"] = np.where(df_team_economy["team_a"] == df_team_economy["teamA"], df_team_economy["side"], df_team_economy["side_b"])
    df_team_economy["eco_win_A"] = np.where(df_team_economy["team_a"] == df_team_economy["teamA"], df_team_economy["rndA"], df_team_economy["rndB"])
    # ids de vlr en el orden de team_a / team_b de esta tabla. En la grilla de economia team_a es el
    # equipo 1 de vlr (mod-t1), igual que teamA en round_info, asi que FAKE/FAKE (785082) sale bien
    same_order = df_team_economy["team_a"] == df_team_economy["teamA"]
    df_team_economy["team_a_id_vlr"] = np.where(same_order, df_team_economy["round_a_id"], df_team_economy["round_b_id"])
    df_team_economy["team_b_id_vlr"] = np.where(same_order, df_team_economy["round_b_id"], df_team_economy["round_a_id"])
    df_team_economy = df_team_economy.drop(columns=["teamA", "teamB", "rndA", "rndB", "side", "side_b", "round_a_id", "round_b_id"])
    df_team_economy = df_team_economy.rename(columns={"eco_side": "side", "eco_win_A": "win_A"})

    df_team_economy.to_csv(path_or_buf=os.path.join(tables_dir, 'table_team_economy.csv'), index=False, encoding='iso-8859-1')  # No china, sometimes vlr dont have the data on china


ROUND_BUY_KEYS = ["team_map_round_id", "series_id", "map_id", "round", "team_a", "team_b", "side_team_a", "reg_id", "tour_id"]
# campo del csv crudo -> sufijo de la columna ancha ("" = player_k_team_x a secas)
ROUND_BUY_FIELDS = {
    "player": "", "agent": "_agent", "weapon": "_weapon", "shield": "_shield", "spent": "_spend", "bank": "_bank",
    "player_id_vlr": "_id",
}
ROUND_BUY_SLOTS = range(1, 6)
ROUND_TEAM_ID_COLUMNS = ["team_a_id_vlr", "team_b_id_vlr"]


def round_buy_columns():
    columns = list(ROUND_BUY_KEYS)
    for team in ("team_a", "team_b"):
        for slot in ROUND_BUY_SLOTS:
            columns += [f"player_{slot}_{team}{suffix}" for suffix in ROUND_BUY_FIELDS.values()]
    # ids de vlr de team_a / team_b (de round_info), al final para no mover las columnas viejas
    return columns + ROUND_TEAM_ID_COLUMNS


def build_round_buy(df_maps_id, df_round_concat, df_player_keys=None, csv_dir="csv", tables_dir="tables"):
    """table_round_buy.csv: una fila por ronda con la compra de los 10 jugadores.

    Viene de csv/*/round_buy_*.csv (largo, una fila por jugador y ronda). El slot es el orden
    en que vlr muestra a los jugadores del equipo.

    team_map_round_id y team_a/team_b salen de round_info (join por map_id + round), igual que
    en round_events, y no de los tags del csv crudo: si vlr renombro al equipo despues del
    scrape de round_detail (DRX -> KRX en el pacific kickoff), armar el id con los tags nuevos
    deja las filas huerfanas. Lo que si se mantiene es el orden posicional de vlr (su equipo 1
    es teamA en las dos tablas), que es lo que hace que player_N_team_a sea el de teamA.
    """
    path = os.path.join(tables_dir, "table_round_buy.csv")
    file_list = find_files_by_prefix(root_folder=csv_dir, prefix="round_buy")
    if not file_list:
        # antes del backfill no hay round_buy: tabla vacia con headers
        df_empty = pd.DataFrame(columns=round_buy_columns())
        df_empty.to_csv(path_or_buf=path, index=False, encoding="iso-8859-1")
        return df_empty

    df_buy = upper_team_tags(concat_from_list(file_list))
    df_buy["series_id"] = df_buy["source_url"].apply(match_id_vlr)
    df_buy["map_id"] = df_buy["series_id"] + "-" + df_buy["map"]
    df_buy = pd.merge(df_buy, df_maps_id[["map_id", "reg_id", "tour_id"]], how="left", left_on="map_id", right_on="map_id")
    # player_N_team_x_id: el id de vlr del jugador (el nick solo puede repetirse, 785988)
    df_buy["player_id_vlr"] = resolve_player_ids(df_buy, df_player_keys, "player", agent_col="agent")

    # la solapa logs de equipos chicos trae "Rvan" donde el header dice "RVAN"
    df_buy["team"] = same_team_case(df_buy["team"], df_buy["team_a"])
    df_buy["team"] = same_team_case(df_buy["team"], df_buy["team_b"])
    unknown_team = (df_buy["team"] != df_buy["team_a"]) & (df_buy["team"] != df_buy["team_b"])
    if unknown_team.any():
        logger.warning(f"round_buy: {int(unknown_team.sum())} filas con un tag que no es team_a ni team_b")
    # which se resuelve con los tags del csv crudo (el orden de vlr), el id con los de round_info
    df_buy["which"] = np.where(df_buy["team"] == df_buy["team_a"], "team_a", "team_b")
    df_buy = df_buy.drop(columns=["team_a", "team_b"])
    df_buy = pd.merge(
        df_buy,
        df_round_concat[["map_id", "round", "teamA", "teamB", "team_map_round_id"] + ROUND_TEAM_ID_COLUMNS].rename(
            columns={"teamA": "team_a", "teamB": "team_b"}
        ),
        how="left",
        on=["map_id", "round"],
    )
    no_round = df_buy["team_map_round_id"].isna()
    if no_round.any():
        logger.warning(f"round_buy: descarto {int(no_round.sum())} filas sin ronda en round_info")
        df_buy = df_buy[~no_round]
    # con el equipo de vlr del jugador (overview) el lado no depende del tag: en 785082 (FAKE vs
    # FAKE) el tag manda a los 10 a team_a y la mitad se descartaba como slot repetido
    player_team = player_team_ids(df_buy, df_player_keys).fillna("")
    df_buy["which"] = np.where(
        player_team == df_buy["team_a_id_vlr"], "team_a",
        np.where(player_team == df_buy["team_b_id_vlr"], "team_b", df_buy["which"]),
    )

    duplicated = df_buy.duplicated(subset=["team_map_round_id", "which", "slot"])
    if duplicated.any():
        logger.warning(f"round_buy: descarto {int(duplicated.sum())} filas con slot repetido")
        df_buy = df_buy[~duplicated]

    df_side = (
        df_buy[df_buy["which"] == "team_a"]
        .drop_duplicates(subset=["team_map_round_id"])[["team_map_round_id", "side"]]
        .rename(columns={"side": "side_team_a"})
    )
    df_keys = df_buy.drop_duplicates(subset=["team_map_round_id"])[
        ["team_map_round_id", "series_id", "map_id", "round", "team_a", "team_b", "reg_id", "tour_id"]
        + ROUND_TEAM_ID_COLUMNS
    ]
    df_keys = pd.merge(df_keys, df_side, how="left", on="team_map_round_id")

    # Int64 (nullable): si falta un slot el unstack deja NA y no pasa todo a float ("2400.0")
    df_buy = df_buy.astype({"spent": "Int64", "bank": "Int64"})
    df_wide = df_buy.set_index(["team_map_round_id", "which", "slot"])[list(ROUND_BUY_FIELDS)].unstack(["which", "slot"])
    df_wide.columns = [f"player_{slot}_{which}{ROUND_BUY_FIELDS[field]}" for field, which, slot in df_wide.columns]
    df_wide = df_wide.reset_index()

    df_round_buy = pd.merge(df_keys, df_wide, how="left", on="team_map_round_id")
    # columnas fijas aunque falte algun slot (p.ej. un jugador desconectado toda la ronda)
    df_round_buy = df_round_buy.reindex(columns=round_buy_columns())

    df_round_buy.to_csv(path_or_buf=path, index=False, encoding="iso-8859-1")
    return df_round_buy


# una kill es trade si mata al que mato a un companero hace <= TRADE_WINDOW segundos
TRADE_WINDOW = 3
ROUND_EVENTS_COLUMNS = [
    "team_map_round_id", "ev_index", "series_id", "map_id", "map", "round", "reg_id", "tour_id",
    "t_sec", "type", "player", "player_id", "team", "side", "victim", "victim_id", "victim_team",
    "weapon", "site", "pos_x", "pos_y", "from_x", "from_y",
    "is_first_blood", "is_team_kill", "is_post_plant", "is_trade", "is_traded",
    "player_id_vlr", "victim_id_vlr", "team_id_vlr", "victim_team_id_vlr",
]
ROUND_SUMMARY_COLUMNS = [
    "team_map_round_id", "series_id", "map_id", "round", "reg_id", "tour_id", "team_a", "team_b", "side_team_a",
    "fb_player_id", "fb_team", "fb_victim_id", "fb_t",
    "plant_t", "plant_site", "plant_player_id", "defuse_t", "defuse_player_id",
    "kills_team_a", "kills_team_b", "trades_team_a", "trades_team_b", "last_event_t",
    "fb_player_id_vlr", "fb_victim_id_vlr", "plant_player_id_vlr", "defuse_player_id_vlr",
    "team_a_id_vlr", "team_b_id_vlr", "fb_team_id_vlr",
]


def clock_to_seconds(clock):
    "'1:25' (tiempo desde el inicio de la ronda) -> 85"
    minutes, seconds = str(clock).split(":")
    return int(minutes) * 60 + int(seconds)


def mark_trades(df_events):
    """Columnas is_trade / is_traded de las kills de df_events (ordenado por ronda y ev_index).

    is_trade: la kill mata a alguien que mato a un companero del killer hace <= TRADE_WINDOW s.
    is_traded: esa muerte del companero fue tradeada. Las team kills (spike, caida) no cuentan.
    Los equipos se comparan por id de vlr (team_id_vlr / victim_team_id_vlr), no por tag.
    """
    is_trade = pd.Series(False, index=df_events.index)
    is_traded = pd.Series(False, index=df_events.index)
    kills = df_events[(df_events["type"] == "kill") & ~df_events["is_team_kill"]]
    for _, round_kills in kills.groupby("team_map_round_id", sort=False):
        previous = []
        for index, kill in round_kills.iterrows():
            for prev_index, prev in previous:
                if (
                    prev["player"] == kill["victim"]
                    and pd.notna(kill["team_id_vlr"])
                    and pd.notna(prev["victim_team_id_vlr"])
                    and prev["victim_team_id_vlr"] == kill["team_id_vlr"]
                    and kill["t_sec"] - prev["t_sec"] <= TRADE_WINDOW
                ):
                    is_trade[index] = True
                    is_traded[prev_index] = True
            previous.append((index, kill))
    return is_trade, is_traded


def build_round_events(df_round_concat, df_players_id, df_player_keys=None, csv_dir="csv", tables_dir="tables"):
    """table_round_events.csv (una fila por kill/plant/defuse) y table_round_summary.csv (una por ronda).

    Vienen de csv/*/round_events_*.csv. team_map_round_id, reg_id/tour_id y el lado salen de
    round_info (join por map_id + round). player_id_vlr/victim_id_vlr son los ids de vlr (por
    map_id + nick, desempatando por agente); player_id/victim_id son el id legacy de table_players
    (<team>_<nick>, equipo mas reciente). team/victim_team son los tags de ese match.
    """
    events_path = os.path.join(tables_dir, "table_round_events.csv")
    summary_path = os.path.join(tables_dir, "table_round_summary.csv")
    file_list = find_files_by_prefix(root_folder=csv_dir, prefix="round_events")
    if not file_list:
        # antes del backfill no hay round_events: tablas vacias con headers
        df_empty_events = pd.DataFrame(columns=ROUND_EVENTS_COLUMNS)
        df_empty_summary = pd.DataFrame(columns=ROUND_SUMMARY_COLUMNS)
        df_empty_events.to_csv(path_or_buf=events_path, index=False, encoding="iso-8859-1")
        df_empty_summary.to_csv(path_or_buf=summary_path, index=False, encoding="iso-8859-1")
        return df_empty_events, df_empty_summary

    df_events = upper_team_tags(concat_from_list(file_list))
    df_events["series_id"] = df_events["source_url"].apply(match_id_vlr)
    df_events["map_id"] = df_events["series_id"] + "-" + df_events["map"]
    df_events = pd.merge(
        df_events,
        df_round_concat[
            ["map_id", "round", "teamA", "teamB", "side", "team_map_round_id", "reg_id", "tour_id"] + ROUND_TEAM_ID_COLUMNS
        ],
        how="left",
        on=["map_id", "round"],
    )
    no_round = df_events["team_map_round_id"].isna()
    if no_round.any():
        logger.warning(f"round_events: descarto {int(no_round.sum())} eventos sin ronda en round_info")
        df_events = df_events[~no_round]
    df_events = df_events.sort_values(["team_map_round_id", "ev_index"], kind="stable").reset_index(drop=True)

    df_events = df_events.rename(columns={"by_player": "player", "by_team": "team", "side": "side_team_a"})
    for column in ("team", "victim_team"):
        df_events[column] = canonical_teams(df_events[column], df_events["teamA"], df_events["teamB"])
    unknown_team = df_events["team"].notna() & (df_events["team"] != df_events["teamA"]) & (df_events["team"] != df_events["teamB"])
    if unknown_team.any():
        tags = sorted(set(df_events.loc[unknown_team, "team"]))
        logger.warning(
            f"round_events: {int(unknown_team.sum())} eventos con un tag que no esta en round_info "
            f"{tags}: agregarlo a team_aliases en lookups.py (el side y las kills por equipo salen mal)"
        )
    df_events["t_sec"] = df_events["clock"].apply(clock_to_seconds)

    df_events["player_id_vlr"] = resolve_player_ids(df_events, df_player_keys, "player", agent_col="by_agent")
    df_events["victim_id_vlr"] = resolve_player_ids(df_events, df_player_keys, "victim", agent_col="victim_agent")
    no_id = df_events["player_id_vlr"].isna() | (df_events["victim"].notna() & df_events["victim_id_vlr"].isna())
    if no_id.any():
        logger.warning(f"round_events: {int(no_id.sum())} eventos con un jugador sin player_id_vlr")
    # id legacy: el de table_players para ese id de vlr
    legacy_ids = df_players_id.set_index("player_id_vlr")["player_id"]
    df_events["player_id"] = df_events["player_id_vlr"].map(legacy_ids)
    df_events["victim_id"] = df_events["victim_id_vlr"].map(legacy_ids)

    # equipo de vlr de cada lado del evento: el del jugador en ese mapa (overview), y si no se
    # resuelve, el tag contra round_info. Todo lo que compara equipos (lado, team kill, trades,
    # kills por equipo) usa estos ids: en 785082 (FAKE vs FAKE) el tag no distingue nada
    for player_col, tag_col, id_col in (
        ("player_id_vlr", "team", "team_id_vlr"), ("victim_id_vlr", "victim_team", "victim_team_id_vlr")
    ):
        by_player = player_team_ids(df_events, df_player_keys, player_id_col=player_col)
        by_tag = side_team_ids(
            df_events[tag_col], df_events["teamA"], df_events["teamB"],
            df_events["team_a_id_vlr"], df_events["team_b_id_vlr"],
        )
        df_events[id_col] = by_player.where(by_player.notna(), by_tag)
    df_events["side"] = np.where(
        df_events["team_id_vlr"].fillna("") == df_events["team_a_id_vlr"],
        df_events["side_team_a"],
        np.where(df_events["side_team_a"] == "atk", "def", "atk"),
    )

    is_kill = df_events["type"] == "kill"
    df_events["is_team_kill"] = is_kill & (
        df_events["team_id_vlr"].fillna("") == df_events["victim_team_id_vlr"].fillna("-")
    )
    valid_kill = is_kill & ~df_events["is_team_kill"]
    df_events["is_first_blood"] = valid_kill & (valid_kill.astype(int).groupby(df_events["team_map_round_id"]).cumsum() == 1)

    plant_index = (
        df_events.loc[df_events["type"] == "plant"].groupby("team_map_round_id")["ev_index"].min()
    )
    df_events["is_post_plant"] = df_events["ev_index"] > df_events["team_map_round_id"].map(plant_index).fillna(np.inf)
    df_events["is_trade"], df_events["is_traded"] = mark_trades(df_events)

    df_events[ROUND_EVENTS_COLUMNS].to_csv(path_or_buf=events_path, index=False, encoding="iso-8859-1")

    # resumen por ronda
    df_summary = df_events.drop_duplicates(subset=["team_map_round_id"])[
        ["team_map_round_id", "series_id", "map_id", "round", "reg_id", "tour_id", "teamA", "teamB", "side_team_a"]
        + ROUND_TEAM_ID_COLUMNS
    ].rename(columns={"teamA": "team_a", "teamB": "team_b"})

    first_blood = df_events[df_events["is_first_blood"]].set_index("team_map_round_id")
    df_summary = df_summary.join(
        first_blood[["player_id", "team", "victim_id", "t_sec", "player_id_vlr", "victim_id_vlr", "team_id_vlr"]].rename(
            columns={
                "player_id": "fb_player_id", "team": "fb_team", "victim_id": "fb_victim_id", "t_sec": "fb_t",
                "player_id_vlr": "fb_player_id_vlr", "victim_id_vlr": "fb_victim_id_vlr",
                "team_id_vlr": "fb_team_id_vlr",
            }
        ),
        on="team_map_round_id",
    )
    plant = df_events[df_events["type"] == "plant"].drop_duplicates(subset=["team_map_round_id"]).set_index("team_map_round_id")
    df_summary = df_summary.join(
        plant[["t_sec", "site", "player_id", "player_id_vlr"]].rename(
            columns={
                "t_sec": "plant_t", "site": "plant_site", "player_id": "plant_player_id",
                "player_id_vlr": "plant_player_id_vlr",
            }
        ),
        on="team_map_round_id",
    )
    defuse = df_events[df_events["type"] == "defuse"].drop_duplicates(subset=["team_map_round_id"]).set_index("team_map_round_id")
    df_summary = df_summary.join(
        defuse[["t_sec", "player_id", "player_id_vlr"]].rename(
            columns={"t_sec": "defuse_t", "player_id": "defuse_player_id", "player_id_vlr": "defuse_player_id_vlr"}
        ),
        on="team_map_round_id",
    )

    df_valid = df_events[valid_kill]
    team_a_kill = df_valid["team_id_vlr"].fillna("") == df_valid["team_a_id_vlr"]
    counts = pd.DataFrame({
        "kills_team_a": team_a_kill,
        "kills_team_b": ~team_a_kill,
        "trades_team_a": team_a_kill & df_valid["is_trade"],
        "trades_team_b": ~team_a_kill & df_valid["is_trade"],
    }).groupby(df_valid["team_map_round_id"]).sum()
    df_summary = df_summary.join(counts, on="team_map_round_id")
    df_summary = df_summary.join(
        df_events.groupby("team_map_round_id")["t_sec"].max().rename("last_event_t"), on="team_map_round_id"
    )

    # Int64 (nullable): una ronda sin plant/defuse/kills deja NA y no "85.0"
    int_columns = ["fb_t", "plant_t", "defuse_t", "kills_team_a", "kills_team_b", "trades_team_a", "trades_team_b"]
    df_summary[int_columns] = df_summary[int_columns].astype("Float64").fillna(
        {column: 0 for column in int_columns if column.startswith(("kills", "trades"))}
    ).astype("Int64")

    df_summary[ROUND_SUMMARY_COLUMNS].to_csv(path_or_buf=summary_path, index=False, encoding="iso-8859-1")
    return df_events, df_summary


# situaciones XvY: el estado de una pelea solo es valido cuando se cerro la ventana de trade.
# Si siguen cayendo jugadores dentro de SETTLE_WINDOW es la misma pelea y el XvY no quedo firme.
# Constante aparte de TRADE_WINDOW para poder tunear una sin tocar la otra.
SETTLE_WINDOW = TRADE_WINDOW
# arma / escudo de round_buy -> sufijo de la columna agregada
SITUATION_WEAPONS = {"Vandal": "vandal", "Phantom": "phantom", "Operator": "oper"}
SITUATION_SHIELDS = {"Heavy": "heavy", "Light": "light", "Regen": "regen"}
ECONOMY_FIELDS = ["bank", "spend"] + list(SITUATION_WEAPONS.values()) + list(SITUATION_SHIELDS.values())

ROUND_SITUATIONS_COLUMNS = (
    [
        "team_map_round_id", "seg_index", "team", "which", "rival_team",
        "series_id", "map_id", "map", "round", "reg_id", "tour_id", "side",
        "alive_own", "alive_rival", "diff_alive", "situation", "roster_own", "roster_rival",
        "t_start", "t_end", "duration", "deaths_own_cluster", "deaths_rival_cluster",
        "is_opening", "is_last", "is_wiped_own", "is_wiped_rival", "is_t_end_estimated",
        "is_post_plant", "time_since_plant", "plant_site", "is_defused_later",
    ]
    + [f"{field}_start" for field in ECONOMY_FIELDS]
    + [f"{field}_alive" for field in ECONOMY_FIELDS]
    + [f"{field}_rival_alive" for field in ECONOMY_FIELDS]
    + ["round_win", "win_con", "has_revive", "has_buy", "buy_unmatched_own"]
)
# nullables: la ronda puede no tener plant y la economia puede no estar en round_buy
SITUATION_INT_COLUMNS = ["time_since_plant"] + [
    f"{field}{suffix}" for suffix in ("_start", "_alive", "_rival_alive") for field in ECONOMY_FIELDS
]

SITUATION_STATS_COLUMNS = [
    "tour_id", "event", "team", "side", "situation", "alive_own", "alive_rival", "diff_alive",
    "n_segments", "n_rounds", "n_wins", "win_rate", "avg_duration", "post_plant_share",
]


def player_key(ids, nicks):
    """Id de vlr del jugador, o su nick si no lo tiene (o si la tabla no trae la columna de ids)."""
    if ids is None:
        return nicks
    return ids.where(ids.notna(), nicks)


def round_buy_long(df_round_buy):
    """round_buy ancho -> largo: una fila por (ronda, which, slot) con nombre, arma, escudo, spend, bank.

    Usa ROUND_BUY_SLOTS y los sufijos de ROUND_BUY_FIELDS, asi que no puede desincronizarse
    del layout ancho de round_buy_columns().
    """
    frames = []
    for which in ("team_a", "team_b"):
        for slot in ROUND_BUY_SLOTS:
            base = f"player_{slot}_{which}"
            frames.append(pd.DataFrame({
                "team_map_round_id": df_round_buy["team_map_round_id"],
                "which": which,
                "player": df_round_buy[base],
                "weapon": df_round_buy[f"{base}_weapon"],
                "shield": df_round_buy[f"{base}_shield"],
                "spend": df_round_buy[f"{base}_spend"],
                "bank": df_round_buy[f"{base}_bank"],
                # el id de vlr distingue a dos jugadores con el mismo nick; el nick si falta el id
                "player_key": player_key(df_round_buy.get(f"{base}_id"), df_round_buy[base]),
            }))
    df_long = pd.concat(frames, ignore_index=True)
    return df_long[df_long["player"].notna()]


def situation_economy(records, dead=frozenset()):
    """bank/spend y conteo de armas y escudos de un equipo, salteando a los jugadores muertos.

    Sin filas en round_buy (records vacio) devuelve NA en todo: no es un equipo sin plata, es un
    equipo del que no sabemos la compra. Un equipo entero muerto si devuelve 0 en todo.
    """
    if not records:
        return {field: pd.NA for field in ECONOMY_FIELDS}

    alive = [record for record in records if record["player_key"] not in dead]
    economy = {
        "bank": sum(record["bank"] for record in alive if not pd.isna(record["bank"])),
        "spend": sum(record["spend"] for record in alive if not pd.isna(record["spend"])),
    }
    for weapon, field in SITUATION_WEAPONS.items():
        economy[field] = sum(1 for record in alive if record["weapon"] == weapon)
    for shield, field in SITUATION_SHIELDS.items():
        economy[field] = sum(1 for record in alive if record["shield"] == shield)
    return economy


def build_round_situations(df_events, df_summary, df_round_buy, df_round_concat, tables_dir="tables"):
    """table_round_situations.csv: una fila por (ronda, segmento, equipo) con el estado XvY.

    Un segmento es un tramo de la ronda con el numero de vivos ya estabilizado. Las kills se
    agrupan en clusters (una kill entra al cluster si esta a <= SETTLE_WINDOW de la anterior del
    cluster) y el estado recien vale SETTLE_WINDOW segundos despues de la ultima kill del cluster:
    asi un trade, o una cadena de trades, no genera un 5v4 que nunca se jugo. El segmento 0 es la
    apertura 5v5, de t=0 hasta la primera kill.

    Los vivos se cuentan con el set de muertos por tag (victim_team, nunca victim_id, que lleva el
    equipo mas reciente del jugador). Las team kills cuentan como muerte. vlr no loguea las
    resurrecciones (Sage, Clove): esas rondas quedan marcadas con has_revive y los vivos quedan
    sobreestimados entre la resurreccion y la muerte siguiente.

    La economia sale de round_buy, que es el snapshot de inicio de ronda: *_start es el equipo
    completo y *_alive solo los que siguen vivos en el segmento. round_win, win_con y
    is_defused_later son futuro respecto del segmento: etiquetas, no features.
    """
    path = os.path.join(tables_dir, "table_round_situations.csv")
    kills = df_events[df_events["type"] == "kill"] if not df_events.empty else df_events
    if not kills.empty:
        # muertos por id de vlr (dos "Splotza" en el mismo equipo son dos muertes); nick si falta
        kills = kills.assign(victim_key=player_key(kills.get("victim_id_vlr"), kills["victim"]))
    if kills.empty:
        # antes del backfill no hay round_events: tabla vacia con headers
        df_empty = pd.DataFrame(columns=ROUND_SITUATIONS_COLUMNS)
        df_empty.to_csv(path_or_buf=path, index=False, encoding="iso-8859-1")
        return df_empty

    rounds = df_round_concat.drop_duplicates(subset=["team_map_round_id"]).set_index("team_map_round_id")
    summary = df_summary.drop_duplicates(subset=["team_map_round_id"]).set_index("team_map_round_id")
    records_by_round = {
        key: group.to_dict("records")
        for key, group in round_buy_long(df_round_buy).groupby(["team_map_round_id", "which"], sort=False)
    }

    rows = []
    no_round = 0
    unmatched_total = 0
    unknown_tags = Counter()
    for team_map_round_id, round_kills in kills.groupby("team_map_round_id", sort=False):
        if team_map_round_id not in rounds.index:
            no_round += 1
            continue
        info = rounds.loc[team_map_round_id]
        tags = {"team_a": info["teamA"], "team_b": info["teamB"]}
        which_by_tag = {info["teamA"]: "team_a", info["teamB"]: "team_b"}
        # side de round_info es el de teamA; round_win sale de rndA/rndB y nunca de los vivos:
        # un equipo barrido gana la ronda si la spike ya estaba plantada y explota
        sides = {"team_a": info["side"], "team_b": "def" if info["side"] == "atk" else "atk"}
        wins = {"team_a": int(info["rndA"]), "team_b": int(info["rndB"])}

        records = {which: records_by_round.get((team_map_round_id, which), []) for which in tags}
        # sin round_buy asumimos los 5 de siempre; con round_buy puede haber menos (desconexion)
        roster = {which: len(records[which]) or 5 for which in tags}
        has_buy = any(records[which] for which in tags)
        start_economy = {which: situation_economy(records[which]) for which in tags}

        plant_t = summary["plant_t"].get(team_map_round_id, pd.NA)
        plant_site = summary["plant_site"].get(team_map_round_id, pd.NA)
        defuse_t = summary["defuse_t"].get(team_map_round_id, pd.NA)
        last_event_t = summary["last_event_t"].get(team_map_round_id, pd.NA)

        # clusters: ventana deslizante encadenada sobre t_sec (round_kills ya viene por ev_index)
        clusters, current = [], []
        for kill in round_kills.itertuples():
            if current and kill.t_sec - current[-1].t_sec <= SETTLE_WINDOW:
                current.append(kill)
            else:
                if current:
                    clusters.append(current)
                current = [kill]
        clusters.append(current)

        settle_last = int(clusters[-1][-1].t_sec) + SETTLE_WINDOW
        round_end_t = settle_last if pd.isna(last_event_t) else max(int(last_event_t), settle_last)
        has_revive = bool(round_kills["victim_key"].duplicated().any())

        dead = {which: set() for which in tags}
        unmatched = {which: 0 for which in tags}
        # apertura: 5v5 desde el inicio de la ronda hasta la primera kill
        segments = [{
            "seg_index": 0, "t_start": 0, "t_end": int(clusters[0][0].t_sec),
            "deaths": {which: 0 for which in tags}, "dead": {which: set() for which in tags},
            "unmatched": dict(unmatched), "is_opening": True, "is_last": False,
        }]
        for index, cluster in enumerate(clusters):
            deaths = {which: 0 for which in tags}
            for kill in cluster:
                which = which_by_tag.get(kill.victim_team)
                if which is None:
                    # tag que no es teamA ni teamB: la muerte no se puede atribuir y los vivos
                    # quedarian de mas. Hay que agregar el tag a team_aliases (lookups.py).
                    unknown_tags[kill.victim_team] += 1
                    continue
                if kill.victim_key not in dead[which]:
                    deaths[which] += 1
                    if records[which] and not any(record["player_key"] == kill.victim_key for record in records[which]):
                        unmatched[which] += 1
                dead[which].add(kill.victim_key)
            settle = int(cluster[-1].t_sec) + SETTLE_WINDOW
            is_last = index + 1 == len(clusters)
            next_t = round_end_t if is_last else int(clusters[index + 1][0].t_sec)
            segments.append({
                "seg_index": index + 1, "t_start": settle, "t_end": max(next_t, settle),
                "deaths": deaths, "dead": {which: set(dead[which]) for which in tags},
                "unmatched": dict(unmatched), "is_opening": False, "is_last": is_last,
            })
        unmatched_total += sum(unmatched.values())

        for segment in segments:
            alive = {which: max(roster[which] - len(segment["dead"][which]), 0) for which in tags}
            alive_economy = {
                which: situation_economy(records[which], segment["dead"][which]) for which in tags
            }
            is_post_plant = not pd.isna(plant_t) and segment["t_start"] >= plant_t
            for own, rival in (("team_a", "team_b"), ("team_b", "team_a")):
                row = {
                    "team_map_round_id": team_map_round_id,
                    "seg_index": segment["seg_index"],
                    "team": tags[own],
                    "which": own,
                    "rival_team": tags[rival],
                    "series_id": info["series_id"],
                    "map_id": info["map_id"],
                    "map": info["map"],
                    "round": info["round"],
                    "reg_id": info["reg_id"],
                    "tour_id": info["tour_id"],
                    "side": sides[own],
                    "alive_own": alive[own],
                    "alive_rival": alive[rival],
                    "diff_alive": alive[own] - alive[rival],
                    "situation": f"{alive[own]}v{alive[rival]}",
                    "roster_own": roster[own],
                    "roster_rival": roster[rival],
                    "t_start": segment["t_start"],
                    "t_end": segment["t_end"],
                    "duration": segment["t_end"] - segment["t_start"],
                    "deaths_own_cluster": segment["deaths"][own],
                    "deaths_rival_cluster": segment["deaths"][rival],
                    "is_opening": segment["is_opening"],
                    "is_last": segment["is_last"],
                    "is_wiped_own": alive[own] == 0,
                    "is_wiped_rival": alive[rival] == 0,
                    "is_t_end_estimated": segment["is_last"],
                    "is_post_plant": is_post_plant,
                    "time_since_plant": segment["t_start"] - plant_t if is_post_plant else pd.NA,
                    "plant_site": plant_site,
                    "is_defused_later": not pd.isna(defuse_t) and defuse_t >= segment["t_start"],
                    "round_win": wins[own],
                    "win_con": info["winCon"],
                    "has_revive": has_revive,
                    "has_buy": has_buy,
                    "buy_unmatched_own": segment["unmatched"][own],
                }
                row.update({f"{field}_start": value for field, value in start_economy[own].items()})
                row.update({f"{field}_alive": value for field, value in alive_economy[own].items()})
                row.update({f"{field}_rival_alive": value for field, value in alive_economy[rival].items()})
                rows.append(row)

    if no_round:
        logger.warning(f"round_situations: descarto {no_round} rondas que no estan en round_info")
    if unmatched_total:
        logger.warning(
            f"round_situations: {unmatched_total} muertes sin slot en round_buy (economia de vivos sobreestimada)"
        )
    if unknown_tags:
        logger.warning(
            f"round_situations: {sum(unknown_tags.values())} muertes con un tag que no esta en round_info "
            f"{dict(unknown_tags)}: los vivos quedan de mas, agregar el tag a team_aliases en lookups.py"
        )

    df_situations = pd.DataFrame(rows).sort_values(
        ["team_map_round_id", "seg_index", "which"], kind="stable"
    ).reset_index(drop=True)
    # Int64 (nullable): una ronda sin plant o sin round_buy deja NA y no "85.0"
    df_situations[SITUATION_INT_COLUMNS] = df_situations[SITUATION_INT_COLUMNS].astype("Float64").astype("Int64")
    df_situations = df_situations.reindex(columns=ROUND_SITUATIONS_COLUMNS)

    df_situations.to_csv(path_or_buf=path, index=False, encoding="iso-8859-1")
    return df_situations


def build_situation_stats(df_situations, df_round_concat, tables_dir="tables"):
    """table_situation_stats.csv: win rate por torneo, equipo, lado y situacion XvY.

    Agregado de table_round_situations para ver rapido como le va a un equipo en ventaja o en
    desventaja. No se sube a Supabase: no tiene series_id y una serie nueva cambia filas ya
    existentes, asi que del lado de la base el equivalente es una vista.

    Excluye las rondas con has_revive (vivos sobreestimados) y los segmentos con un equipo
    barrido (ya no son una situacion jugable). n_wins cuenta rondas, no segmentos.
    """
    path = os.path.join(tables_dir, "table_situation_stats.csv")
    keys = ["tour_id", "team", "side", "situation", "alive_own", "alive_rival", "diff_alive"]
    if df_situations.empty:
        pd.DataFrame(columns=SITUATION_STATS_COLUMNS).to_csv(path_or_buf=path, index=False, encoding="iso-8859-1")
        return

    df_valid = df_situations[
        ~df_situations["has_revive"] & ~df_situations["is_wiped_own"] & ~df_situations["is_wiped_rival"]
    ]
    df_stats = df_valid.groupby(keys, sort=True).agg(
        n_segments=("seg_index", "size"),
        n_rounds=("team_map_round_id", "nunique"),
        avg_duration=("duration", "mean"),
        post_plant_share=("is_post_plant", "mean"),
    ).reset_index()

    # una ronda podria aportar dos segmentos a la misma situacion: las victorias se cuentan una vez
    per_round = df_valid.drop_duplicates(subset=keys + ["team_map_round_id"])
    df_stats = df_stats.join(per_round.groupby(keys)["round_win"].sum().rename("n_wins"), on=keys)
    df_stats["win_rate"] = (df_stats["n_wins"] / df_stats["n_rounds"]).round(4)
    df_stats["avg_duration"] = df_stats["avg_duration"].round(2)
    df_stats["post_plant_share"] = df_stats["post_plant_share"].round(4)
    events = df_round_concat.drop_duplicates(subset=["tour_id"]).set_index("tour_id")["event"]
    df_stats["event"] = df_stats["tour_id"].map(events)

    df_stats[SITUATION_STATS_COLUMNS].to_csv(path_or_buf=path, index=False, encoding="iso-8859-1")


def build_agent_info(tables_dir="tables"):
    """table_agent_info.csv."""
    agent_info = {"agent_name": [], "agent_path": []}

    agent_info["agent_name"] = [f"{agent.split('.')[0].capitalize()}" for agent in agent_path_name]
    agent_info["agent_path"] = [f"agents/{path.lower()}" for path in agent_path_name]

    df_agent_info = pd.DataFrame(agent_info)

    df_agent_info.to_csv(
        path_or_buf=os.path.join(tables_dir, "table_agent_info.csv"), index=False, encoding="iso-8859-1"
    )


def build_all(csv_dir="csv", tables_dir="tables", events_file=DEFAULT_EVENTS_FILE):
    """Arma todas las tablas, en orden de dependencia."""
    os.makedirs(tables_dir, exist_ok=True)

    logger.info("building table_region / table_tournament")
    df_region, df_tournaments = build_region_tournament(csv_dir, tables_dir, events_file)

    logger.info("building table_teams")
    df_team = build_teams(csv_dir, tables_dir, df_tournaments)

    logger.info("building table_tournament_slots")
    build_tournament_slots(df_tournaments, df_team, events_file, tables_dir)

    logger.info("building table_players")
    df_players_id = build_players(df_team, csv_dir, tables_dir)

    logger.info("building table_maps_id / table_match_id / table_tournament_played")
    df_maps_id = build_ids(df_tournaments, csv_dir, tables_dir)

    df_player_keys = player_keys(csv_dir)

    logger.info("building table_player_performance")
    build_player_performance(df_maps_id, df_player_keys, csv_dir, tables_dir)

    logger.info("building table_player_stats")
    build_player_stats(df_maps_id, csv_dir, tables_dir)

    logger.info("building table_draft")
    build_draft(df_maps_id, csv_dir, tables_dir)

    logger.info("building table_maps_name_id / table_round_info")
    df_round_concat = build_maps_and_round_info(df_maps_id, csv_dir, tables_dir)

    logger.info("building table_team_economy")
    build_team_economy(df_maps_id, df_round_concat, csv_dir, tables_dir)

    logger.info("building table_round_buy")
    df_round_buy = build_round_buy(df_maps_id, df_round_concat, df_player_keys, csv_dir, tables_dir)

    logger.info("building table_round_events / table_round_summary")
    df_events, df_summary = build_round_events(df_round_concat, df_players_id, df_player_keys, csv_dir, tables_dir)

    logger.info("building table_round_situations")
    df_situations = build_round_situations(df_events, df_summary, df_round_buy, df_round_concat, tables_dir)

    logger.info("building table_situation_stats")
    build_situation_stats(df_situations, df_round_concat, tables_dir)

    logger.info("building table_agent_info")
    build_agent_info(tables_dir)

    logger.info("done: tables written to %s", tables_dir)
