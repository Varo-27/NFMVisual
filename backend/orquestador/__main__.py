"""Uso:  python -m backend.orquestador {ciclo|sincronizar|enviar|recoger|resolver}
        python -m backend.orquestador reanalizar YOUTUBE_ID [YOUTUBE_ID...]
        python -m backend.orquestador voces YOUTUBE_ID [SPEAKER_XX NOMBRE|-]
        python -m backend.orquestador episodios [RUTA]

`episodios` guarda la lista completa del feed RSS del podcast (título, fecha y
duración) en datos/episodios.json o en RUTA. No necesita base de datos.

`ciclo` es lo que lanza el temporizador: recoge, sincroniza (como mucho una vez
cada 12 h), envía y resuelve. Un cerrojo impide que se solapen dos ciclos.
"""

from __future__ import annotations

import fcntl
import json
import sys
import time
from pathlib import Path

from backend.pipeline.comun import log

from . import config, pasos, podcast, resolver, voces
from .bd import conexion

CADA_S = 12 * 3600


def _sincronizar_si_toca(cfg: config.Config) -> None:
    marca = cfg.datos / "sincronizado"
    with conexion(cfg.bd_url) as con:
        faltan = con.execute("select exists (select 1 from episodios where publicado_en is null) as faltan").fetchone()["faltan"]
    if faltan or not marca.exists() or time.time() - marca.stat().st_mtime > CADA_S:
        pasos.sincronizar(cfg)
        marca.touch()


def ciclo(cfg: config.Config) -> None:
    cfg.datos.mkdir(parents=True, exist_ok=True)
    with open(cfg.datos / "ciclo.lock", "w") as cerrojo:
        try:
            fcntl.flock(cerrojo, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("Ya hay un ciclo en marcha")
            return
        for nombre, paso in {**PASOS, "sincronizar": _sincronizar_si_toca}.items():
            try:
                paso(cfg)
            except Exception as e:  # un paso roto no impide los demás
                log(f"{nombre} falló: {type(e).__name__}: {e}")


# En el orden en que los da `ciclo`.
PASOS = {"recoger": pasos.recoger, "sincronizar": pasos.sincronizar, "enviar": pasos.enviar, "resolver": resolver.resolver}


def episodios(ruta: Path) -> None:
    lista = podcast.episodios()
    # Un episodio por línea: se lee bien y los cambios salen claros en git.
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text("[\n" + ",\n".join(json.dumps(e, ensure_ascii=False) for e in lista) + "\n]\n",
                    encoding="utf-8")
    resumen = podcast.revisar(lista)
    log(f"{resumen['total']} episodios en {ruta} ({resumen['por_tipo']}): "
        f"{resumen['con_fecha']} con fecha, {resumen['con_duracion']} con duración")
    for clave in ("sin_numero", "numeros_que_faltan", "numeros_repetidos"):
        if resumen[clave]:
            log(f"  {clave}: {resumen[clave]}")


def main() -> None:
    match sys.argv[1:] or ["ciclo"]:
        case ["episodios"]:
            episodios(config.RAIZ / "datos" / "episodios.json")
        case ["episodios", ruta]:
            episodios(Path(ruta))
        case ["reanalizar", _, *_]:
            pasos.reanalizar(config.cargar(), sys.argv[2:])
        case ["voces", youtube_id]:
            voces.listar(config.cargar(), youtube_id)
        case ["voces", youtube_id, etiqueta, nombre]:
            voces.asignar(config.cargar(), youtube_id, etiqueta, nombre)
        case ["ciclo"]:
            ciclo(config.cargar())
        case [paso] if paso in PASOS:
            PASOS[paso](config.cargar())
        case _:
            raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
