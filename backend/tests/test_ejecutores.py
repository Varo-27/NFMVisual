from __future__ import annotations

import os
import re
import subprocess

import pytest

from backend.orquestador import config, ejecutores


@pytest.fixture
def settings(tmp_path):
    return config.Settings("url", "cesga", 2, 5, "host", "", None, tmp_path)


@pytest.fixture
def batch_dir(tmp_path):
    path = tmp_path / "L"
    (path / "audio").mkdir(parents=True)
    return path


@pytest.fixture
def commands(monkeypatch):
    """Every ssh and rsync command, answered like the cluster would."""
    seen: list[list[str]] = []
    outputs = {"$STORE|": "/store|/lustre", "sbatch": "123;viz", "squeue": "", "sacct": "COMPLETED\nCOMPLETED"}

    def run(command, **_):
        seen.append(command)
        return subprocess.CompletedProcess(command, 0, next((o for k, o in outputs.items() if k in command[-1]), ""), "")

    monkeypatch.setattr(subprocess, "run", run)
    run.outputs = outputs
    seen_and_outputs = (seen, outputs)
    return seen_and_outputs


def test_cluster_submission_chains_both_jobs(monkeypatch, settings, batch_dir, commands):
    seen, _ = commands
    monkeypatch.setenv("NFM_LLM", "qwen3:8b")
    assert ejecutores.create_executor(settings).submit(batch_dir, ["transcripcion", "analisis"]) == "123,123"
    first, second = [c[-1] for c in seen if "sbatch" in c[-1]]
    assert "-J nfm-transcribir --chdir=/store/nfm/codigo" in first
    assert first.endswith("/store/nfm/codigo/backend/cesga/job.sbatch transcribir'")
    assert "--dependency=afterany:123 " in second and "--dependency" not in first
    assert "NFM_DIR=/store/nfm,NFM_LLM=qwen3:8b" in first
    assert not (batch_dir / "audio").exists()


def test_every_variable_the_job_needs_is_exported(settings, batch_dir, commands):
    seen, _ = commands
    ejecutores.create_executor(settings).submit(batch_dir, ["analisis"])
    exported = dict(pair.split("=") for pair in re.search(r"--export=ALL,(\S+)", seen[-1][-1])[1].split(","))
    script = (config.PROJECT_ROOT / "backend/cesga/job.sbatch").read_text()
    code = "\n".join(line.split(" #")[0] for line in script.splitlines() if not line.startswith("#"))
    used = set(re.findall(r"\$\{?([A-Z_]+)", code))
    assert used - {"TMPDIR", "PATH"} == set(exported) == {re.search(r'"\$([A-Z_]+)" --hasta', code)[1], "NFM_DIR"}
    assert "/lustre/nfm/lotes/L" in exported.values()


@pytest.mark.parametrize(("states", "expected"), [
    ("COMPLETED\nRUNNING", "corriendo"), ("", "corriendo"), ("COMPLETED\nCOMPLETED", "terminado"), ("CANCELLED by 1", "fallido")])
def test_cluster_state(settings, batch_dir, commands, states, expected):
    commands[1]["sacct"] = states
    assert ejecutores.create_executor(settings).get_state("1,2", batch_dir) == expected


def test_cluster_is_free_without_queued_jobs(settings, batch_dir, commands):
    executor = ejecutores.create_executor(settings)
    assert executor.is_free([])
    commands[1]["squeue"] = "123 viz"
    assert not executor.is_free([])
    executor.fetch_results(batch_dir)
    executor.clean_up(batch_dir)
    assert commands[0][-2][-2:] == ["host:/lustre/nfm/lotes/L/salida/", f"{batch_dir}/salida/"]
    assert "rm -rf /lustre/nfm/lotes/L" in commands[0][-1][-1]


def test_failed_ssh_is_reported(monkeypatch, settings):
    monkeypatch.setattr(subprocess, "run", lambda c, **_: subprocess.CompletedProcess(c, 255, "", "sin red"))
    with pytest.raises(RuntimeError, match=r"ssh falló \(255\): sin red"):
        ejecutores.create_executor(settings).is_free([])


def test_local_executor(monkeypatch, tmp_path, batch_dir):
    launched = {}

    class FakeProcess:
        pid = os.getpid()

        def __init__(self, command, **options) -> None:
            launched["command"] = command

    monkeypatch.setattr(subprocess, "Popen", FakeProcess)
    executor = ejecutores.create_executor(config.Settings("url", "local", 2, 5, "", "", None, tmp_path))
    pid = executor.submit(batch_dir, ["transcripcion", "analisis"])
    assert launched["command"][1:] == [str(batch_dir), "transcribir", "analizar"]
    assert executor.get_state(pid, batch_dir) == "corriendo"
    assert not executor.is_free([pid])
    assert executor.is_free(["no-es-un-pid"])
    assert executor.get_state("no-es-un-pid", batch_dir) == "fallido"
    (batch_dir / "salida").mkdir()
    for code, state in (("0\n", "terminado"), ("1\n", "fallido")):
        (batch_dir / "salida" / "terminado").write_text(code)
        assert executor.get_state(pid, batch_dir) == state
    executor.fetch_results(batch_dir)
    executor.clean_up(batch_dir)
    assert not (batch_dir / "audio").exists()


def test_local_script_runs_each_job_and_leaves_its_exit_code(tmp_path):
    """Runs the real lote.sh in a copy of the tree, with a stand-in for Python and Ollama."""
    script = tmp_path / "backend/pipeline/lote.sh"
    script.parent.mkdir(parents=True)
    script.write_text((config.PROJECT_ROOT / "backend/pipeline/lote.sh").read_text())
    for path, body in {".venv/bin/python": 'echo "$@"; [ "$2" != backend.pipeline.analizar ] || exit 3', "bin/ollama": "exit 1"}.items():
        (tmp_path / path).parent.mkdir(parents=True)
        (tmp_path / path).write_text(f"#!/bin/bash\n{body}\n")
        (tmp_path / path).chmod(0o755)
    batch = tmp_path / "L"
    batch.mkdir()
    subprocess.run(["bash", script, batch, "transcribir", "analizar"], check=True,
                   env={"PATH": f"{tmp_path}/bin:/usr/bin:/bin"})
    assert (batch / "salida/transcribir.log").read_text() == f"-m backend.pipeline.transcribir {batch}\n"
    assert (batch / "salida/terminado").read_text() == "3\n"
