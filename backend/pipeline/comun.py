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

WORK_TYPES = ["libro", "articulo", "podcast", "video", "pelicula", "serie", "informe", "otro"]
PLACEHOLDER_VALUES = {"", "ninguno", "ninguna", "no aplica", "n/a", "desconocido", "sin título", "sin titulo"}


def read_json(path: Path) -> Any:
    with open(path, encoding="utf-8") as file:
        return json.load(file)


def write_json(path: Path, data: Any) -> None:
    """Escribe de forma atómica: nunca queda un JSON a medias si el job muere."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    with open(temporary_path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, separators=(",", ":"))
    os.replace(temporary_path, path)


def format_timestamp(total_seconds: float) -> str:
    seconds = int(total_seconds)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def normalize_text(text: str) -> str:
    """Minúsculas, sin tildes ni signos: para comparar textos escritos de forma distinta."""
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9ñ ]+", " ", text).strip()


def is_placeholder(text: str | None) -> bool:
    """El modelo escribe «ninguno», «N/A» o «?» en los campos que no sabe."""
    return (text or "").strip(string.punctuation + " ¿¡«»").lower() in PLACEHOLDER_VALUES


class StepTimer:
    """Mide cuánto tarda cada paso."""

    def __init__(self) -> None:
        self.durations: dict[str, float] = {}

    @contextmanager
    def measure(self, step_name: str):
        started_at = time.perf_counter()
        yield
        self.durations[step_name] = round(time.perf_counter() - started_at, 1)


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def save_error_trace(batch_dir: Path, youtube_id: str, stage: str) -> None:
    """Deja la excepción en LOTE/salida/errores, donde la busca el orquestador."""
    path = batch_dir / "salida" / "errores" / f"{youtube_id}-{stage}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(traceback.format_exc(), encoding="utf-8")
    log(f"Error en {youtube_id}; sigo con el siguiente")
