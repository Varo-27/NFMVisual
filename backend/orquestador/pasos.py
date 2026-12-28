"""Los pasos del orquestador. Cada uno es corto y se puede repetir sin romper nada."""

from __future__ import annotations

import json
import random
import shutil
import time
from datetime import datetime

from backend.pipeline.comun import escribir_json, leer_json, log
from backend.pipeline.similitud import biblioteca, mas_parecido

from . import youtube
from .bd import Json, conexion, vector
from .config import Config
from .ejecutores import CORRIENDO, crear

MAX_INTENTOS = 3


# ------------------------------------------------------------------ sincronizar

def sincronizar(cfg: Config) -> None:
    """Añade los episodios nuevos del canal y completa sus metadatos poco a poco."""
    videos = youtube.listar_canal(cfg.canal, cfg.cookies)
    episodios = [v for v in videos if (v["duracion_s"] or 0) >= cfg.duracion_minima]
    log(f"Canal: {len(videos)} vídeos, {len(episodios)} episodios de {cfg.duracion_minima // 60} min o más")
    with conexion(cfg.bd_url) as con:
        with con.cursor() as cur:
            cur.executemany(
                """insert into episodios (youtube_id, titulo, duracion_s) values (%(youtube_id)s, %(titulo)s, %(duracion_s)s)
                   on conflict (youtube_id) do update set titulo = excluded.titulo, duracion_s = excluded.duracion_s""",
                episodios,
            )
            pendientes = cur.execute(
                "select id, youtube_id from episodios where publicado_en is null order by id limit %s",
                (cfg.metadatos_por_ejecucion,),
            ).fetchall()
        con.commit()

        hechos = 0
        for ep in pendientes:
            try:
                m = youtube.metadatos(ep["youtube_id"], cfg.cookies)
            except youtube.Bloqueado:
                log("YouTube pide confirmar que no es un bot: sigo en la próxima ejecución")
                break
            except Exception as e:  # vídeo privado o borrado: no bloquea al resto
                log(f"Sin metadatos para {ep['youtube_id']}: {e}")
                continue
            lista = [{"url": u, "titulo": youtube.titulo_enlace(u)} for u in youtube.enlaces(m["descripcion"])]
            with con.cursor() as cur:
                cur.execute(
                    """update episodios set publicado_en = %s, descripcion = %s, enlaces = %s,
                       titulo = coalesce(%s, titulo) where id = %s""",
                    (m["publicado_en"], m["descripcion"], Json(lista), m["titulo"], ep["id"]),
                )
                # Solo con metadatos se puede transcribir (la descripción orienta a Whisper).
                cur.execute(
                    "insert into trabajos (episodio_id, tipo) values (%s, 'transcripcion') on conflict do nothing",
                    (ep["id"],),
                )
            con.commit()
            hechos += 1
            time.sleep(10 + random.random() * 10)  # YouTube bloquea si se va deprisa
        restantes = con.execute("select count(*) as n from episodios where publicado_en is null").fetchone()["n"]
    log(f"Metadatos: {hechos} completados, {restantes} pendientes")


# ------------------------------------------------------------------ enviar

def _catalogo(con) -> list[dict]:
    # Los episodios aún sin metadatos van sin fecha: sincronizar rellena del más
    # nuevo al más viejo, así que son antiguos y el análisis los trata como anteriores.
    filas = con.execute(
        "select youtube_id, titulo, publicado_en, descripcion from episodios order by publicado_en nulls first"
    ).fetchall()
    return [
        {"youtube_id": f["youtube_id"], "titulo": f["titulo"],
         "publicado_en": f["publicado_en"].isoformat() if f["publicado_en"] else None,
         "resumen": youtube.resumen(f["descripcion"] or "")}
        for f in filas
    ]


def _voces(con) -> dict:
    """La biblioteca de voces de cada persona para reconocerla en episodios nuevos: sus
    huellas confirmadas, una por episodio. Si hay muchas, similitud.biblioteca elige
    las más variadas."""
    filas = con.execute(
        """select p.nombre, h.huella::text as huella, h.origen = 'manual' as revisada
           from huellas h join personas p on p.id = h.persona_id
           where h.estado = 'confirmada' and h.huella is not null
           order by p.nombre, h.id""").fetchall()
    por_persona: dict[str, list] = {}
    for f in filas:
        por_persona.setdefault(f["nombre"], []).append((json.loads(f["huella"]), f["revisada"]))
    return {"personas": [
        {"nombre": nombre, "huellas": biblioteca([h for h, _ in hs], [r for _, r in hs])}
        for nombre, hs in por_persona.items()
    ]}


def enviar(cfg: Config, solo_analisis: list[str] | None = None) -> None:
    """Prepara y lanza un lote. Con solo_analisis (youtube_ids) manda solo el
    análisis de esos episodios, ya transcritos: para repetirlo tras cambiar el prompt."""
    ejecutor = crear(cfg)
    with conexion(cfg.bd_url) as con:
        enviados = [f["externo_id"] for f in con.execute(
            "select distinct externo_id from trabajos where estado = 'enviado' and externo_id is not null")]
        if ejecutor.huecos(enviados) == 0:
            log("El ejecutor está ocupado: no envío nada")
            return
        # Primero episodios por transcribir (los más recientes antes); si no hay,
        # análisis pendientes de episodios ya transcritos.
        filas = [] if solo_analisis else con.execute(
            """select e.id, e.youtube_id, e.titulo, e.publicado_en, e.duracion_s, e.descripcion, e.enlaces
               from trabajos t join episodios e on e.id = t.episodio_id
               where t.tipo = 'transcripcion' and t.estado = 'pendiente'
               order by e.publicado_en desc limit %s""", (cfg.lote_tamano,)).fetchall()
        etapas = ["transcripcion", "analisis"]
        if not filas:
            filas = con.execute(
                """select e.id, e.youtube_id, e.titulo, e.publicado_en, e.duracion_s, e.descripcion, e.enlaces
                   from trabajos t join episodios e on e.id = t.episodio_id
                   where t.tipo = 'analisis' and t.estado = 'pendiente'
                     and exists (select 1 from transcripciones x where x.episodio_id = e.id)
                     and (%s::text[] is null or e.youtube_id = any(%s::text[]))
                   order by e.publicado_en desc limit %s""",
                (solo_analisis, solo_analisis, cfg.lote_tamano * 3)).fetchall()
            etapas = ["analisis"]
        if not filas:
            log("Nada pendiente")
            return

        nombre = datetime.now().strftime("%Y%m%d-%H%M%S")
        lote_dir = cfg.datos / "lotes" / nombre
        episodios = []
        for f in filas:
            ep = {"youtube_id": f["youtube_id"], "titulo": f["titulo"], "publicado_en": f["publicado_en"].isoformat(),
                  "duracion_s": f["duracion_s"], "descripcion": f["descripcion"] or "", "enlaces": f["enlaces"] or []}
            try:
                if "transcripcion" in etapas:
                    ep["audio"] = youtube.descargar_audio(f["youtube_id"], lote_dir / "audio", cfg.cookies).name
                else:
                    t = con.execute("select datos from transcripciones where episodio_id = %s", (f["id"],)).fetchone()
                    escribir_json(lote_dir / "salida" / "transcripciones" / f"{f['youtube_id']}.json", t["datos"])
            except youtube.Bloqueado:
                log("YouTube pide confirmar que no es un bot: envío lo que ya tengo")
                break
            except Exception as e:
                log(f"No pude preparar {f['youtube_id']}: {e}")
                _fallo(con, f["id"], etapas[0], str(e))
                continue
            episodios.append((f["id"], ep))
        if not episodios:
            con.commit()
            return

        escribir_json(lote_dir / "lote.json", {"nombre": nombre, "episodios": [e for _, e in episodios]})
        escribir_json(lote_dir / "catalogo.json", _catalogo(con))
        escribir_json(lote_dir / "voces.json", _voces(con))
        externo_id = ejecutor.enviar(lote_dir, etapas)
        if cfg.ejecutor != "local":
            shutil.rmtree(lote_dir / "audio", ignore_errors=True)  # ya está en el cluster
        ids = [i for i, _ in episodios]
        for etapa in etapas:
            con.execute(
                """insert into trabajos (episodio_id, tipo, estado, lote, externo_id, intentos)
                   select unnest(%s::bigint[]), %s, 'enviado', %s, %s, 1
                   on conflict (episodio_id, tipo) do update set estado = 'enviado', lote = excluded.lote,
                     externo_id = excluded.externo_id, intentos = trabajos.intentos + 1, error = null, actualizado_en = now()""",
                (ids, etapa, nombre, externo_id),
            )
        con.commit()
    log(f"Lote {nombre} enviado ({externo_id}): {len(episodios)} episodios, etapas {etapas}")


def reanalizar(cfg: Config, youtube_ids: list[str]) -> None:
    """Vuelve a analizar episodios ya transcritos (tras cambiar el prompt o el modelo)."""
    with conexion(cfg.bd_url) as con:
        n = con.execute(
            """update trabajos t set estado = 'pendiente', intentos = 0, error = null, actualizado_en = now()
               from episodios e where e.id = t.episodio_id and t.tipo = 'analisis' and t.estado <> 'enviado'
                 and e.youtube_id = any(%s)
                 and exists (select 1 from transcripciones x where x.episodio_id = e.id)""",
            (youtube_ids,)).rowcount
        con.commit()
    log(f"{n} análisis marcados para repetir")
    if n:
        enviar(cfg, solo_analisis=youtube_ids)


def _fallo(con, episodio_id: int, tipo: str, error: str) -> None:
    con.execute(
        """update trabajos set estado = case when intentos + 1 >= %s then 'error' else 'pendiente' end,
           intentos = intentos + 1, error = %s, actualizado_en = now() where episodio_id = %s and tipo = %s""",
        (MAX_INTENTOS, error[:2000], episodio_id, tipo),
    )


# ------------------------------------------------------------------ recoger

def recoger(cfg: Config) -> None:
    ejecutor = crear(cfg)
    with conexion(cfg.bd_url) as con:
        lotes = con.execute(
            "select distinct lote, externo_id from trabajos where estado = 'enviado' and lote is not null").fetchall()
        for fila in lotes:
            lote_dir = cfg.datos / "lotes" / fila["lote"]
            estado = ejecutor.estado(fila["externo_id"], lote_dir)
            if estado == CORRIENDO:
                log(f"Lote {fila['lote']}: sigue en marcha")
                continue
            ejecutor.traer(lote_dir)
            salida = lote_dir / "salida"
            trabajos = con.execute(
                """select t.episodio_id, t.tipo, e.youtube_id, e.publicado_en from trabajos t
                   join episodios e on e.id = t.episodio_id where t.lote = %s and t.estado = 'enviado'
                   order by t.tipo desc""", (fila["lote"],)).fetchall()  # transcripción antes que análisis
            for t in trabajos:
                carpeta = "transcripciones" if t["tipo"] == "transcripcion" else "analisis"
                ruta = salida / carpeta / f"{t['youtube_id']}.json"
                if not ruta.exists() and t["tipo"] == "analisis" and not (
                        salida / "transcripciones" / f"{t['youtube_id']}.json").exists():
                    # Sin transcripción no se pudo analizar: no cuenta como intento.
                    con.execute("""update trabajos set estado = 'pendiente', actualizado_en = now()
                                   where episodio_id = %s and tipo = 'analisis'""", (t["episodio_id"],))
                    continue
                if not ruta.exists():
                    err = salida / "errores" / f"{t['youtube_id']}-{t['tipo']}.txt"
                    motivo = err.read_text()[-2000:] if err.exists() else f"sin resultado (lote {estado})"
                    _fallo(con, t["episodio_id"], t["tipo"], motivo)
                    continue
                datos = leer_json(ruta)
                if t["tipo"] == "transcripcion":
                    guardar_transcripcion(con, t["episodio_id"], datos)
                else:
                    guardar_analisis(con, t["episodio_id"], datos)
                con.execute(
                    "update trabajos set estado = 'hecho', error = null, actualizado_en = now() where episodio_id = %s and tipo = %s",
                    (t["episodio_id"], t["tipo"]))
                con.commit()
            con.commit()
            ejecutor.limpiar(lote_dir)
            shutil.rmtree(lote_dir / "audio", ignore_errors=True)
            log(f"Lote {fila['lote']} recogido ({estado})")


def _fragmento(h: dict) -> tuple[float | None, float | None]:
    """El fragmento que se escucha para revisar la voz. Las transcripciones anteriores al
    2026-12-28 traen la huella media y varios clips: se escucha el más largo."""
    if h.get("clips"):
        h = max(h["clips"], key=lambda c: c["fin"] - c["inicio"])
    return h.get("inicio"), h.get("fin")


def guardar_transcripcion(con, episodio_id: int, datos: dict) -> None:
    con.execute(
        """insert into transcripciones (episodio_id, datos) values (%s, %s)
           on conflict (episodio_id) do update set datos = excluded.datos, analisis = null, creado_en = now()""",
        (episodio_id, Json(datos)),
    )
    # Otra diarización puede repartir las etiquetas de otra forma: las huellas se rehacen
    # y solo se conserva lo revisado a mano, llevado a la nueva voz que más se parezca.
    manuales = con.execute(
        """select persona_id, estado, huella::text as huella from huellas
           where episodio_id = %s and origen = 'manual' and huella is not null""", (episodio_id,)).fetchall()
    con.execute("delete from huellas where episodio_id = %s", (episodio_id,))
    for etiqueta, h in datos["hablantes"].items():
        inicio, fin = _fragmento(h)
        con.execute(
            """insert into huellas (episodio_id, etiqueta, inicio, fin, huella, segundos)
               values (%s, %s, %s, %s, %s::extensions.vector, %s)""",
            (episodio_id, etiqueta, inicio, fin, vector(h.get("huella")), h["segundos"]))
    nuevas = {e: h["huella"] for e, h in datos["hablantes"].items() if h.get("huella")}
    for m in manuales:
        etiqueta, sim = mas_parecido(json.loads(m["huella"]), nuevas)
        if etiqueta and sim >= 0.7:
            con.execute(
                """update huellas set persona_id = %s, origen = 'manual', confianza = 1, estado = %s
                   where episodio_id = %s and etiqueta = %s""", (m["persona_id"], m["estado"], episodio_id, etiqueta))
            del nuevas[etiqueta]
    # Si había análisis de una transcripción anterior, ya no vale.
    con.execute(
        """insert into trabajos (episodio_id, tipo) values (%s, 'analisis')
           on conflict (episodio_id, tipo) do update set estado = case when trabajos.estado = 'enviado'
             then 'enviado' else 'pendiente' end""",
        (episodio_id,),
    )


def _persona(con, nombre: str) -> int:
    return con.execute(
        """insert into personas (nombre) values (%s) on conflict (nombre) do update set nombre = excluded.nombre
           returning id""", (nombre,)).fetchone()["id"]


VACIOS = {"", "ninguno", "ninguna", "no aplica", "n/a", "?", "desconocido"}


def _obra(con, tipo: str, titulo: str, autor: str | None, url: str | None) -> int:
    tipo = tipo if tipo in ("libro", "articulo", "podcast", "video", "pelicula", "serie", "informe") else "otro"
    if autor and autor.strip().lower() in VACIOS:  # relleno del modelo, no un autor
        autor = None
    if url:
        return con.execute(
            """insert into obras (tipo, titulo, autor, url) values (%s, %s, %s, %s)
               on conflict (url) do update set url = excluded.url returning id""",
            (tipo, titulo or url, autor or None, url)).fetchone()["id"]
    fila = con.execute("select id from obras where url is null and tipo = %s and lower(titulo) = lower(%s)",
                       (tipo, titulo)).fetchone()
    if fila:
        return fila["id"]
    return con.execute("insert into obras (tipo, titulo, autor) values (%s, %s, %s) returning id",
                       (tipo, titulo, autor or None)).fetchone()["id"]


def guardar_analisis(con, episodio_id: int, datos: dict) -> None:
    con.execute("update transcripciones set analisis = %s where episodio_id = %s", (Json(datos), episodio_id))

    for etiqueta, h in datos["hablantes"].items():
        persona = _persona(con, h["nombre"]) if h["nombre"] else None
        # Se confirma solo si la voz y el contexto coinciden con buena similitud.
        estado = "confirmada" if h["origen"] == "voz" and h["acuerdo"] and h["confianza"] >= 0.75 else "dudosa"
        con.execute(
            """update huellas set persona_id = %s, origen = %s, confianza = %s, estado = %s
               where episodio_id = %s and etiqueta = %s and origen is distinct from 'manual'""",
            (persona, h["origen"], h["confianza"], estado, episodio_id, etiqueta),
        )

    # Se rehacen las dudosas; las confirmadas o descartadas a mano se respetan.
    revisadas = con.execute(
        "select tipo, segundo from referencias where episodio_id = %s and estado <> 'dudosa'", (episodio_id,)).fetchall()
    con.execute("delete from referencias where episodio_id = %s and estado = 'dudosa'", (episodio_id,))
    for r in datos["referencias"]:
        if any(v["tipo"] == r["tipo"] and abs(v["segundo"] - r["segundo"]) <= 60 for v in revisadas):
            continue
        episodio_citado = obra = None
        detalle = {k: r.get(k) for k in ("obra_tipo", "titulo", "autor", "ventana", "coincidencia_cita", "minuto")}
        if r["tipo"] in ("episodio", "promesa"):
            e = r.get("episodio") or {}
            detalle["emparejado"] = e
            if e.get("youtube_id"):
                fila = con.execute("select id from episodios where youtube_id = %s", (e["youtube_id"],)).fetchone()
                episodio_citado = fila["id"] if fila else None
        elif r.get("enlace"):
            detalle["enlace"] = r["enlace"]
            obra = _obra(con, r.get("obra_tipo") or "otro", r.get("titulo") or "", r.get("autor"), r["enlace"])
        con.execute(
            """insert into referencias (episodio_id, segundo, tipo, episodio_citado_id, obra_id, cita, descripcion,
               detalle, confianza) values (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (episodio_id, max(0, int(r["segundo"])), r["tipo"], episodio_citado, obra, r["cita"], r.get("descripcion"),
             Json(detalle), min(max(float(r.get("confianza") or 0), 0), 1)),
        )
