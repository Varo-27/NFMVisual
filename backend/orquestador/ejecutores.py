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

from .config import PROJECT_ROOT, Settings

RUNNING, FINISHED, FAILED = "corriendo", "terminado", "fallido"
STAGE_MODULES = {"transcripcion": "transcribir", "analisis": "analizar"}  # módulo de backend.pipeline de cada etapa


class LocalExecutor:
    """Lanza backend/pipeline/lote.sh en segundo plano; el id es el PID."""

    def is_free(self, submitted_ids: list[str]) -> bool:
        return not any(self._is_alive(process_id) for process_id in submitted_ids)

    def submit(self, batch_dir: Path, stages: list[str]) -> str:
        with open(batch_dir / "lote.log", "ab") as log_file:
            process = subprocess.Popen(
                [
                    str(PROJECT_ROOT / "backend/pipeline/lote.sh"),
                    str(batch_dir),
                    *(STAGE_MODULES[stage] for stage in stages),
                ],
                cwd=PROJECT_ROOT,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        return str(process.pid)

    def get_state(self, external_id: str, batch_dir: Path) -> str:
        exit_code_path = batch_dir / "salida" / "terminado"
        if exit_code_path.exists():
            return FINISHED if exit_code_path.read_text().strip() == "0" else FAILED
        return RUNNING if self._is_alive(external_id) else FAILED

    def fetch_results(self, batch_dir: Path) -> None:
        pass  # ya está aquí

    def clean_up(self, batch_dir: Path) -> None:
        shutil.rmtree(batch_dir / "audio", ignore_errors=True)

    @staticmethod
    def _is_alive(pid: str) -> bool:
        try:
            os.kill(int(pid), 0)
            return True
        except (OSError, ValueError):
            return False


class CesgaExecutor:
    """Copia el lote a $LUSTRE, lanza los jobs con sbatch y los consulta con sacct.

    Límites de la partición viz: 2 jobs entre activos y en cola, 1 GPU a la vez.
    Un lote usa dos jobs encadenados (transcripción y análisis), así que va uno
    cada vez.
    """

    # Lo que se puede cambiar en .env y necesitan los jobs.
    FORWARDED_VARIABLES = ("NFM_WHISPER", "NFM_LLM", "NFM_LLM_CONTEXTO", "NFM_EMBEDDINGS")

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # -- utilidades
    def _run_ssh(self, command: str, check: bool = True) -> str:
        result = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", self.settings.cesga_host, f"bash -c {shlex.quote(command)}"],
            capture_output=True, text=True, timeout=300,
        )
        if check and result.returncode != 0:
            raise RuntimeError(f"ssh falló ({result.returncode}): {result.stderr.strip()[:500]}")
        return result.stdout.strip()

    def _run_rsync(self, source: str, destination: str, *extra_options: str) -> None:
        subprocess.run(["rsync", "-a", "--partial", *extra_options, "-e", "ssh -o BatchMode=yes", source, destination],
                       check=True, timeout=3600)

    @cached_property
    def _remote_dirs(self) -> tuple[str, str]:
        """Las carpetas remotas del entorno (con el código) y de los lotes."""
        store, lustre = self._run_ssh('echo "$STORE|$LUSTRE"').split("|")
        return self.settings.cesga_dir or f"{store}/nfm", f"{lustre}/nfm/lotes"

    def _remote_batch_dir(self, batch_dir: Path) -> str:
        return f"{self._remote_dirs[1]}/{batch_dir.name}"

    # -- interfaz
    def is_free(self, submitted_ids: list[str]) -> bool:
        return not self._run_ssh("squeue -h -u $USER -p viz")

    def submit(self, batch_dir: Path, stages: list[str]) -> str:
        remote_root, remote_batch_dir, host = (
            self._remote_dirs[0],
            self._remote_batch_dir(batch_dir),
            self.settings.cesga_host,
        )
        self._run_ssh(f"mkdir -p {remote_batch_dir}/salida {remote_root}/codigo")
        # El código va con cada lote: así el cluster siempre corre la misma versión.
        # Solo lo que corre en el cluster (cesga/ y pipeline/), nada de datos ni audios.
        self._run_rsync(
            f"{PROJECT_ROOT}/backend/",
            f"{host}:{remote_root}/codigo/backend/",
            "--delete",
            "--delete-excluded",
            "--exclude",
            "__pycache__/",
            "--include",
            "/cesga/***",
            "--include",
            "/pipeline/***",
            "--exclude",
            "*",
        )
        # En un lote solo de análisis, las transcripciones van en salida/transcripciones.
        self._run_rsync(
            f"{batch_dir}/", f"{host}:{remote_batch_dir}/", "--exclude", "salida/analisis/", "--exclude", "*.log"
        )
        shutil.rmtree(batch_dir / "audio", ignore_errors=True)  # ya está en el cluster
        job_variables = {
            "BATCH_DIR": remote_batch_dir,
            "NFM_DIR": remote_root,
            **{name: os.environ[name] for name in self.FORWARDED_VARIABLES if os.environ.get(name)},
        }
        export_option = ",".join(["ALL", *(f"{name}={value}" for name, value in job_variables.items())])
        job_ids: list[str] = []
        for stage in stages:
            module = STAGE_MODULES[stage]
            # afterany: también se analiza lo que dio tiempo a transcribir si el primero se quedó corto.
            dependency_option = f"--dependency=afterany:{job_ids[-1]} " if job_ids else ""
            job_ids.append(
                self._run_ssh(
                    f"sbatch --parsable -J nfm-{module} --chdir={remote_root}/codigo --export={export_option} {dependency_option}"
                    f"-o {remote_batch_dir}/salida/{module}-%j.log {remote_root}/codigo/backend/cesga/job.sbatch {module}"
                ).split(";")[0]
            )
        return ",".join(job_ids)

    def get_state(self, external_id: str, batch_dir: Path) -> str:
        output = self._run_ssh(f"sacct -n -P -X -j {external_id} -o State")
        states = [line.split()[0] for line in output.splitlines() if line.strip()]
        if not states or any(
            state in ("PENDING", "RUNNING", "REQUEUED", "CONFIGURING", "COMPLETING") for state in states
        ):
            return RUNNING
        return FINISHED if all(state == "COMPLETED" for state in states) else FAILED

    def fetch_results(self, batch_dir: Path) -> None:
        (batch_dir / "salida").mkdir(parents=True, exist_ok=True)
        self._run_rsync(
            f"{self.settings.cesga_host}:{self._remote_batch_dir(batch_dir)}/salida/", f"{batch_dir}/salida/"
        )

    def clean_up(self, batch_dir: Path) -> None:
        self._run_ssh(f"rm -rf {self._remote_batch_dir(batch_dir)}", check=False)


def create_executor(settings: Settings) -> LocalExecutor | CesgaExecutor:
    return {"local": LocalExecutor, "cesga": lambda: CesgaExecutor(settings)}[settings.executor_name]()
