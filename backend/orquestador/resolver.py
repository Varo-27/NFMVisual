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

from backend.pipeline.comun import log
from backend.pipeline.similitud import fichas

from .bd import Json, conexion
from .config import Config
from .pasos import _obra
from .youtube import UA

UMBRAL = 0.5


def parecido(a: str, b: str) -> float:
    fa, fb = set(fichas(a)), set(fichas(b))
    return len(fa & fb) / max(len(fa | fb), 1)


def buscar_eom(consulta: str) -> list[dict]:
    r = requests.get(
        "https://elordenmundial.com/wp-json/wp/v2/search",
        params={"search": consulta, "per_page": 5, "subtype": "post"},
        headers={"User-Agent": UA}, timeout=20,
    )
    r.raise_for_status()
    return [{"titulo": html.unescape(x["title"]), "url": x["url"], "autor": None, "fuente": "elordenmundial"} for x in r.json()]


def buscar_libro(titulo: str, autor: str | None) -> list[dict]:
    r = requests.get(
        "https://openlibrary.org/search.json",
        params={"q": f"{titulo} {autor or ''}".strip(), "fields": "key,title,author_name,first_publish_year", "limit": 5},
        headers={"User-Agent": UA}, timeout=30,
    )
    r.raise_for_status()
    return [
        {"titulo": d["title"], "autor": ", ".join(d.get("author_name", [])[:2]) or None,
         "url": f"https://openlibrary.org{d['key']}", "anio": d.get("first_publish_year"), "fuente": "openlibrary"}
        for d in r.json().get("docs", [])
    ]


def resolver(cfg: Config, limite: int = 40) -> None:
    with conexion(cfg.bd_url) as con:
        refs = con.execute(
            """select id, descripcion, detalle from referencias
               where tipo = 'obra' and obra_id is null and estado = 'dudosa' and not (detalle ? 'resolucion')
               order by id limit %s""", (limite,)).fetchall()
        enlazadas = 0
        for r in refs:
            d = r["detalle"]
            tipo, titulo, autor = d.get("obra_tipo") or "otro", (d.get("titulo") or "").strip(), d.get("autor")
            consulta = titulo or r["descripcion"] or ""
            candidatos: list[dict] = []
            try:
                if tipo == "libro" and titulo:
                    candidatos = buscar_libro(titulo, autor)
                elif tipo in ("articulo", "informe") and consulta:
                    candidatos = buscar_eom(consulta)
            except requests.RequestException as e:
                log(f"Resolver: fallo de red con la referencia {r['id']}: {e}")
                continue
            for c in candidatos:
                c["parecido"] = round(parecido(consulta, c["titulo"]), 2)
            candidatos.sort(key=lambda c: -c["parecido"])
            elegido = candidatos[0] if candidatos and candidatos[0]["parecido"] >= UMBRAL else None
            obra = None
            if elegido:
                obra = _obra(con, tipo, elegido["titulo"], elegido.get("autor") or autor, elegido["url"])
                enlazadas += 1
            elif titulo:
                obra = _obra(con, tipo, titulo, autor, None)  # sin URL, pero ya es un nodo del grafo
            resolucion = {"fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                          "candidatos": candidatos[:5], "elegido": elegido["url"] if elegido else None}
            con.execute("update referencias set obra_id = %s, detalle = detalle || %s::jsonb where id = %s",
                        (obra, Json({"resolucion": resolucion}), r["id"]))
            con.commit()
            time.sleep(1)
    log(f"Resolver: {len(refs)} obras revisadas, {enlazadas} enlazadas")
