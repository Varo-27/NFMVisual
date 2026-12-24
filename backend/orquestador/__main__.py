"""Uso:  python -m backend.orquestador {ciclo|sincronizar|enviar|recoger|resolver}
        python -m backend.orquestador reanalizar YOUTUBE_ID [YOUTUBE_ID...]
        python -m backend.orquestador voces YOUTUBE_ID [SPEAKER_XX NOMBRE|-]
        python -m backend.orquestador clip CLIP_ID bien|descartar|NOMBRE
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

from backend.pipeline.comun import leer_json, escribir_json, log

from . import config, pasos, podcast, resolver, voces


def ciclo(cfg: config.Config) -> None:
    cfg.datos.mkdir(parents=True, exist_ok=True)
    with open(cfg.datos / "ciclo.lock", "w") as cerrojo:
        try:
            fcntl.flock(cerrojo, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("Ya hay un ciclo en marcha")
            return
        estado_ruta = cfg.datos / "estado.json"
        estado = leer_json(estado_ruta) if estado_ruta.exists() else {}
        for nombre, paso in (("recoger", pasos.recoger), ("sincronizar", pasos.sincronizar),
                             ("enviar", pasos.enviar), ("resolver", resolver.resolver)):
            if nombre == "sincronizar" and time.time() - estado.get("sincronizado", 0) < 12 * 3600 \
                    and not estado.get("metadatos_pendientes", True):
                continue
            try:
                paso(cfg)
                if nombre == "sincronizar":
                    estado["sincronizado"] = time.time()
            except Exception as e:  # un paso roto no impide los demás
                log(f"{nombre} falló: {type(e).__name__}: {e}")
        estado["metadatos_pendientes"] = _metadatos_pendientes(cfg)
        escribir_json(estado_ruta, estado)


def _metadatos_pendientes(cfg: config.Config) -> bool:
    from .bd import conexion
    with conexion(cfg.bd_url) as con:
        return con.execute("select exists (select 1 from episodios where publicado_en is null) as p").fetchone()["p"]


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
    orden = sys.argv[1] if len(sys.argv) > 1 else "ciclo"
    if orden == "episodios":
        episodios(Path(sys.argv[2]) if len(sys.argv) > 2 else config.RAIZ / "datos" / "episodios.json")
        return
    cfg = config.cargar()
    if orden == "reanalizar":
        if len(sys.argv) < 3:
            raise SystemExit(__doc__)
        pasos.reanalizar(cfg, sys.argv[2:])
        return
    if orden == "voces" and len(sys.argv) == 3:
        voces.listar(cfg, sys.argv[2])
        return
    if orden == "voces" and len(sys.argv) == 5:
        voces.asignar(cfg, *sys.argv[2:5])
        return
    if orden == "clip" and len(sys.argv) == 4 and sys.argv[2].isdigit():
        voces.clip(cfg, int(sys.argv[2]), sys.argv[3])
        return
    pasos_sueltos = {"sincronizar": pasos.sincronizar, "enviar": pasos.enviar,
                     "recoger": pasos.recoger, "resolver": resolver.resolver, "ciclo": ciclo}
    if orden not in pasos_sueltos:
        raise SystemExit(__doc__)
    pasos_sueltos[orden](cfg)


if __name__ == "__main__":
    main()
