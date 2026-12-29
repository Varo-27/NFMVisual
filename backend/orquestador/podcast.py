"""Lista completa de episodios desde el feed RSS del podcast.

Es el feed que leen Spotify y Apple Podcasts: trae todos los episodios, también los
que no están en YouTube, con título, fecha y duración, y en una sola petición, sin
los bloqueos de YouTube. La URL sale del directorio de Apple:
https://itunes.apple.com/lookup?id=1687260829
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter
from email.utils import parsedate_to_datetime

import requests

from .config import USER_AGENT

FEED_URL = "https://feeds.megaphone.fm/EOM2256929256"
ITUNES_NAMESPACE = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"

EPISODE_NUMBER_PATTERN = re.compile(r"^\s*(\d+)\s*[.:-]\s*")
PUBLISHER_SUFFIX_PATTERN = re.compile(r",?\s*por El Orden Mundial\s*$", re.IGNORECASE)


def parse_duration(duration: str | None) -> int | None:
    """itunes:duration viene en segundos ("6539") o como [HH:]MM:SS."""
    total_seconds = 0.0
    try:
        for part in (duration or "").split(":"):
            total_seconds = total_seconds * 60 + float(part)
    except ValueError:
        return None
    return int(total_seconds) or None


def parse_feed_item(item: ET.Element) -> dict:
    full_title = " ".join((item.findtext("title") or "").split())
    number_match = EPISODE_NUMBER_PATTERN.match(full_title)
    number = int(number_match[1]) if number_match else None
    clean_title = PUBLISHER_SUFFIX_PATTERN.sub(
        "", full_title[number_match.end() :] if number_match else full_title
    ).strip()
    publication_date = item.findtext("pubDate")
    try:
        published_on = parsedate_to_datetime(publication_date).date().isoformat() if publication_date else None
    except (TypeError, ValueError):
        published_on = None
    return {
        "numero": number,
        "titulo": clean_title or full_title,
        "publicado_en": published_on,
        "duracion_s": parse_duration(item.findtext(f"{ITUNES_NAMESPACE}duration")),
        "tipo": (item.findtext(f"{ITUNES_NAMESPACE}episodeType") or "full").strip(),
        "guid": (item.findtext("guid") or "").strip() or None,
        "enlace": (item.findtext("link") or "").strip() or None,
    }


def fetch_episodes() -> list[dict]:
    """Todos los episodios del feed, del más antiguo al más nuevo."""
    response = requests.get(FEED_URL, headers={"User-Agent": USER_AGENT}, timeout=60)
    response.raise_for_status()
    channel = ET.fromstring(response.content).find("channel")
    if channel is None:
        raise ValueError(f"{FEED_URL} no parece un feed RSS")
    episodes = [parse_feed_item(item) for item in channel.findall("item")]
    return sorted(episodes, key=lambda episode: (episode["publicado_en"] or "", episode["numero"] or 0))


def summarize_episodes(episodes: list[dict]) -> dict:
    """Cuántos traen cada dato y qué números faltan o se repiten.

    Los «EOM Explica» cortos van como bonus pero comparten la numeración.
    """
    numbers = [episode["numero"] for episode in episodes if episode["numero"] is not None]
    return {
        "total": len(episodes),
        "por_tipo": dict(Counter(episode["tipo"] for episode in episodes)),
        "con_fecha": sum(bool(episode["publicado_en"]) for episode in episodes),
        "con_duracion": sum(bool(episode["duracion_s"]) for episode in episodes),
        "sin_numero": [episode["titulo"] for episode in episodes if episode["numero"] is None],
        "numeros_que_faltan": sorted(set(range(1, max(numbers, default=0) + 1)) - set(numbers)),
        "numeros_repetidos": sorted(number for number, count in Counter(numbers).items() if count > 1),
    }
