"""A stand-in for the Ollama HTTP API whose answers depend only on the request.

It fills in whatever JSON schema it is given, quoting real lines from the prompt, so
the whole analysis can run without a model and always gives the same result.
"""

from __future__ import annotations

import json
import re
import zlib

PROMPT_LINE = re.compile(r"^\[([\d:]+)\] [^:\n]+: (.+)$", re.M)
WORK_TYPES = ["libro", "articulo", "podcast", "ninguno"]


def seed_of(text: str) -> int:
    return zlib.crc32(text.encode())


class FakeResponse:
    ok = True

    def __init__(self, payload=None, content: bytes = b"") -> None:
        self.payload, self.content = payload, content

    def raise_for_status(self) -> None:
        pass

    def json(self):
        return self.payload

    def iter_content(self, size: int):
        yield self.content[:size]


class FakeOllama:
    def __init__(self, names: dict[str, str | None] | None = None, models: tuple[str, ...] = ("qwen3:14b",)) -> None:
        self.names = names or {}
        self.models = models
        self.requests: list[tuple[str, dict]] = []

    def get(self, url: str, **_) -> FakeResponse:
        return FakeResponse({"models": [{"name": m, "model": m} for m in self.models]})

    def post(self, url: str, json: dict, timeout: int) -> FakeResponse:
        endpoint = url.rsplit("/", 1)[-1]
        self.requests.append((endpoint, json))
        if endpoint == "embed":
            return FakeResponse({"embeddings": [self._embed(text) for text in json["input"]]})
        message = self._call_tool(json) if "tools" in json else self._fill_schema(json)
        return FakeResponse({"message": message, "prompt_eval_count": 10, "eval_count": 2, "done_reason": "stop"})

    @staticmethod
    def _embed(text: str) -> list[float]:
        return [((seed_of(f"{i}{text}") % 2000) - 1000) / 1000 for i in range(16)]

    def _call_tool(self, body: dict) -> dict:
        function = body["tools"][0]["function"]
        labels = function["parameters"]["properties"]["asignaciones"]["items"]["properties"]["hablante"]["enum"]
        if len(body["messages"]) == 2:  # the first answer always forgets a speaker
            labels = labels[:-1]
        assignments = [
            {"hablante": label, "nombre": self.names.get(label), "confianza": 8, "motivo": "lo saludan"} for label in labels
        ]
        return {"content": "", "tool_calls": [{"function": {"name": function["name"], "arguments": {"asignaciones": assignments}}}]}

    def _fill_schema(self, body: dict) -> dict:
        prompt, fields = body["messages"][-1]["content"], body["format"]["properties"]
        seed = seed_of(prompt)
        if "referencias" in fields:
            answer = {"referencias": self._references(prompt)}
        elif "frases" in fields:
            numbers = fields["frases"]["items"]["properties"]["n"]["enum"]
            answer = {"frases": [
                {"n": n, "tipo": ["episodio", "promesa", "ninguna"][(seed + n) % 3], "tema": "", "confianza": 90}
                for n in numbers]}
        elif "valida" in fields:
            detected = re.search(r"^- tipo: (\w+)", prompt, re.M)[1]
            answer = {"motivo": "porque sí", "valida": seed % 4 != 0, "tipo": detected if seed % 5 else "obra",
                      "obra_tipo": WORK_TYPES[seed % 4], "titulo": ["", "N/A", "La Iglesia ortodoxa"][seed % 3], "autor": ""}
        elif "youtube_id" in fields:
            options = fields["youtube_id"]["enum"]
            answer = {"motivo": "encaja", "youtube_id": options[seed % len(options)], "confianza": 0.8}
        else:
            answer = {"url": fields["url"]["enum"][seed % len(fields["url"]["enum"])]}
        # Now and then the model is cut off half way.
        text = json.dumps(answer, ensure_ascii=False)
        return {"content": text[:-5] if seed % 13 == 0 else text}

    @staticmethod
    def _references(prompt: str) -> list[dict]:
        found = []
        for i, (mark, text) in enumerate(PROMPT_LINE.findall(prompt.split("\nFragmento ", 1)[1])[::7]):
            found.append({
                "minuto": mark, "tipo": ["episodio", "obra", "promesa"][i % 3], "cita": " ".join(text.split()[:12]),
                "descripcion": f"tema {i}", "obra_tipo": WORK_TYPES[i % 4] if i % 3 == 1 else "ninguno",
                "titulo": "La Iglesia ortodoxa" if i % 2 else "", "autor": "", "confianza": 0.5 + i % 5 / 10,
            })
        found.append({"minuto": "00:01", "tipo": "obra", "cita": "esto jamás lo dijo ninguna persona aquí", "descripcion": "",
                      "obra_tipo": "libro", "titulo": "Inventado", "autor": "", "confianza": 1})
        return found
