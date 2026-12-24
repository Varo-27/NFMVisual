"""Dónde corren los jobs: en este PC (local) o en el CESGA (Slurm por SSH).

Los dos reciben una carpeta de lote ya preparada y devuelven un identificador
externo; después se les pregunta el estado y se traen los resultados.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

from .config import RAIZ, Config

CORRIENDO, TERMINADO, FALLIDO = "corriendo", "terminado", "fallido"


class Local:
    """Lanza backend/pipeline/lote.sh en segundo plano; el id es el PID."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    def huecos(self, enviados: list[str]) -> int:
        return 0 if any(self._vivo(i) for i in enviados) else 1

    def enviar(self, lote_dir: Path, etapas: list[str]) -> str:
        log = open(lote_dir / "lote.log", "ab")
        env = dict(os.environ, NFM_LLM=self.cfg.llm, NFM_WHISPER=self.cfg.whisper)
        p = subprocess.Popen(
            [str(RAIZ / "backend/pipeline/lote.sh"), str(lote_dir), *etapas],
            cwd=RAIZ, stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True,
        )
        return str(p.pid)

    def estado(self, id_externo: str, lote_dir: Path) -> str:
        fin = lote_dir / "salida" / "terminado"
        if fin.exists():
            return TERMINADO if fin.read_text().strip() == "0" else FALLIDO
        return CORRIENDO if self._vivo(id_externo) else FALLIDO

    def traer(self, lote_dir: Path) -> None:
        pass  # ya está aquí

    def limpiar(self, lote_dir: Path) -> None:
        pass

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

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._rutas: dict[str, str] | None = None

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

    def rutas(self) -> dict[str, str]:
        if self._rutas is None:
            store, lustre, usuario = self._ssh('echo "$STORE|$LUSTRE|$USER"').split("|")
            base = self.cfg.cesga_dir or f"{store}/nfm"
            self._rutas = {"base": base, "lotes": f"{lustre}/nfm/lotes", "usuario": usuario}
        return self._rutas

    def _remoto(self, lote_dir: Path) -> str:
        return f"{self.rutas()['lotes']}/{lote_dir.name}"

    # -- interfaz
    def huecos(self, enviados: list[str]) -> int:
        usados = self._ssh(f"squeue -h -u {self.rutas()['usuario']} -p viz | wc -l")
        return 1 if int(usados or 0) == 0 else 0

    def enviar(self, lote_dir: Path, etapas: list[str]) -> str:
        r, remoto = self.rutas(), self._remoto(lote_dir)
        h = self.cfg.cesga_host
        self._ssh(f"mkdir -p {remoto}/salida {r['base']}/codigo")
        # El código va con cada lote: así el cluster siempre corre la misma versión.
        # Solo lo que corre en el cluster (cesga/ y pipeline/), nada de datos ni audios.
        self._rsync(f"{RAIZ}/backend/", f"{h}:{r['base']}/codigo/backend/", "--delete", "--delete-excluded",
                    "--exclude", "__pycache__/", "--include", "/cesga/***", "--include", "/pipeline/***",
                    "--exclude", "*")
        # En un lote solo de análisis, las transcripciones van en salida/transcripciones.
        self._rsync(f"{lote_dir}/", f"{h}:{remoto}/", "--exclude", "salida/analisis/", "--exclude", "*.log")
        comun = (f"--parsable --chdir={r['base']}/codigo "
                 f"--export=ALL,LOTE={remoto},NFM_DIR={r['base']},NFM_LLM={self.cfg.llm},NFM_WHISPER={self.cfg.whisper}")
        ids = []
        if "transcripcion" in etapas:
            ids.append(self._ssh(f"sbatch {comun} -o {remoto}/salida/transcribir-%j.log "
                                 f"{r['base']}/codigo/backend/cesga/transcribir.sbatch").split(";")[0])
        if "analisis" in etapas:
            dep = f"--dependency=afterany:{ids[0]} " if ids else ""
            ids.append(self._ssh(f"sbatch {comun} {dep}-o {remoto}/salida/analizar-%j.log "
                                 f"{r['base']}/codigo/backend/cesga/analizar.sbatch").split(";")[0])
        return ",".join(ids)

    def estado(self, id_externo: str, lote_dir: Path) -> str:
        salida = self._ssh(f"sacct -n -P -X -j {id_externo} -o State")
        estados = [s.split()[0] for s in salida.splitlines() if s.strip()]
        if not estados or any(s in ("PENDING", "RUNNING", "REQUEUED", "CONFIGURING", "COMPLETING") for s in estados):
            return CORRIENDO
        return TERMINADO if all(s == "COMPLETED" for s in estados) else FALLIDO

    def traer(self, lote_dir: Path) -> None:
        (lote_dir / "salida").mkdir(parents=True, exist_ok=True)
        self._rsync(f"{self.cfg.cesga_host}:{self._remoto(lote_dir)}/salida/", f"{lote_dir}/salida/")

    def limpiar(self, lote_dir: Path) -> None:
        self._ssh(f"rm -rf {self._remoto(lote_dir)}", comprobar=False)


def crear(cfg: Config):
    return {"local": Local, "cesga": Cesga}[cfg.ejecutor](cfg)
