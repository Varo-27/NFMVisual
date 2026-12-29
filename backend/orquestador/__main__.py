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
from .bd import connect

SYNC_INTERVAL_SECONDS = 12 * 3600


def _sync_if_due(settings: config.Settings) -> None:
    marker_path = settings.data_dir / "sincronizado"
    with connect(settings.database_url) as connection:
        has_missing_metadata = connection.execute(
            "select exists (select 1 from episodios where publicado_en is null) as faltan"
        ).fetchone()["faltan"]
    if (
        has_missing_metadata
        or not marker_path.exists()
        or time.time() - marker_path.stat().st_mtime > SYNC_INTERVAL_SECONDS
    ):
        pasos.sync_episodes(settings)
        marker_path.touch()


def run_cycle(settings: config.Settings) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with open(settings.data_dir / "ciclo.lock", "w") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("Ya hay un ciclo en marcha")
            return
        for step_name, run_step in {**STEPS, "sincronizar": _sync_if_due}.items():
            try:
                run_step(settings)
            except Exception as error:  # un paso roto no impide los demás
                log(f"{step_name} falló: {type(error).__name__}: {error}")


# En el orden en que los da `ciclo`.
STEPS = {
    "recoger": pasos.collect_finished_batches,
    "sincronizar": pasos.sync_episodes,
    "enviar": pasos.submit_batch,
    "resolver": resolver.resolve_works,
}


def save_episode_list(path: Path) -> None:
    episodes = podcast.fetch_episodes()
    # Un episodio por línea: se lee bien y los cambios salen claros en git.
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[\n" + ",\n".join(json.dumps(episode, ensure_ascii=False) for episode in episodes) + "\n]\n",
                    encoding="utf-8")
    summary = podcast.summarize_episodes(episodes)
    log(f"{summary['total']} episodios en {path} ({summary['por_tipo']}): "
        f"{summary['con_fecha']} con fecha, {summary['con_duracion']} con duración")
    for key in ("sin_numero", "numeros_que_faltan", "numeros_repetidos"):
        if summary[key]:
            log(f"  {key}: {summary[key]}")


def main() -> None:
    match sys.argv[1:] or ["ciclo"]:
        case ["episodios"]:
            save_episode_list(config.PROJECT_ROOT / "datos" / "episodios.json")
        case ["episodios", path]:
            save_episode_list(Path(path))
        case ["reanalizar", _, *_]:
            pasos.reanalyze_episodes(config.load_settings(), sys.argv[2:])
        case ["voces", youtube_id]:
            voces.list_voices(config.load_settings(), youtube_id)
        case ["voces", youtube_id, label, name]:
            voces.assign_voice(config.load_settings(), youtube_id, label, name)
        case ["ciclo"]:
            run_cycle(config.load_settings())
        case [step_name] if step_name in STEPS:
            STEPS[step_name](config.load_settings())
        case _:
            raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
