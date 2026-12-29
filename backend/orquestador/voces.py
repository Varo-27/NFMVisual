"""Revisión a mano de las voces, escuchando su fragmento en YouTube.

    python -m backend.orquestador voces YOUTUBE_ID                      lista las voces del episodio
    python -m backend.orquestador voces YOUTUBE_ID SPEAKER_XX "Nombre"  esa voz es de Nombre
    python -m backend.orquestador voces YOUTUBE_ID SPEAKER_XX -         no es de nadie (sintonía, público...)

Lo asignado aquí es origen manual: el análisis no lo vuelve a tocar, y la huella pasa
a la biblioteca con que se reconoce a esa persona en los demás episodios.
"""

from __future__ import annotations

from backend.pipeline.comun import format_timestamp

from .bd import connect
from .config import Settings
from .pasos import get_or_create_person_id


def list_voices(settings: Settings, youtube_id: str) -> None:
    with connect(settings.database_url) as connection:
        episode = connection.execute("select id, titulo from episodios where youtube_id = %s", (youtube_id,)).fetchone()
        if not episode:
            raise SystemExit(f"No conozco el episodio {youtube_id}")
        print(f"{youtube_id}  {episode['titulo']}\n")
        voices = connection.execute(
            """select h.etiqueta, p.nombre, h.origen, h.confianza, h.estado, h.segundos, h.inicio, h.fin
               from huellas h left join personas p on p.id = h.persona_id
               where h.episodio_id = %s order by h.etiqueta""", (episode["id"],)).fetchall()
        for voice in voices:
            source_note = f"{voice['origen']}, {voice['confianza']:.2f}" if voice["origen"] else "sin nombre"
            print(
                f"{voice['etiqueta']}  {voice['nombre'] or '?'} ({source_note}, {voice['estado']})"
                f"  {voice['segundos'] / 60:.1f} min"
            )
            if voice["inicio"] is not None:
                print(
                    f"   {format_timestamp(voice['inicio'])}-{format_timestamp(voice['fin'])}"
                    f"  https://youtu.be/{youtube_id}?t={int(voice['inicio'])}"
                )
        if not voices:
            print("Sin voces: el episodio no está transcrito.")


def assign_voice(settings: Settings, youtube_id: str, label: str, name: str) -> None:
    with connect(settings.database_url) as connection:
        person_id = None if name == "-" else get_or_create_person_id(connection, name.strip())
        updated_voice = connection.execute(
            """update huellas h set persona_id = %s, origen = 'manual', confianza = 1, estado = %s
               from episodios e where e.id = h.episodio_id and e.youtube_id = %s and h.etiqueta = %s
               returning h.id""",
            (person_id, "confirmada" if person_id else "descartada", youtube_id, label)).fetchone()
        if not updated_voice:
            raise SystemExit(f"No hay {label} en {youtube_id}")
    print(f"{youtube_id} {label}: {'nadie' if person_id is None else name}")
