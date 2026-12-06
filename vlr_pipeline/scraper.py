"""Driver de scraping: descubre matches de un evento y los procesa."""

import logging
import random
import re
import time

from vlr_pipeline.config import DEFAULT_MATCH_FORMAT
from vlr_pipeline.fetch import soup_open
from vlr_pipeline.parsers import (
    drop_repeated_maps,
    get_basic_match_info,
    get_picks_bans,
    get_player_performance,
    get_player_stats,
    get_round_detail,
    get_round_logs,
    get_team_economy,
    stage_event,
)
from vlr_pipeline.save import (
    normalize_filename,
    save_draft_to_csv,
    save_player_performance_to_csv,
    save_player_stats_to_csv,
    save_round_buy_to_csv,
    save_round_events_to_csv,
    save_team_economy,
)
from vlr_pipeline.tracking import (
    LOGS_PREFIXES,
    load_log,
    purge_match_rows,
    record,
    save_log,
    should_skip,
    sync_match_format,
    update_fields,
)

logger = logging.getLogger(__name__)


def title_event(soup):
    """Evento del <title> ("A vs. B | <evento> | ..."), o None.

    Para los forfeit, donde get_basic_match_info falla (no hay tricodes en la pagina).
    """
    title = soup.find("title")
    parts = title.get_text(strip=True).split("|") if title else []
    if len(parts) < 2 or not parts[1].strip():
        return None
    return stage_event(parts[1].strip(), parts[2].strip() if len(parts) > 2 else None)


def raw_title_event(soup):
    """Evento del <title> tal cual, sin el sufijo de stage_event (la carpeta del open)."""
    title = soup.find("title")
    parts = title.get_text(strip=True).split("|") if title else []
    return parts[1].strip() if len(parts) > 1 and parts[1].strip() else None


def purge_open_folder(soup, tournament, url, folder="csv"):
    """Si el match es el closed de un qualifier (stage_event), borra sus filas de la carpeta del open.

    Los playoffs de MENA (792549, 792550) se scrapearon con el tour_id del open antes de
    stage_event; re-procesarlos los mueve sin dejar filas duplicadas en la carpeta vieja.
    """
    raw = raw_title_event(soup)
    if raw and normalize_filename(raw) != tournament:
        removed = purge_match_rows(normalize_filename(raw), url, folder=folder)
        if removed:
            logger.info(f"{removed} filas movidas de {normalize_filename(raw)} a {tournament}: {url}")


def get_invalid_reason(soup):
    """Why a match can't be processed, or None if it's valid

    Args:
        soup (bs4.BeautifulSoup): BeautifulSoup object with the HTML info

    Returns:
        str | None: "showmatch", "forfeit", "not_final" o None si el match es valido
    """
    event_text = soup.find("title").get_text(strip=True)
    regex = r"^([^|]+)\|([^|]+)\|([^|]+)\|([^|]+)\|([^|]+)$"
    result = re.search(regex, event_text)

    match_notes = soup.find_all("div", {"class": "match-header-vs-note"})
    status = match_notes[0].get_text().strip()

    if result and result.group(3).strip() == "Showmatch":
        return "showmatch"
    # "forfeited by <equipo>": no se jugo ningun mapa (todos N/A), no hay nada que extraer
    if status.lower().startswith("forfeit"):
        return "forfeit"
    # W.O. que vlr marca "final" (ej. 2:0) sin jugar ningun mapa: todos los mapas son "TBD"
    # con stats en 0 (784758). Se extraeria player_stats con map_id "<id>-TBD" repetido.
    map_names = [m.get_text(" ", strip=True) for m in soup.select(".vm-stats-game-header .map")]
    if map_names and all(name.split(" ")[0] == "TBD" for name in map_names):
        return "forfeit"
    if status != "final":
        return "not_final"
    return None


def check_valid_match(soup):
    """Check match validity

    Args:
        soup (bs4.BeautifulSoup): BeautifulSoup object with the HTML info

    Returns:
        bool: True for a valid match
    """
    return get_invalid_reason(soup) is None


def linkExtractor(url):
    """extrack the played matches from a vlr tournament match page

    Cada card (a.match-item) trae el estado del match: nos quedamos solo con los
    "Completed", asi los Upcoming/LIVE (incluidos los "tbd-...") no se piden.

    Args:
        url (str): vlr tournament match page

    Returns:
        list: urls de los matches jugados, sin duplicados y en el orden de la pagina
    """
    soup = soup_open(url)

    cards = soup.select("a.match-item[href]")
    if cards:
        links = []
        for card in cards:
            status = card.select_one(".ml-status")
            if status is None or status.get_text(strip=True) != "Completed":
                continue
            links.append(card["href"])
        logger.info(f"{len(cards)} matches en la pagina, {len(links)} completados")
    else:
        # fallback si vlr cambia el layout de la pagina de matches
        logger.warning("no encontre a.match-item; tomo todos los links a matches")
        links = [a["href"] for a in soup.find_all("a", href=True) if re.match(r"^/\d+", a["href"])]

    return list(dict.fromkeys("https://www.vlr.gg" + link for link in links))


def save_round_logs(soup, url, basic_match_info, folder="csv", encoding="utf-8"):
    """Extrae la solapa logs del match y guarda round_buy_ / round_events_.

    Returns:
        bool: True si el match tenia logs
    """
    buy_dict, events_dict = get_round_logs(soup, url, basic_match_info)
    save_round_buy_to_csv(buy_dict, folder=folder, encoding=encoding)
    save_round_events_to_csv(events_dict, folder=folder, encoding=encoding)
    return bool(buy_dict["event"])


def process_match(url, folder="csv", encoding="utf-8"):
    """main fuction to process match url

    No chequea si el match ya se proceso (eso lo hace scrape_event con scrape_log.csv):
    antes de extraer purga las filas que el match tenga en los csv de su torneo, asi que
    llamarlo sobre un match ya scrapeado lo reemplaza en vez de duplicarlo.

    Args:
        url (str): match url from vlr

    Returns:
        dict: status ("ok" / "error" / "skipped" / None si el match todavia no es final),
            error, event, has_performance, has_economy, has_logs
    """
    result = {
        "status": None, "error": "", "event": "", "has_performance": "", "has_economy": "", "has_logs": "",
    }

    time.sleep(random.randint(1, 2))
    tournament = None
    # todo dentro del try: un fallo de red o de layout en un match lo deja en status error
    # en vez de cortar la corrida entera (y con ella el process y el upload)
    try:
        soup = soup_open(url)

        invalid_reason = get_invalid_reason(soup)
        if invalid_reason in ("showmatch", "forfeit"):
            logger.info(f"{invalid_reason}, lo salteo: {url}")
            # un match ya scrapeado que vlr despues da por forfeit (BONK descalificado en el
            # Europe Qualifier, 784786): sin esto sus filas viejas quedaban en csv/
            event = title_event(soup)
            if event:
                purge_match_rows(normalize_filename(event), url, folder=folder)
                purge_open_folder(soup, normalize_filename(event), url, folder=folder)
            result["status"] = "skipped"
            result["error"] = invalid_reason
            return result
        if invalid_reason is not None:
            # la card decia Completed pero el match no esta final: no se registra y se
            # vuelve a mirar en la proxima corrida
            logger.info(f"Not valid match ({invalid_reason}): {url}")
            return result

        basic_match_info = get_basic_match_info(soup, url)
        result["event"] = basic_match_info["event"]
        tournament = normalize_filename(basic_match_info["event"])
        purge_match_rows(tournament, url, folder=folder)
        purge_open_folder(soup, tournament, url, folder=folder)

        logger.info(f"processing: {url}")
        dropped = drop_repeated_maps(soup)
        if dropped:
            logger.warning(f"mapa repetido en la serie (copia de vlr), descarto game_id {dropped}: {url}")
        # Round detail
        get_round_detail(
            soup=soup,
            basic_match_info=basic_match_info,
            folder=folder,
            encoding=encoding,
        )

        player_stats_dict = get_player_stats(
            soup=soup, basic_match_info=basic_match_info
        )
        save_player_stats_to_csv(
            player_stats_dict, folder=folder, encoding=encoding
        )
        # Player performance
        performance_dict = get_player_performance(
            url=url, basic_match_info=basic_match_info
        )
        save_player_performance_to_csv(
            player_performance_dict=performance_dict,
            folder=folder,
            encoding=encoding,
        )
        result["has_performance"] = bool(performance_dict["event"])

        # Team economy
        team_economy_dict = get_team_economy(
            url, basic_match_info=basic_match_info, soup=soup
        )
        save_team_economy(
            team_economy_dict[0], folder=folder, encoding=encoding
        )
        result["has_economy"] = bool(team_economy_dict[0]["event"])

        # Round logs (compras + kills/plant/defuse)
        result["has_logs"] = save_round_logs(soup, url, basic_match_info, folder=folder, encoding=encoding)

        draft = get_picks_bans(soup=soup, basic_match_info=basic_match_info)
        save_draft_to_csv(draft, url, folder=folder, encoding=encoding)

    except Exception as e:
        logger.warning(f"error processing {url}: {e}")
        # sin las filas que alcanzo a guardar: si no, process/upload suben el match a medias
        # (p.ej. round_detail y stats sin economy ni draft) y match_id lo da por subido
        if tournament is not None:
            purge_match_rows(tournament, url, folder=folder)
        result["status"] = "error"
        result["error"] = str(e)
        return result

    result["status"] = "ok"
    return result


def scrape_event(event_url, folder="csv", encoding="iso-8859-1", log=None, match_format=DEFAULT_MATCH_FORMAT):
    """Scrapea los matches jugados de una pagina de matches de un evento de vlr.

    Los matches ya registrados en scrape_log.csv como ok/skipped (o que agotaron los
    reintentos) se saltean sin pedir su pagina.

    Args:
        log (pd.DataFrame, optional): scrape_log ya cargado; si es None se lee de folder
        match_format (str): "format" del evento en events.json; se guarda en scrape_log y de
            ahi pasa a table_match_id / table_tournament

    Returns:
        int: cantidad de matches que terminaron con status error en esta corrida
    """
    if log is None:
        log = load_log(folder)

    logger.info(f"scraping event: {event_url}")
    match_urls = linkExtractor(event_url)
    changed = sync_match_format(log, match_urls, match_format)
    if changed:
        logger.info(f"match_format={match_format} en {changed} matches ya registrados")
        save_log(log, folder)
    pending = [url for url in match_urls if not should_skip(log, url)]
    logger.info(
        f"{len(match_urls)} completados / {len(match_urls) - len(pending)} ya en scrape_log"
        f" / {len(pending)} pendientes"
    )

    error_count = 0
    for match_url in pending:
        result = process_match(match_url, folder=folder, encoding=encoding)
        if result["status"] is None:
            continue
        log = record(
            log,
            match_url,
            status=result["status"],
            event=result["event"],
            error=result["error"],
            has_performance=result["has_performance"],
            has_economy=result["has_economy"],
            has_logs=result["has_logs"],
            match_format=match_format,
        )
        # guardar despues de cada match: si la corrida se corta, lo hecho queda registrado
        save_log(log, folder)
        if result["status"] == "error":
            error_count += 1
    return error_count


def scrape_all(events, folder="csv", encoding="iso-8859-1"):
    """Scrapea una lista de eventos (dicts de events.json con name/url).

    Returns:
        int: total de matches con error en todos los eventos, mas 1 por evento que fallo entero
    """
    total_errors = 0
    for event in events:
        logger.info(f"event: {event.get('name', event['url'])}")
        # se relee por evento porque scrape_event guarda el log despues de cada match
        try:
            total_errors += scrape_event(
                event["url"], folder=folder, encoding=encoding,
                match_format=event.get("format", DEFAULT_MATCH_FORMAT),
            )
        except Exception:
            # p.ej. no se pudo leer la pagina de matches del evento: se sigue con los demas
            # y cuenta como un error mas para el ::warning:: del cli
            logger.exception(f"fallo el scrape del evento {event['url']}")
            total_errors += 1
    return total_errors


def backfill_logs(folder="csv", encoding="iso-8859-1", limit=None, tournament=None):
    """Agrega la solapa logs a los matches ok de scrape_log.csv que todavia no la tienen.

    Solo purga y reescribe round_buy_ / round_events_; no cambia status ni attempts, pero
    actualiza last_attempt para que el upload incremental re-suba la serie.

    Args:
        limit (int, optional): maximo de matches a procesar en esta corrida
        tournament (str, optional): solo los matches de este torneo normalizado

    Returns:
        int: cantidad de matches que fallaron
    """
    log = load_log(folder)
    pending = log[(log["status"] == "ok") & (log["has_logs"] == "")]
    if tournament:
        pending = pending[pending["tournament"] == tournament]
    urls = list(pending["url"])
    if limit:
        urls = urls[:limit]
    logger.info(f"backfill-logs: {len(pending)} matches sin logs, proceso {len(urls)}")

    error_count = 0
    for count, url in enumerate(urls, 1):
        time.sleep(random.randint(1, 2))
        try:
            soup = soup_open(url)
            drop_repeated_maps(soup)
            basic_match_info = get_basic_match_info(soup, url)
            purge_match_rows(
                normalize_filename(basic_match_info["event"]), url, folder=folder, prefixes=LOGS_PREFIXES
            )
            has_logs = save_round_logs(soup, url, basic_match_info, folder=folder, encoding=encoding)
        except Exception as e:
            logger.warning(f"backfill-logs: error en {url}: {e}")
            error_count += 1
            continue
        log = update_fields(log, url, has_logs=has_logs)
        save_log(log, folder)
        logger.info(f"backfill-logs {count}/{len(urls)}: {url} (logs: {has_logs})")
    return error_count
