"""Configuración: variables de entorno, leídas también de .env en la raíz."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]


def _cargar_env() -> None:
    ruta = RAIZ / ".env"
    if not ruta.exists():
        return
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if linea and not linea.startswith("#") and "=" in linea:
            clave, valor = linea.split("=", 1)
            os.environ.setdefault(clave.strip(), valor.strip().strip("'\""))


@dataclass(frozen=True)
class Config:
    bd_url: str
    canal: str
    duracion_minima: int
    datos: Path
    ejecutor: str
    lote_tamano: int
    metadatos_por_ejecucion: int
    cesga_host: str
    cesga_dir: str
    whisper: str
    llm: str
    cookies: str | None


def cargar() -> Config:
    _cargar_env()
    bd_url = os.environ.get("NFM_BD_URL", "")
    if not bd_url:
        raise SystemExit("Falta NFM_BD_URL en .env (conexión del rol pipeline a Postgres)")
    return Config(
        bd_url=bd_url,
        canal=os.environ.get("NFM_CANAL", "https://www.youtube.com/@NFMpodcast/videos"),
        # Por debajo de 30 min son cortes, explicativos y Shorts, no episodios.
        duracion_minima=int(os.environ.get("NFM_DURACION_MINIMA", "1800")),
        datos=Path(os.environ.get("NFM_DATOS", RAIZ / "backend" / "datos")),
        ejecutor=os.environ.get("NFM_EJECUTOR", "local"),
        lote_tamano=int(os.environ.get("NFM_LOTE", "6")),
        metadatos_por_ejecucion=int(os.environ.get("NFM_METADATOS_POR_EJECUCION", "20")),
        cesga_host=os.environ.get("NFM_CESGA_HOST", "cesga"),
        cesga_dir=os.environ.get("NFM_CESGA_DIR", ""),  # vacío: $STORE/nfm
        whisper=os.environ.get("NFM_WHISPER", "large-v3-turbo"),
        llm=os.environ.get("NFM_LLM", "qwen3:14b"),
        cookies=os.environ.get("NFM_YTDLP_COOKIES") or None,
    )
