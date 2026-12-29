"""Los pasos del orquestador. Cada uno es corto y se puede repetir sin romper nada."""

from __future__ import annotations

import json
import random
import time
from datetime import datetime

from psycopg.types.json import Json

from backend.pipeline.comun import WORK_TYPES, is_placeholder, write_json, read_json, log
from backend.pipeline.similitud import VOICE_MATCH_THRESHOLD, select_representative_voiceprints, find_closest_voiceprint

from . import youtube
from .bd import connect
from .config import Settings
from .ejecutores import RUNNING, create_executor

MAX_ATTEMPTS = 3
MIN_EPISODE_SECONDS = 1800  # por debajo son cortes, explicativos y Shorts, no episodios


# ------------------------------------------------------------------ sincronizar

def sync_episodes(settings: Settings) -> None:
    """Añade los episodios nuevos del canal y completa sus metadatos poco a poco."""
    videos = youtube.list_channel_videos(settings.cookies_path)
    episodes = [video for video in videos if (video["duracion_s"] or 0) >= MIN_EPISODE_SECONDS]
    log(f"Canal: {len(videos)} vídeos, {len(episodes)} episodios de {MIN_EPISODE_SECONDS // 60} min o más")
    with connect(settings.database_url) as connection:
        with connection.cursor() as cursor:
            cursor.executemany(
                """insert into episodios (youtube_id, titulo, duracion_s) values (%(youtube_id)s, %(titulo)s, %(duracion_s)s)
                   on conflict (youtube_id) do update set titulo = excluded.titulo, duracion_s = excluded.duracion_s""",
                episodes,
            )
        connection.commit()
        pending = connection.execute(
            "select id, youtube_id from episodios where publicado_en is null order by id limit %s",
            (settings.metadata_per_run,)).fetchall()

        completed_count = 0
        for episode in pending:
            try:
                metadata = youtube.fetch_metadata(episode["youtube_id"], settings.cookies_path)
            except youtube.YouTubeBlockedError:
                log("YouTube pide confirmar que no es un bot: sigo en la próxima ejecución")
                break
            except Exception as error:  # vídeo privado o borrado: no bloquea al resto
                log(f"Sin metadatos para {episode['youtube_id']}: {error}")
                continue
            links = [
                {"url": url, "titulo": youtube.fetch_link_title(url)}
                for url in youtube.extract_cited_links(metadata["descripcion"])
            ]
            connection.execute(
                """update episodios set publicado_en = %s, descripcion = %s, enlaces = %s,
                   titulo = coalesce(%s, titulo) where id = %s""",
                (metadata["publicado_en"], metadata["descripcion"], Json(links), metadata["titulo"], episode["id"]))
            # Solo con metadatos se puede transcribir (la descripción orienta a Whisper).
            connection.execute(
                "insert into trabajos (episodio_id, tipo) values (%s, 'transcripcion') on conflict do nothing",
                (episode["id"],),
            )
            connection.commit()
            completed_count += 1
            time.sleep(10 + random.random() * 10)  # YouTube bloquea si se va deprisa
        remaining_count = connection.execute(
            "select count(*) as n from episodios where publicado_en is null"
        ).fetchone()["n"]
    log(f"Metadatos: {completed_count} completados, {remaining_count} pendientes")


# ------------------------------------------------------------------ enviar

def _build_catalog(connection) -> list[dict]:
    # Los episodios aún sin metadatos van sin fecha: sincronizar rellena del más
    # nuevo al más viejo, así que son antiguos y el análisis los trata como anteriores.
    rows = connection.execute(
        """select youtube_id, titulo, publicado_en::text, coalesce(descripcion, '') as descripcion
           from episodios e order by e.publicado_en nulls first""").fetchall()
    return [{"youtube_id": row["youtube_id"], "titulo": row["titulo"], "publicado_en": row["publicado_en"],
             "resumen": youtube.summarize_description(row["descripcion"])} for row in rows]


def _build_voice_library(connection) -> dict:
    """La biblioteca de voces de cada persona para reconocerla en episodios nuevos: sus
    huellas confirmadas, una por episodio. Si hay muchas, similitud.select_representative_voiceprints elige
    las más variadas."""
    rows = connection.execute(
        """select p.nombre, h.huella::text as huella, h.origen = 'manual' as revisada
           from huellas h join personas p on p.id = h.persona_id
           where h.estado = 'confirmada' and h.huella is not null
           order by p.nombre, h.id""").fetchall()
    voiceprints_by_person: dict[str, list] = {}
    for row in rows:
        voiceprints_by_person.setdefault(row["nombre"], []).append((json.loads(row["huella"]), row["revisada"]))
    return {
        "personas": [
            {
                "nombre": name,
                "huellas": select_representative_voiceprints(
                    [voiceprint for voiceprint, _ in entries], [is_reviewed for _, is_reviewed in entries]
                ),
            }
            for name, entries in voiceprints_by_person.items()
        ]
    }


def _fetch_pending_episodes(connection, stage: str, limit: int, youtube_ids: list[str] | None = None) -> list[dict]:
    """Episodios con ese trabajo pendiente, los más recientes antes. Para analizar hace
    falta la transcripción."""
    return connection.execute(
        """select e.id, e.youtube_id, e.titulo, e.publicado_en::text, e.duracion_s, e.descripcion, e.enlaces
           from trabajos t join episodios e on e.id = t.episodio_id
           where t.tipo = %(tipo)s and t.estado = 'pendiente'
             and (t.tipo = 'transcripcion' or exists (select 1 from transcripciones x where x.episodio_id = e.id))
             and (%(ids)s::text[] is null or e.youtube_id = any(%(ids)s::text[]))
           order by e.publicado_en desc limit %(limite)s""",
        {"tipo": stage, "ids": youtube_ids, "limite": limit}).fetchall()


def submit_batch(settings: Settings, reanalysis_ids: list[str] | None = None) -> None:
    """Prepara y lanza un lote. Con reanalysis_ids (youtube_ids) manda solo el
    análisis de esos episodios, ya transcritos: para repetirlo tras cambiar el prompt."""
    executor = create_executor(settings)
    with connect(settings.database_url) as connection:
        submitted_jobs = connection.execute(
            "select distinct externo_id from trabajos where estado = 'enviado' and externo_id is not null").fetchall()
        if not executor.is_free([job["externo_id"] for job in submitted_jobs]):
            log("El ejecutor está ocupado: no envío nada")
            return
        # Primero episodios por transcribir; si no hay, análisis pendientes de los ya transcritos.
        stages = ["transcripcion", "analisis"]
        pending = [] if reanalysis_ids else _fetch_pending_episodes(connection, "transcripcion", settings.batch_size)
        if not pending:
            stages = ["analisis"]
            pending = _fetch_pending_episodes(connection, "analisis", settings.batch_size * 3, reanalysis_ids)
        if not pending:
            log("Nada pendiente")
            return

        batch_name = datetime.now().strftime("%Y%m%d-%H%M%S")
        batch_dir = settings.data_dir / "lotes" / batch_name
        episodes: dict[int, dict] = {}
        for episode in pending:
            episode_id, youtube_id = episode.pop("id"), episode["youtube_id"]
            try:
                if "transcripcion" in stages:
                    episode["audio"] = youtube.download_audio(
                        youtube_id, batch_dir / "audio", settings.cookies_path
                    ).name
                else:
                    transcript_row = connection.execute(
                        "select datos from transcripciones where episodio_id = %s", (episode_id,)
                    ).fetchone()
                    write_json(batch_dir / "salida" / "transcripciones" / f"{youtube_id}.json", transcript_row["datos"])
            except youtube.YouTubeBlockedError:
                log("YouTube pide confirmar que no es un bot: envío lo que ya tengo")
                break
            except Exception as error:
                log(f"No pude preparar {youtube_id}: {error}")
                _record_job_failure(connection, episode_id, stages[0], str(error))
                continue
            episodes[episode_id] = episode
        if not episodes:
            return

        write_json(batch_dir / "lote.json", {"nombre": batch_name, "episodios": list(episodes.values())})
        write_json(batch_dir / "catalogo.json", _build_catalog(connection))
        write_json(batch_dir / "voces.json", _build_voice_library(connection))
        external_id = executor.submit(batch_dir, stages)
        for stage in stages:
            connection.execute(
                """insert into trabajos (episodio_id, tipo, estado, lote, externo_id, intentos)
                   select unnest(%s::bigint[]), %s, 'enviado', %s, %s, 1
                   on conflict (episodio_id, tipo) do update set estado = 'enviado', lote = excluded.lote,
                     externo_id = excluded.externo_id, intentos = trabajos.intentos + 1, error = null, actualizado_en = now()""",
                (list(episodes), stage, batch_name, external_id))
    log(f"Lote {batch_name} enviado ({external_id}): {len(episodes)} episodios, etapas {stages}")


def reanalyze_episodes(settings: Settings, youtube_ids: list[str]) -> None:
    """Vuelve a analizar episodios ya transcritos (tras cambiar el prompt o el modelo)."""
    with connect(settings.database_url) as connection:
        requeued_count = connection.execute(
            """update trabajos t set estado = 'pendiente', intentos = 0, error = null, actualizado_en = now()
               from episodios e where e.id = t.episodio_id and t.tipo = 'analisis' and t.estado <> 'enviado'
                 and e.youtube_id = any(%s)
                 and exists (select 1 from transcripciones x where x.episodio_id = e.id)""",
            (youtube_ids,)).rowcount
    log(f"{requeued_count} análisis marcados para repetir")
    if requeued_count:
        submit_batch(settings, reanalysis_ids=youtube_ids)


def _record_job_failure(connection, episode_id: int, stage: str, error: str) -> None:
    connection.execute(
        """update trabajos set estado = case when intentos + 1 >= %s then 'error' else 'pendiente' end,
           intentos = intentos + 1, error = %s, actualizado_en = now() where episodio_id = %s and tipo = %s""",
        (MAX_ATTEMPTS, error[:2000], episode_id, stage),
    )


# ------------------------------------------------------------------ recoger

def collect_finished_batches(settings: Settings) -> None:
    executor = create_executor(settings)
    with connect(settings.database_url) as connection:
        batches = connection.execute(
            "select distinct lote, externo_id from trabajos where estado = 'enviado' and lote is not null").fetchall()
        for batch in batches:
            batch_dir = settings.data_dir / "lotes" / batch["lote"]
            state = executor.get_state(batch["externo_id"], batch_dir)
            if state == RUNNING:
                log(f"Lote {batch['lote']}: sigue en marcha")
                continue
            executor.fetch_results(batch_dir)
            output_dir = batch_dir / "salida"
            jobs = connection.execute(
                """select t.episodio_id, t.tipo, e.youtube_id from trabajos t
                   join episodios e on e.id = t.episodio_id where t.lote = %s and t.estado = 'enviado'
                   order by t.tipo desc""", (batch["lote"],)).fetchall()  # transcripción antes que análisis
            for job in jobs:
                transcript_path = output_dir / "transcripciones" / f"{job['youtube_id']}.json"
                analysis_path = output_dir / "analisis" / f"{job['youtube_id']}.json"
                result_path = transcript_path if job["tipo"] == "transcripcion" else analysis_path
                if result_path.exists():
                    save_result = save_transcript if job["tipo"] == "transcripcion" else save_analysis
                    save_result(connection, job["episodio_id"], read_json(result_path))
                    connection.execute(
                        """update trabajos set estado = 'hecho', error = null, actualizado_en = now()
                           where episodio_id = %s and tipo = %s""", (job["episodio_id"], job["tipo"]))
                elif not transcript_path.exists() and job["tipo"] == "analisis":
                    # Sin transcripción no se pudo analizar: no cuenta como intento.
                    connection.execute("""update trabajos set estado = 'pendiente', actualizado_en = now()
                                   where episodio_id = %s and tipo = 'analisis'""", (job["episodio_id"],))
                else:
                    error_path = output_dir / "errores" / f"{job['youtube_id']}-{job['tipo']}.txt"
                    reason = error_path.read_text()[-2000:] if error_path.exists() else f"sin resultado (lote {state})"
                    _record_job_failure(connection, job["episodio_id"], job["tipo"], reason)
                connection.commit()
            executor.clean_up(batch_dir)
            log(f"Lote {batch['lote']} recogido ({state})")


def _get_voice_sample_bounds(speaker: dict) -> tuple[float | None, float | None]:
    """El fragmento que se escucha para revisar la voz. Las transcripciones anteriores al
    2026-12-28 traen la huella media y varios clips: se escucha el más largo."""
    if speaker.get("clips"):
        speaker = max(speaker["clips"], key=lambda clip: clip["fin"] - clip["inicio"])
    return speaker.get("inicio"), speaker.get("fin")


def save_transcript(connection, episode_id: int, transcript: dict) -> None:
    connection.execute(
        """insert into transcripciones (episodio_id, datos) values (%s, %s)
           on conflict (episodio_id) do update set datos = excluded.datos, analisis = null, creado_en = now()""",
        (episode_id, Json(transcript)))
    # Otra diarización puede repartir las etiquetas de otra forma: las huellas se rehacen
    # y solo se conserva lo revisado a mano, llevado a la nueva voz que más se parezca.
    reviewed_voices = connection.execute(
        """select persona_id, estado, huella::text as huella from huellas
           where episodio_id = %s and origen = 'manual' and huella is not null""", (episode_id,)).fetchall()
    connection.execute("delete from huellas where episodio_id = %s", (episode_id,))
    new_voiceprints = {}
    for label, speaker in transcript["hablantes"].items():
        start, end = _get_voice_sample_bounds(speaker)
        if speaker["huella"]:
            new_voiceprints[label] = speaker["huella"]
        connection.execute(
            """insert into huellas (episodio_id, etiqueta, inicio, fin, huella, segundos)
               values (%s, %s, %s, %s, %s::extensions.vector, %s)""",
            (
                episode_id,
                label,
                start,
                end,
                json.dumps(speaker["huella"]) if speaker["huella"] else None,
                speaker["segundos"],
            ),
        )
    for reviewed_voice in reviewed_voices:
        label, similarity = find_closest_voiceprint(json.loads(reviewed_voice["huella"]), new_voiceprints)
        if similarity >= VOICE_MATCH_THRESHOLD:
            connection.execute(
                """update huellas set persona_id = %s, origen = 'manual', confianza = 1, estado = %s
                   where episodio_id = %s and etiqueta = %s""",
                (reviewed_voice["persona_id"], reviewed_voice["estado"], episode_id, label),
            )
            del new_voiceprints[label]
    # Si había análisis de una transcripción anterior, ya no vale.
    connection.execute(
        """insert into trabajos (episodio_id, tipo) values (%s, 'analisis')
           on conflict (episodio_id, tipo) do update set estado = 'pendiente' where trabajos.estado <> 'enviado'""",
        (episode_id,))


def get_or_create_person_id(connection, name: str) -> int:
    return connection.execute(
        """insert into personas (nombre) values (%s) on conflict (nombre) do update set nombre = excluded.nombre
           returning id""", (name,)).fetchone()["id"]


def get_or_create_work_id(connection, work_type: str, title: str, author: str | None, url: str | None) -> int:
    work_type = work_type if work_type in WORK_TYPES else "otro"
    author = None if is_placeholder(author) else author
    if url:
        return connection.execute(
            """insert into obras (tipo, titulo, autor, url) values (%s, %s, %s, %s)
               on conflict (url) do update set url = excluded.url returning id""",
            (work_type, title or url, author, url)).fetchone()["id"]
    row = connection.execute("select id from obras where url is null and tipo = %s and lower(titulo) = lower(%s)",
                             (work_type, title)).fetchone()
    return (row or connection.execute("insert into obras (tipo, titulo, autor) values (%s, %s, %s) returning id",
                                      (work_type, title, author)).fetchone())["id"]


def save_analysis(connection, episode_id: int, analysis: dict) -> None:
    connection.execute("update transcripciones set analisis = %s where episodio_id = %s", (Json(analysis), episode_id))

    for label, speaker in analysis["hablantes"].items():
        person_id = get_or_create_person_id(connection, speaker["nombre"]) if speaker["nombre"] else None
        # Se confirma solo si la voz y el contexto coinciden con buena similitud.
        status = (
            "confirmada"
            if speaker["origen"] == "voz" and speaker["acuerdo"] and speaker["confianza"] >= 0.75
            else "dudosa"
        )
        connection.execute(
            """update huellas set persona_id = %s, origen = %s, confianza = %s, estado = %s
               where episodio_id = %s and etiqueta = %s and origen is distinct from 'manual'""",
            (person_id, speaker["origen"], speaker["confianza"], status, episode_id, label))

    # Se rehacen las dudosas; las confirmadas o descartadas a mano se respetan.
    reviewed_references = connection.execute(
        "select tipo, segundo from referencias where episodio_id = %s and estado <> 'dudosa'", (episode_id,)).fetchall()
    connection.execute("delete from referencias where episodio_id = %s and estado = 'dudosa'", (episode_id,))
    for reference in analysis["referencias"]:
        if any(
            reviewed["tipo"] == reference["tipo"] and abs(reviewed["segundo"] - reference["segundo"]) <= 60
            for reviewed in reviewed_references
        ):
            continue
        cited_youtube_id = work_id = None
        detail = {
            key: reference.get(key)
            for key in ("obra_tipo", "titulo", "autor", "ventana", "coincidencia_cita", "minuto")
        }
        if reference["tipo"] != "obra":
            detail["emparejado"] = reference["episodio"]
            cited_youtube_id = reference["episodio"]["youtube_id"]
        elif reference["enlace"]:
            detail["enlace"] = reference["enlace"]
            work_id = get_or_create_work_id(
                connection, reference["obra_tipo"], reference["titulo"], reference["autor"], reference["enlace"]
            )
        connection.execute(
            """insert into referencias (episodio_id, segundo, tipo, episodio_citado_id, obra_id, cita, descripcion,
               detalle, confianza)
               values (%s, %s, %s, (select id from episodios where youtube_id = %s), %s, %s, %s, %s, %s)""",
            (
                episode_id,
                reference["segundo"],
                reference["tipo"],
                cited_youtube_id,
                work_id,
                reference["cita"],
                reference["descripcion"],
                Json(detail),
                reference["confianza"],
            ),
        )
