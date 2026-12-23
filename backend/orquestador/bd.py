"""Conexión a Postgres con el rol `pipeline` (solo puede tocar las tablas del pipeline)."""

from __future__ import annotations

import json
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Json


@contextmanager
def conexion(url: str):
    # prepare_threshold=None: el pooler de Supabase en modo transacción no admite
    # sentencias preparadas.
    with psycopg.connect(url, row_factory=dict_row, prepare_threshold=None, connect_timeout=20) as con:
        yield con


def vector(v: list[float] | None) -> str | None:
    return json.dumps(v) if v else None


__all__ = ["conexion", "vector", "Json"]
