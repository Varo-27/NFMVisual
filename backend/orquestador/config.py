"""Configuración: variables de entorno, leídas también de .env en la raíz."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) nfm-visu/0.1"


def _load_env_file() -> None:
    path = PROJECT_ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


@dataclass(frozen=True)
class Settings:
    database_url: str
    executor_name: str
    batch_size: int
    metadata_per_run: int
    cesga_host: str
    cesga_dir: str
    cookies_path: str | None
    data_dir: Path = PROJECT_ROOT / "backend" / "datos"


def load_settings() -> Settings:
    _load_env_file()
    database_url = os.environ.get("NFM_BD_URL", "")
    if not database_url:
        raise SystemExit("Falta NFM_BD_URL en .env (conexión del rol pipeline a Postgres)")
    return Settings(
        database_url=database_url,
        executor_name=os.environ.get("NFM_EJECUTOR", "local"),
        batch_size=int(os.environ.get("NFM_LOTE", "6")),
        metadata_per_run=int(os.environ.get("NFM_METADATOS_POR_EJECUCION", "20")),
        cesga_host=os.environ.get("NFM_CESGA_HOST", "cesga"),
        cesga_dir=os.environ.get("NFM_CESGA_DIR", ""),  # vacío: $STORE/nfm
        cookies_path=os.environ.get("NFM_YTDLP_COOKIES") or None,
    )
