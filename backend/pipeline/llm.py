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
STRING_SCHEMA = {"type": "string"}
NUMBER_SCHEMA = {"type": "number"}


def enum_schema(allowed_values: list[str]) -> dict:
    return {"type": "string", "enum": allowed_values}


def array_schema(item_schema: dict) -> dict:
    return {"type": "array", "items": item_schema}


def object_schema(**fields: dict) -> dict:
    """Todos los campos son obligatorios, y el modelo los escribe en este orden."""
    return {"type": "object", "properties": fields, "required": list(fields)}


def _find_free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class OllamaClient:
    def __init__(self) -> None:
        self.model_name = os.environ.get("NFM_LLM", "qwen3:14b")
        self.embedding_model_name = os.environ.get("NFM_EMBEDDINGS", "qwen3-embedding:0.6b")
        self.context_size = int(os.environ.get("NFM_LLM_CONTEXTO", "16384"))
        self.server_process: subprocess.Popen | None = None
        self.tokens = {"entrada": 0, "salida": 0, "llamadas": 0}
        if os.environ.get("NFM_OLLAMA_ARRANCAR") == "1":
            self.url = f"http://127.0.0.1:{_find_free_port()}"
            self._start_server()
        else:
            self.url = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
        self._ensure_model_is_available()

    def _start_server(self) -> None:
        env = dict(os.environ)
        env["OLLAMA_HOST"] = self.url.removeprefix("http://")
        env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
        env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
        env.setdefault("OLLAMA_NUM_PARALLEL", "1")
        log(f"Arrancando ollama en {self.url}")
        self.server_process = subprocess.Popen(
            ["ollama", "serve"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT
        )
        for _ in range(120):
            try:
                requests.get(f"{self.url}/api/version", timeout=2).raise_for_status()
                return
            except requests.RequestException:
                time.sleep(1)
        raise RuntimeError("ollama no arrancó en 2 minutos")

    def _ensure_model_is_available(self) -> None:
        available_models = requests.get(f"{self.url}/api/tags", timeout=10).json().get("models", [])
        if not any(model["name"] == self.model_name or model["model"] == self.model_name for model in available_models):
            raise RuntimeError(f"El modelo {self.model_name} no está descargado en ollama")

    def close(self) -> None:
        if self.server_process:
            self.server_process.terminate()
            self.server_process.wait(timeout=30)

    def chat(
        self,
        messages: list[dict],
        response_schema: dict | None = None,
        tools: list[dict] | None = None,
        max_tokens: int = 4096,
    ) -> dict:
        payload: dict = {
            "model": self.model_name,
            "messages": messages,
            "stream": False,
            "keep_alive": "30m",
            "options": {
                "temperature": 0.1,
                "num_ctx": self.context_size,
                "num_predict": max_tokens,
            },
        }
        if self.model_name.startswith("qwen3"):
            payload["think"] = False  # extracción: el razonamiento largo no compensa
        if response_schema is not None:
            payload["format"] = response_schema
        if tools is not None:
            payload["tools"] = tools
        response = requests.post(f"{self.url}/api/chat", json=payload, timeout=900)
        response.raise_for_status()
        body = response.json()
        self.tokens["entrada"] += body.get("prompt_eval_count", 0)
        self.tokens["salida"] += body.get("eval_count", 0)
        self.tokens["llamadas"] += 1
        if body.get("done_reason") == "length":
            log("Aviso: respuesta cortada por longitud")
        return body["message"]

    def chat_json(
        self, system_prompt: str | None, user_prompt: str, response_schema: dict, max_tokens: int = 4096
    ) -> dict | None:
        """Una pregunta con respuesta en la forma de `response_schema`. None si se cortó y no es JSON."""
        messages = [{"role": "system", "content": system_prompt}] if system_prompt else []
        messages.append({"role": "user", "content": user_prompt})
        content = self.chat(messages, response_schema=response_schema, max_tokens=max_tokens)["content"]
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            log(f"Aviso: respuesta con JSON inválido: {content[:300]}")
            return None

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embeddings. Por defecto en CPU, para no echar a Qwen de una GPU de 12 GB;
        con NFM_EMBEDDINGS_GPU=1 (la T4 de 16 GB, donde caben los dos) van a la GPU."""
        if os.environ.get("NFM_EMBEDDINGS_GPU") == "1":
            options: dict = {}
        else:
            # Ollama cuenta todos los núcleos de la máquina, no los del job: con más
            # hilos que núcleos asignados va muchísimo más lento.
            options = {"num_gpu": 0, "num_thread": len(os.sched_getaffinity(0))}
        embeddings: list[list[float]] = []
        for start in range(0, len(texts), 32):
            response = requests.post(
                f"{self.url}/api/embed",
                json={
                    "model": self.embedding_model_name,
                    "input": texts[start : start + 32],
                    "keep_alive": "30m",
                    "options": options,
                },
                timeout=900,
            )
            response.raise_for_status()
            embeddings.extend(response.json()["embeddings"])
        return embeddings
