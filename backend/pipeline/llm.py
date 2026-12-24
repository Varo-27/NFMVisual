"""Cliente mínimo de Ollama, y arranque del servidor dentro de un job.

En el CESGA cada job arranca su propio `ollama serve` en un puerto libre de
127.0.0.1 (NFM_OLLAMA_ARRANCAR=1). En local se usa el servicio que ya corre.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time

import requests

from .comun import log


def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Ollama:
    def __init__(self, modelo: str, contexto: int = 16384, arrancar: bool | None = None) -> None:
        self.modelo = modelo
        self.contexto = contexto
        self.proceso: subprocess.Popen | None = None
        self.tokens = {"entrada": 0, "salida": 0, "llamadas": 0}
        if arrancar is None:
            arrancar = os.environ.get("NFM_OLLAMA_ARRANCAR") == "1"
        if arrancar:
            self.url = f"http://127.0.0.1:{_puerto_libre()}"
            self._arrancar()
        else:
            self.url = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
        self._comprobar_modelo()

    def _arrancar(self) -> None:
        binario = os.environ.get("NFM_OLLAMA_BIN") or shutil.which("ollama")
        if not binario:
            raise RuntimeError("No encuentro el binario de ollama (NFM_OLLAMA_BIN)")
        env = dict(os.environ)
        env["OLLAMA_HOST"] = self.url.removeprefix("http://")
        env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
        env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
        env.setdefault("OLLAMA_NUM_PARALLEL", "1")
        log(f"Arrancando ollama en {self.url}")
        self.proceso = subprocess.Popen(
            [binario, "serve"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT
        )
        for _ in range(120):
            try:
                requests.get(f"{self.url}/api/version", timeout=2).raise_for_status()
                return
            except requests.RequestException:
                time.sleep(1)
        raise RuntimeError("ollama no arrancó en 2 minutos")

    def _comprobar_modelo(self) -> None:
        modelos = requests.get(f"{self.url}/api/tags", timeout=10).json().get("models", [])
        if not any(m["name"] == self.modelo or m["model"] == self.modelo for m in modelos):
            raise RuntimeError(f"El modelo {self.modelo} no está descargado en ollama")

    def cerrar(self) -> None:
        if self.proceso:
            self.proceso.terminate()
            self.proceso.wait(timeout=30)

    def chat(
        self,
        mensajes: list[dict],
        formato: dict | None = None,
        herramientas: list[dict] | None = None,
        temperatura: float = 0.1,
        max_tokens: int = 4096,
    ) -> dict:
        cuerpo: dict = {
            "model": self.modelo,
            "messages": mensajes,
            "stream": False,
            "keep_alive": "30m",
            "options": {
                "temperature": temperatura,
                "num_ctx": self.contexto,
                "num_predict": max_tokens,
            },
        }
        if self.modelo.startswith("qwen3"):
            cuerpo["think"] = False  # extracción: el razonamiento largo no compensa
        if formato is not None:
            cuerpo["format"] = formato
        if herramientas is not None:
            cuerpo["tools"] = herramientas
        r = requests.post(f"{self.url}/api/chat", json=cuerpo, timeout=900)
        r.raise_for_status()
        datos = r.json()
        self.tokens["entrada"] += datos.get("prompt_eval_count", 0)
        self.tokens["salida"] += datos.get("eval_count", 0)
        self.tokens["llamadas"] += 1
        if datos.get("done_reason") == "length":
            log("Aviso: respuesta cortada por longitud")
        return datos["message"]

    def embeber(self, textos: list[str], modelo: str, lote: int = 32) -> list[list[float]]:
        """Embeddings. Por defecto en CPU, para no echar a Qwen de una GPU de 12 GB;
        con NFM_EMBEDDINGS_GPU=1 (la T4 de 16 GB, donde caben los dos) van a la GPU."""
        if os.environ.get("NFM_EMBEDDINGS_GPU") == "1":
            opciones: dict = {}
        else:
            # Ollama cuenta todos los núcleos de la máquina, no los del job: con más
            # hilos que núcleos asignados va muchísimo más lento.
            opciones = {"num_gpu": 0, "num_thread": len(os.sched_getaffinity(0))}
        vectores: list[list[float]] = []
        for i in range(0, len(textos), lote):
            r = requests.post(
                f"{self.url}/api/embed",
                json={"model": modelo, "input": textos[i : i + lote], "keep_alive": "30m", "options": opciones},
                timeout=900,
            )
            r.raise_for_status()
            vectores.extend(r.json()["embeddings"])
        return vectores
