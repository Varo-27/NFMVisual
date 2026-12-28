"""Revisión a mano de las voces, escuchando su fragmento en YouTube.

    python -m backend.orquestador voces YOUTUBE_ID                      lista las voces del episodio
    python -m backend.orquestador voces YOUTUBE_ID SPEAKER_XX "Nombre"  esa voz es de Nombre
    python -m backend.orquestador voces YOUTUBE_ID SPEAKER_XX -         no es de nadie (sintonía, público...)

Lo asignado aquí es origen manual: el análisis no lo vuelve a tocar, y la huella pasa
a la biblioteca con que se reconoce a esa persona en los demás episodios.
"""

from __future__ import annotations

from .bd import conexion
from .config import Config
from .pasos import _persona


def _mmss(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def listar(cfg: Config, youtube_id: str) -> None:
    with conexion(cfg.bd_url) as con:
        ep = con.execute("select id, titulo from episodios where youtube_id = %s", (youtube_id,)).fetchone()
        if not ep:
            raise SystemExit(f"No conozco el episodio {youtube_id}")
        print(f"{youtube_id}  {ep['titulo']}\n")
        huellas = con.execute(
            """select h.etiqueta, p.nombre, h.origen, h.confianza, h.estado, h.segundos, h.inicio, h.fin
               from huellas h left join personas p on p.id = h.persona_id
               where h.episodio_id = %s order by h.etiqueta""", (ep["id"],)).fetchall()
        for h in huellas:
            origen = f"{h['origen']}, {h['confianza']:.2f}" if h["origen"] else "sin nombre"
            print(f"{h['etiqueta']}  {h['nombre'] or '?'} ({origen}, {h['estado']})  {(h['segundos'] or 0) / 60:.1f} min")
            if h["inicio"] is not None:
                print(f"   {_mmss(h['inicio'])}-{_mmss(h['fin'])}  https://youtu.be/{youtube_id}?t={int(h['inicio'])}")
        if not huellas:
            print("Sin voces: el episodio no está transcrito.")


def asignar(cfg: Config, youtube_id: str, etiqueta: str, nombre: str) -> None:
    with conexion(cfg.bd_url) as con:
        persona = None if nombre == "-" else _persona(con, nombre.strip())
        fila = con.execute(
            """update huellas h set persona_id = %s, origen = 'manual', confianza = 1, estado = %s
               from episodios e where e.id = h.episodio_id and e.youtube_id = %s and h.etiqueta = %s
               returning h.id""",
            (persona, "confirmada" if persona else "descartada", youtube_id, etiqueta)).fetchone()
        if not fila:
            raise SystemExit(f"No hay {etiqueta} en {youtube_id}")
        con.commit()
    print(f"{youtube_id} {etiqueta}: {'nadie' if persona is None else nombre}")
