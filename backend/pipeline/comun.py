"""Utilidades compartidas por los jobs del pipeline y el orquestador."""

from __future__ import annotations

import json
import os
import re
import string
import time
import traceback
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any

TIPOS_OBRA = ["libro", "articulo", "podcast", "video", "pelicula", "serie", "informe", "otro"]
RELLENO = {"", "ninguno", "ninguna", "no aplica", "n/a", "desconocido", "sin título", "sin titulo"}


def leer_json(ruta: Path) -> Any:
    with open(ruta, encoding="utf-8") as f:
        return json.load(f)


def escribir_json(ruta: Path, datos: Any) -> None:
    """Escribe de forma atómica: nunca queda un JSON a medias si el job muere."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_suffix(ruta.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, ruta)


def mmss(segundos: float) -> str:
    s = int(segundos)
    h, resto = divmod(s, 3600)
    m, s = divmod(resto, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def normalizar(texto: str) -> str:
    """Minúsculas, sin tildes ni signos: para comparar textos escritos de forma distinta."""
    texto = unicodedata.normalize("NFKD", texto.lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9ñ ]+", " ", texto).strip()


def es_relleno(texto: str | None) -> bool:
    """El modelo escribe «ninguno», «N/A» o «?» en los campos que no sabe."""
    return (texto or "").strip(string.punctuation + " ¿¡«»").lower() in RELLENO


class Reloj:
    """Mide cuánto tarda cada paso."""

    def __init__(self) -> None:
        self.tiempos: dict[str, float] = {}

    @contextmanager
    def medir(self, nombre: str):
        t0 = time.perf_counter()
        yield
        self.tiempos[nombre] = round(time.perf_counter() - t0, 1)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def guardar_error(lote: Path, youtube_id: str, etapa: str) -> None:
    """Deja la excepción en LOTE/salida/errores, donde la busca el orquestador."""
    ruta = lote / "salida" / "errores" / f"{youtube_id}-{etapa}.txt"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(traceback.format_exc(), encoding="utf-8")
    log(f"Error en {youtube_id}; sigo con el siguiente")
