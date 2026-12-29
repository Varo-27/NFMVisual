"""Conexión a Postgres con el rol `pipeline` (solo puede tocar las tablas del pipeline)."""

from __future__ import annotations

import psycopg
from psycopg.rows import dict_row


def conexion(url: str) -> psycopg.Connection:
    """Para usar con `with`: al salir confirma los cambios (o los deshace si hubo error) y cierra."""
    # prepare_threshold=None: el pooler de Supabase en modo transacción no admite
    # sentencias preparadas.
    return psycopg.connect(url, row_factory=dict_row, prepare_threshold=None, connect_timeout=20)
