"""Shared fakes: no test touches the network, the GPU, Slurm or the database."""

from __future__ import annotations

import pytest


class FakeCursor:
    def __init__(self, rows: list[dict]) -> None:
        self.rows, self.rowcount = rows, len(rows)

    def fetchall(self) -> list[dict]:
        return [dict(row) for row in self.rows]

    def fetchone(self) -> dict | None:
        return dict(self.rows[0]) if self.rows else None


class FakeConnection:
    """Records every statement and answers with the rows prepared for it."""

    def __init__(self) -> None:
        self.statements: list[tuple[str, object]] = []
        self.answers: list[tuple[str, list[dict]]] = []
        self.commits = 0

    def answer(self, fragment: str, *rows: dict) -> None:
        self.answers.append((fragment, list(rows)))

    def execute(self, sql: str, params=()) -> FakeCursor:
        sql = " ".join(sql.split())
        self.statements.append((sql, params))
        return FakeCursor(next((rows for fragment, rows in self.answers if fragment in sql), []))

    def executemany(self, sql: str, rows) -> None:
        self.statements.append((" ".join(sql.split()), rows))

    def cursor(self) -> FakeConnection:
        return self

    def commit(self) -> None:
        self.commits += 1

    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *_) -> None:
        pass

    def params_of(self, fragment: str) -> list:
        """The parameters of every statement that contains the fragment."""
        return [params for sql, params in self.statements if fragment in sql]


@pytest.fixture
def connection() -> FakeConnection:
    return FakeConnection()


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("NFM_LLM", "NFM_EMBEDDINGS", "NFM_LLM_CONTEXTO", "NFM_OLLAMA_ARRANCAR", "NFM_EMBEDDINGS_GPU",
                 "NFM_WHISPER", "OLLAMA_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("time.sleep", lambda _: None)
