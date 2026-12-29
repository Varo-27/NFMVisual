"""Busca en internet las obras citadas que no estaban en la descripción.

Fuentes deterministas, no un modelo: el buscador de El Orden Mundial (API de
WordPress) para artículos y Open Library para libros. Solo se enlaza si el
título encontrado se parece de verdad al citado; si no, quedan los candidatos
en `detalle` para revisarlos a mano.
"""

from __future__ import annotations

import html
import time
from datetime import datetime, timezone

import requests
from psycopg.types.json import Json

from backend.pipeline.comun import log
from backend.pipeline.similitud import extract_keywords, jaccard_similarity

from .bd import connect
from .config import USER_AGENT, Settings
from .pasos import get_or_create_work_id

MIN_TITLE_SIMILARITY = 0.5
WORKS_PER_RUN = 40


def search_el_orden_mundial(query: str) -> list[dict]:
    response = requests.get(
        "https://elordenmundial.com/wp-json/wp/v2/search",
        params={"search": query, "per_page": 5, "subtype": "post"},
        headers={"User-Agent": USER_AGENT}, timeout=20,
    )
    response.raise_for_status()
    return [
        {"titulo": html.unescape(article["title"]), "url": article["url"], "autor": None, "fuente": "elordenmundial"}
        for article in response.json()
    ]


def search_open_library(title: str, author: str | None) -> list[dict]:
    response = requests.get(
        "https://openlibrary.org/search.json",
        params={
            "q": f"{title} {author or ''}".strip(),
            "fields": "key,title,author_name,first_publish_year",
            "limit": 5,
        },
        headers={"User-Agent": USER_AGENT},
        timeout=30,
    )
    response.raise_for_status()
    return [
        {
            "titulo": book["title"],
            "autor": ", ".join(book.get("author_name", [])[:2]) or None,
            "url": f"https://openlibrary.org{book['key']}",
            "anio": book.get("first_publish_year"),
            "fuente": "openlibrary",
        }
        for book in response.json().get("docs", [])
    ]


def resolve_works(settings: Settings) -> None:
    with connect(settings.database_url) as connection:
        references = connection.execute(
            """select id, descripcion, detalle from referencias
               where tipo = 'obra' and obra_id is null and estado = 'dudosa' and not (detalle ? 'resolucion')
               order by id limit %s""", (WORKS_PER_RUN,)).fetchall()
        linked_count = 0
        for reference in references:
            detail = reference["detalle"]
            work_type, title, author = detail["obra_tipo"], detail["titulo"].strip(), detail["autor"]
            query = title or reference["descripcion"]
            candidates: list[dict] = []
            try:
                if work_type == "libro" and title:
                    candidates = search_open_library(title, author)
                elif work_type in ("articulo", "informe") and query:
                    candidates = search_el_orden_mundial(query)
            except requests.RequestException as error:
                log(f"Resolver: fallo de red con la referencia {reference['id']}: {error}")
                continue
            for candidate in candidates:
                candidate["parecido"] = round(
                    jaccard_similarity(set(extract_keywords(query)), set(extract_keywords(candidate["titulo"]))), 2
                )
            candidates.sort(key=lambda candidate: -candidate["parecido"])
            chosen = candidates[0] if candidates and candidates[0]["parecido"] >= MIN_TITLE_SIMILARITY else None
            work_id = None
            if chosen:
                work_id = get_or_create_work_id(
                    connection, work_type, chosen["titulo"], chosen["autor"] or author, chosen["url"]
                )
                linked_count += 1
            elif title:
                # Sin URL, pero ya es un nodo del grafo.
                work_id = get_or_create_work_id(connection, work_type, title, author, None)
            resolution = {"fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                          "candidatos": candidates[:5], "elegido": chosen["url"] if chosen else None}
            connection.execute("update referencias set obra_id = %s, detalle = detalle || %s::jsonb where id = %s",
                               (work_id, Json({"resolucion": resolution}), reference["id"]))
            connection.commit()
            time.sleep(1)
    log(f"Resolver: {len(references)} obras revisadas, {linked_count} enlazadas")
