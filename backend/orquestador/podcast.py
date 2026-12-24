"""Lista completa de episodios desde el feed RSS del podcast.

Es el feed que leen Spotify y Apple Podcasts: trae todos los episodios, también los
que no están en YouTube, con título, fecha y duración, y en una sola petición, sin
los bloqueos de YouTube. La URL sale del directorio de Apple:
https://itunes.apple.com/lookup?id=1687260829
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import requests

FEED = "https://feeds.megaphone.fm/EOM2256929256"
UA = "Mozilla/5.0 (X11; Linux x86_64) nfm-visu/0.1"
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"

NUMERO = re.compile(r"^\s*(\d+)\s*[.:-]\s*")
SUFIJO = re.compile(r",?\s*por El Orden Mundial\s*$", re.IGNORECASE)


def segundos(duracion: str | None) -> int | None:
    """itunes:duration viene en segundos ("6539") o como [HH:]MM:SS."""
    if not duracion or not duracion.strip():
        return None
    try:
        partes = [float(p) for p in duracion.strip().split(":")]
    except ValueError:
        return None
    total = 0.0
    for p in partes:
        total = total * 60 + p
    return int(total) or None


def episodio(item: ET.Element) -> dict:
    titulo = " ".join((item.findtext("title") or "").split())
    m = NUMERO.match(titulo)
    numero = int(m[1]) if m else None
    limpio = SUFIJO.sub("", titulo[m.end():] if m else titulo).strip()
    fecha = item.findtext("pubDate")
    try:
        publicado_en = parsedate_to_datetime(fecha).date().isoformat() if fecha else None
    except (TypeError, ValueError):
        publicado_en = None
    return {
        "numero": numero,
        "titulo": limpio or titulo,
        "publicado_en": publicado_en,
        "duracion_s": segundos(item.findtext(f"{ITUNES}duration")),
        "tipo": (item.findtext(f"{ITUNES}episodeType") or "full").strip(),
        "guid": (item.findtext("guid") or "").strip() or None,
        "enlace": (item.findtext("link") or "").strip() or None,
    }


def episodios(url: str = FEED) -> list[dict]:
    """Todos los episodios del feed, del más antiguo al más nuevo."""
    r = requests.get(url, headers={"User-Agent": UA}, timeout=60)
    r.raise_for_status()
    canal = ET.fromstring(r.content).find("channel")
    if canal is None:
        raise ValueError(f"{url} no parece un feed RSS")
    lista = [episodio(it) for it in canal.findall("item")]
    return sorted(lista, key=lambda e: (e["publicado_en"] or "", e["numero"] or 0))


def revisar(lista: list[dict]) -> dict:
    """Cuántos traen cada dato y qué números faltan o se repiten.

    Los «EOM Explica» cortos van como bonus pero comparten la numeración.
    """
    numeros = [e["numero"] for e in lista if e["numero"] is not None]
    vistos: set[int] = set()
    repetidos = sorted({n for n in numeros if n in vistos or vistos.add(n)})
    faltan = sorted(set(range(1, max(numeros) + 1)) - set(numeros)) if numeros else []
    return {
        "total": len(lista),
        "por_tipo": {t: sum(e["tipo"] == t for e in lista) for t in sorted({e["tipo"] for e in lista})},
        "con_fecha": sum(bool(e["publicado_en"]) for e in lista),
        "con_duracion": sum(bool(e["duracion_s"]) for e in lista),
        "sin_numero": [e["titulo"] for e in lista if e["numero"] is None],
        "numeros_que_faltan": faltan,
        "numeros_repetidos": repetidos,
    }
