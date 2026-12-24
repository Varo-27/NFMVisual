"""Revisión a mano de los hablantes y sus clips de voz, escuchando en YouTube.

    python -m backend.orquestador voces YOUTUBE_ID                     lista hablantes y clips
    python -m backend.orquestador voces YOUTUBE_ID SPEAKER_XX "Nombre"  ese hablante es Nombre
    python -m backend.orquestador voces YOUTUBE_ID SPEAKER_XX -         no es nadie (sintonía, público...)
    python -m backend.orquestador clip CLIP_ID bien                    el clip es de su hablante
    python -m backend.orquestador clip CLIP_ID descartar               ruido, música o dos voces
    python -m backend.orquestador clip CLIP_ID "Nombre"                el clip es de otra persona

Lo asignado aquí es origen manual: el análisis no lo vuelve a tocar, y alimenta la
biblioteca de voces con que se reconoce a cada persona en los demás episodios.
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
        hablantes = con.execute(
            """select h.id, h.etiqueta, p.nombre, h.origen, h.confianza, h.estado, h.segundos, h.coherencia
               from hablantes h left join personas p on p.id = h.persona_id
               where h.episodio_id = %s order by h.etiqueta""", (ep["id"],)).fetchall()
        for h in hablantes:
            quien = h["nombre"] or "?"
            origen = f"{h['origen']}, {h['confianza']:.2f}" if h["origen"] else "sin nombre"
            coh = f"  coherencia {h['coherencia']:.2f}" if h["coherencia"] is not None else ""
            print(f"{h['etiqueta']}  {quien} ({origen}, {h['estado']})  {h['segundos'] / 60:.1f} min{coh}")
            clips = con.execute(
                """select c.id, c.inicio, c.fin, c.estado, p.nombre from clips c
                   left join personas p on p.id = c.persona_id where c.hablante_id = %s order by c.inicio""",
                (h["id"],)).fetchall()
            for c in clips:
                otra = f"  es {c['nombre']}" if c["nombre"] else ""
                print(f"   clip {c['id']:>5}  {_mmss(c['inicio'])}-{_mmss(c['fin'])}  "
                      f"https://youtu.be/{youtube_id}?t={int(c['inicio'])}  {c['estado']}{otra}")
        if not hablantes:
            print("Sin hablantes: el episodio no está transcrito.")


def asignar(cfg: Config, youtube_id: str, etiqueta: str, nombre: str) -> None:
    with conexion(cfg.bd_url) as con:
        persona = None if nombre == "-" else _persona(con, nombre.strip())
        fila = con.execute(
            """update hablantes h set persona_id = %s, origen = 'manual', confianza = 1, estado = 'confirmada'
               from episodios e where e.id = h.episodio_id and e.youtube_id = %s and h.etiqueta = %s
               returning h.id""", (persona, youtube_id, etiqueta)).fetchone()
        if not fila:
            raise SystemExit(f"No hay {etiqueta} en {youtube_id}")
        con.commit()
    print(f"{youtube_id} {etiqueta}: {'nadie' if persona is None else nombre}")


def clip(cfg: Config, clip_id: int, valor: str) -> None:
    with conexion(cfg.bd_url) as con:
        if valor == "bien":
            cambio = ("estado = 'confirmada', persona_id = null", ())
        elif valor == "descartar":
            cambio = ("estado = 'descartada', persona_id = null", ())
        else:
            cambio = ("estado = 'confirmada', persona_id = %s", (_persona(con, valor.strip()),))
        fila = con.execute(f"update clips set {cambio[0]} where id = %s returning id", (*cambio[1], clip_id)).fetchone()
        if not fila:
            raise SystemExit(f"No existe el clip {clip_id}")
        con.commit()
    print(f"clip {clip_id}: {valor}")
