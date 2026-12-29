"""Cliente mínimo de Ollama, y arranque del servidor dentro de un job.

En el CESGA cada job arranca su propio `ollama serve` en un puerto libre de
127.0.0.1 (NFM_OLLAMA_ARRANCAR=1). En local se usa el servicio que ya corre.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time

import requests

from .comun import log

# Piezas de los esquemas JSON con que se fuerza la forma de las respuestas.
TEXTO = {"type": "string"}
NUMERO = {"type": "number"}


def uno_de(valores: list[str]) -> dict:
    return {"type": "string", "enum": valores}


def lista(elemento: dict) -> dict:
    return {"type": "array", "items": elemento}


def objeto(**campos: dict) -> dict:
    """Todos los campos son obligatorios, y el modelo los escribe en este orden."""
    return {"type": "object", "properties": campos, "required": list(campos)}


def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Ollama:
    def __init__(self) -> None:
        self.modelo = os.environ.get("NFM_LLM", "qwen3:14b")
        self.modelo_embeddings = os.environ.get("NFM_EMBEDDINGS", "qwen3-embedding:0.6b")
        self.contexto = int(os.environ.get("NFM_LLM_CONTEXTO", "16384"))
        self.proceso: subprocess.Popen | None = None
        self.tokens = {"entrada": 0, "salida": 0, "llamadas": 0}
        if os.environ.get("NFM_OLLAMA_ARRANCAR") == "1":
            self.url = f"http://127.0.0.1:{_puerto_libre()}"
            self._arrancar()
        else:
            self.url = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
        self._comprobar_modelo()

    def _arrancar(self) -> None:
        env = dict(os.environ)
        env["OLLAMA_HOST"] = self.url.removeprefix("http://")
        env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
        env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
        env.setdefault("OLLAMA_NUM_PARALLEL", "1")
        log(f"Arrancando ollama en {self.url}")
        self.proceso = subprocess.Popen(
            ["ollama", "serve"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT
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
        max_tokens: int = 4096,
    ) -> dict:
        cuerpo: dict = {
            "model": self.modelo,
            "messages": mensajes,
            "stream": False,
            "keep_alive": "30m",
            "options": {
                "temperature": 0.1,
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

    def chat_json(self, sistema: str | None, usuario: str, esquema: dict, max_tokens: int = 4096) -> dict | None:
        """Una pregunta con respuesta en la forma de `esquema`. None si se cortó y no es JSON."""
        mensajes = [{"role": "system", "content": sistema}] if sistema else []
        mensajes.append({"role": "user", "content": usuario})
        texto = self.chat(mensajes, formato=esquema, max_tokens=max_tokens)["content"]
        try:
            return json.loads(texto)
        except json.JSONDecodeError:
            log(f"Aviso: respuesta con JSON inválido: {texto[:300]}")
            return None

    def embeber(self, textos: list[str]) -> list[list[float]]:
        """Embeddings. Por defecto en CPU, para no echar a Qwen de una GPU de 12 GB;
        con NFM_EMBEDDINGS_GPU=1 (la T4 de 16 GB, donde caben los dos) van a la GPU."""
        if os.environ.get("NFM_EMBEDDINGS_GPU") == "1":
            opciones: dict = {}
        else:
            # Ollama cuenta todos los núcleos de la máquina, no los del job: con más
            # hilos que núcleos asignados va muchísimo más lento.
            opciones = {"num_gpu": 0, "num_thread": len(os.sched_getaffinity(0))}
        vectores: list[list[float]] = []
        for i in range(0, len(textos), 32):
            r = requests.post(
                f"{self.url}/api/embed",
                json={"model": self.modelo_embeddings, "input": textos[i : i + 32], "keep_alive": "30m", "options": opciones},
                timeout=900,
            )
            r.raise_for_status()
            vectores.extend(r.json()["embeddings"])
        return vectores
