"""Dónde corren los jobs: en este PC (local) o en el CESGA (Slurm por SSH).

Los dos reciben una carpeta de lote ya preparada y devuelven un identificador
externo; después se les pregunta el estado y se traen los resultados.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from functools import cached_property
from pathlib import Path

from .config import RAIZ, Config

CORRIENDO, TERMINADO, FALLIDO = "corriendo", "terminado", "fallido"
JOBS = {"transcripcion": "transcribir", "analisis": "analizar"}  # módulo de backend.pipeline de cada etapa


class Local:
    """Lanza backend/pipeline/lote.sh en segundo plano; el id es el PID."""

    def libre(self, enviados: list[str]) -> bool:
        return not any(self._vivo(i) for i in enviados)

    def enviar(self, lote_dir: Path, etapas: list[str]) -> str:
        with open(lote_dir / "lote.log", "ab") as registro:
            p = subprocess.Popen(
                [str(RAIZ / "backend/pipeline/lote.sh"), str(lote_dir), *(JOBS[e] for e in etapas)],
                cwd=RAIZ, stdout=registro, stderr=subprocess.STDOUT, start_new_session=True,
            )
        return str(p.pid)

    def estado(self, externo_id: str, lote_dir: Path) -> str:
        fin = lote_dir / "salida" / "terminado"
        if fin.exists():
            return TERMINADO if fin.read_text().strip() == "0" else FALLIDO
        return CORRIENDO if self._vivo(externo_id) else FALLIDO

    def traer(self, lote_dir: Path) -> None:
        pass  # ya está aquí

    def limpiar(self, lote_dir: Path) -> None:
        shutil.rmtree(lote_dir / "audio", ignore_errors=True)

    @staticmethod
    def _vivo(pid: str) -> bool:
        try:
            os.kill(int(pid), 0)
            return True
        except (OSError, ValueError):
            return False


class Cesga:
    """Copia el lote a $LUSTRE, lanza los jobs con sbatch y los consulta con sacct.

    Límites de la partición viz: 2 jobs entre activos y en cola, 1 GPU a la vez.
    Un lote usa dos jobs encadenados (transcripción y análisis), así que va uno
    cada vez.
    """

    # Lo que se puede cambiar en .env y necesitan los jobs.
    VARIABLES = ("NFM_WHISPER", "NFM_LLM", "NFM_LLM_CONTEXTO", "NFM_EMBEDDINGS")

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    # -- utilidades
    def _ssh(self, orden: str, comprobar: bool = True) -> str:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", self.cfg.cesga_host, f"bash -c {shlex.quote(orden)}"],
            capture_output=True, text=True, timeout=300,
        )
        if comprobar and r.returncode != 0:
            raise RuntimeError(f"ssh falló ({r.returncode}): {r.stderr.strip()[:500]}")
        return r.stdout.strip()

    def _rsync(self, origen: str, destino: str, *extra: str) -> None:
        subprocess.run(["rsync", "-a", "--partial", *extra, "-e", "ssh -o BatchMode=yes", origen, destino],
                       check=True, timeout=3600)

    @cached_property
    def _rutas(self) -> tuple[str, str]:
        """Las carpetas remotas del entorno (con el código) y de los lotes."""
        store, lustre = self._ssh('echo "$STORE|$LUSTRE"').split("|")
        return self.cfg.cesga_dir or f"{store}/nfm", f"{lustre}/nfm/lotes"

    def _remoto(self, lote_dir: Path) -> str:
        return f"{self._rutas[1]}/{lote_dir.name}"

    # -- interfaz
    def libre(self, enviados: list[str]) -> bool:
        return not self._ssh("squeue -h -u $USER -p viz")

    def enviar(self, lote_dir: Path, etapas: list[str]) -> str:
        base, remoto, host = self._rutas[0], self._remoto(lote_dir), self.cfg.cesga_host
        self._ssh(f"mkdir -p {remoto}/salida {base}/codigo")
        # El código va con cada lote: así el cluster siempre corre la misma versión.
        # Solo lo que corre en el cluster (cesga/ y pipeline/), nada de datos ni audios.
        self._rsync(f"{RAIZ}/backend/", f"{host}:{base}/codigo/backend/", "--delete", "--delete-excluded",
                    "--exclude", "__pycache__/", "--include", "/cesga/***", "--include", "/pipeline/***",
                    "--exclude", "*")
        # En un lote solo de análisis, las transcripciones van en salida/transcripciones.
        self._rsync(f"{lote_dir}/", f"{host}:{remoto}/", "--exclude", "salida/analisis/", "--exclude", "*.log")
        shutil.rmtree(lote_dir / "audio", ignore_errors=True)  # ya está en el cluster
        variables = {"LOTE": remoto, "NFM_DIR": base, **{v: os.environ[v] for v in self.VARIABLES if os.environ.get(v)}}
        exportar = ",".join(["ALL", *(f"{k}={v}" for k, v in variables.items())])
        ids: list[str] = []
        for etapa in etapas:
            job = JOBS[etapa]
            # afterany: también se analiza lo que dio tiempo a transcribir si el primero se quedó corto.
            espera = f"--dependency=afterany:{ids[-1]} " if ids else ""
            ids.append(self._ssh(
                f"sbatch --parsable -J nfm-{job} --chdir={base}/codigo --export={exportar} {espera}"
                f"-o {remoto}/salida/{job}-%j.log {base}/codigo/backend/cesga/job.sbatch {job}").split(";")[0])
        return ",".join(ids)

    def estado(self, externo_id: str, lote_dir: Path) -> str:
        salida = self._ssh(f"sacct -n -P -X -j {externo_id} -o State")
        estados = [s.split()[0] for s in salida.splitlines() if s.strip()]
        if not estados or any(s in ("PENDING", "RUNNING", "REQUEUED", "CONFIGURING", "COMPLETING") for s in estados):
            return CORRIENDO
        return TERMINADO if all(s == "COMPLETED" for s in estados) else FALLIDO

    def traer(self, lote_dir: Path) -> None:
        (lote_dir / "salida").mkdir(parents=True, exist_ok=True)
        self._rsync(f"{self.cfg.cesga_host}:{self._remoto(lote_dir)}/salida/", f"{lote_dir}/salida/")

    def limpiar(self, lote_dir: Path) -> None:
        self._ssh(f"rm -rf {self._remoto(lote_dir)}", comprobar=False)


def crear(cfg: Config) -> Local | Cesga:
    return {"local": Local, "cesga": lambda: Cesga(cfg)}[cfg.ejecutor]()
