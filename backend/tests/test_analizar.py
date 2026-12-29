from __future__ import annotations

import json

import pytest

from backend.pipeline import analizar, llm

from .fake_ollama import FakeOllama

ANA, LUIS = [1.0] + [0.0] * 255, [0.0, 1.0] + [0.0] * 254
LINES = [
    ("SPEAKER_00", "Hola a todos y bienvenidos, hoy nos acompaña Ana López, ¿qué tal?"),
    ("SPEAKER_01", "Muy bien, encantada de estar aquí con todos vosotros una semana más."),
    ("SPEAKER_00", "Ya lo contamos cuando hicimos el episodio de Siria con Marc Casals hace unos meses."),
    ("SPEAKER_01", "Hay un libro que se llama La Iglesia ortodoxa que lo explica todo muy bien."),
    ("SPEAKER_00", "Las próximas semanas venimos con un capítulo sobre Groenlandia y el Ártico."),
    ("SPEAKER_01", "En este capítulo veremos que la guerra también se libra en las iglesias."),
] * 6


def turn(index: int, speaker: str, text: str) -> dict:
    start = index * 30.0
    words = [[start + i / 10, start + i / 10 + 0.05, w] for i, w in enumerate(text.split())]
    return {"hablante": speaker, "inicio": start, "fin": start + 29, "texto": text, "palabras": words}


@pytest.fixture
def episode() -> dict:
    return {"youtube_id": "now", "titulo": "Iglesias", "publicado_en": "2026-12-17", "audio": "now.opus",
            "descripcion": "Con Ana López.\n\nLa Iglesia ortodoxa - Kallistos Ware",
            "enlaces": [{"url": "https://a.es/libro", "titulo": "La Iglesia ortodoxa"}]}


@pytest.fixture
def transcript() -> dict:
    return {"hablantes": {"SPEAKER_00": {"segundos": 180.0, "huella": ANA}, "SPEAKER_01": {"segundos": 170.0, "huella": LUIS},
                          "SPEAKER_02": {"segundos": 2.0, "huella": None}},
            "turnos": [turn(i, *line) for i, line in enumerate(LINES)] + [turn(36, "SPEAKER_02", "Un podcast de El Orden Mundial.")]}


@pytest.fixture
def ollama(monkeypatch) -> FakeOllama:
    fake = FakeOllama({"SPEAKER_00": "Edu", "SPEAKER_01": "Ana"})
    monkeypatch.setattr(llm, "requests", fake)
    return fake


@pytest.mark.parametrize(("value", "expected"), [(0.7, 0.7), (8, 0.8), (90, 0.9), ("x", 0.5), (None, 0.5), (-1, 0.0)])
def test_confidence_is_scaled_to_one(value, expected):
    assert analizar.normalize_confidence(value) == expected


def test_line_shows_the_name_or_the_label():
    t = turn(7, "SPEAKER_00", "Hola a todos")
    assert analizar.format_turn(t, {"SPEAKER_00": "Edu"}) == "[03:30] Edu: Hola a todos"
    assert analizar.format_turn(t, {}, 4) == "[03:30] SPEAKER_00: Hola"


def test_windows_overlap_and_cover_everything():
    turns = [turn(i, "SPEAKER_00", "palabra " * 60) for i in range(80)]
    windows = analizar.split_into_windows(turns, {})
    assert len(windows) == 4
    assert windows[0][0] is turns[0] and windows[-1][-1] is turns[-1]
    for previous, following in zip(windows, windows[1:]):
        assert following[0] in previous


def test_names_used_to_address_someone():
    names = [n for n, _ in analizar.find_addressed_names("Y nos acompaña Ana López. Bueno, Lola y Lina, ¿qué tal? Fui a Siria.")]
    assert names == ["Ana López", "Lola", "Lina"]


def test_name_hints_say_who_speaks_next(transcript):
    assert analizar.build_name_hints(transcript["turnos"])[0] == \
        "- [00:00] SPEAKER_00 se dirige a «Ana López»; justo después habla SPEAKER_01"


def test_name_assignment_is_validated():
    labels = ["SPEAKER_00", "SPEAKER_01"]
    rows = [{"hablante": "SPEAKER_00", "nombre": " Ana ", "confianza": 9, "motivo": "m"},
            {"hablante": "SPEAKER_00", "nombre": "Eva"}, {"hablante": "X"}]
    result, errors = analizar.validate_name_assignments({"asignaciones": json.dumps(rows)}, labels)
    assert result == {"SPEAKER_00": {"nombre": "Ana", "confianza": 0.9, "motivo": "m"}}
    assert errors == ["SPEAKER_00 aparece dos veces", "etiqueta desconocida: 'X'", "faltan etiquetas: SPEAKER_01"]
    assert analizar.validate_name_assignments({"asignaciones": "{"}, labels) == ({}, ["'asignaciones' tiene que ser una lista"])
    assert analizar.validate_name_assignments({"asignaciones": [{"hablante": "A", "nombre": "speaker_1"}]}, ["A"])[0]["A"]["nombre"] is None


def test_same_name():
    assert analizar.is_same_person("Lola", "Lola Ilina")
    assert not analizar.is_same_person("Lola", "Alba")
    assert not analizar.is_same_person("", "Alba")


def test_speakers_combine_voice_and_context(ollama, episode, transcript):
    people = [{"nombre": "Ana López", "huellas": [LUIS]}]
    result = analizar.identify_speakers(llm.OllamaClient(), episode, transcript, people)
    assert result["errores_validacion"] == []
    assert len(ollama.requests) == 2  # the first answer missed a label
    speakers = result["hablantes"]
    assert {k: (s["nombre"], s["origen"], s["confianza"], s["acuerdo"]) for k, s in speakers.items()} == {
        "SPEAKER_00": ("Edu", "contexto", 0.8, True),
        "SPEAKER_01": ("Ana López", "voz", 1.0, True),
        "SPEAKER_02": (None, None, 0.0, True),
    }


@pytest.mark.parametrize(("mark", "expected"), [("03:15", 195.0), ("[1:02:05]", 3725.0), ("7", None), ("1:2:3:4", None)])
def test_mark_to_seconds(mark, expected):
    assert analizar.parse_timestamp(mark) == expected


def test_candidate_sentences_ignore_the_current_episode(transcript):
    found = [c["frase"] for c in analizar.find_candidate_sentences(transcript["turnos"][:6])]
    assert found == [LINES[2][1], LINES[4][1]]


def test_long_quote_is_centered_on_the_mention():
    sentence = "bla " * 40 + "el episodio que hicimos de Siria " + "ble " * 40
    quote = analizar.center_quote_on_mention(sentence)
    assert len(quote.split()) == 30
    assert "episodio que hicimos de Siria" in quote
    assert analizar.center_quote_on_mention("corta") == "corta"


def reference(second: int, kind: str = "episodio", quote: str = "hicimos uno de Siria", **extra) -> dict:
    return {"segundo": second, "tipo": kind, "cita": quote, "confianza": 0.5, "obra_tipo": "ninguno", "titulo": "",
            "autor": "", "descripcion": ""} | extra


def test_duplicates_keep_the_most_confident():
    best = reference(110, confianza=0.9)
    assert analizar.deduplicate_references([reference(100), best, reference(300)]) == [best, reference(300)]


def test_repeated_podcast_work_is_dropped():
    podcast = reference(130, "obra", "otra cosa", obra_tipo="podcast")
    kept, dropped = analizar.remove_repeated_references([reference(100), podcast])
    assert kept == [reference(100)]
    assert dropped == [podcast | {"motivo_descarte": "repetida"}]


def test_work_title_comes_from_the_description():
    refs = [reference(1, "obra", titulo="Iglesia ortodoxa", autor="Calistos")]
    analizar.correct_works_from_description(refs, "Libros:\nLa Iglesia ortodoxa - Kallistos Ware")
    assert (refs[0]["titulo"], refs[0]["autor"]) == ("La Iglesia ortodoxa", "Kallistos Ware")
    assert (refs[0]["titulo_transcripcion"], refs[0]["autor_transcripcion"]) == ("Iglesia ortodoxa", "Calistos")


class ChoosingModel:
    """Answers every question with the given choice and remembers the options it was offered."""

    def __init__(self, **answer) -> None:
        self.answer, self.options = answer, None

    def chat_json(self, system_prompt, user_prompt, response_schema, max_tokens):
        [self.options] = [f["enum"] for f in response_schema["properties"].values() if "enum" in f]
        return self.answer


@pytest.fixture
def search_index() -> analizar.EpisodeSearchIndex:
    dates = {"old": "2025-01-01", "undated": None, "now": "2026-12-17", "next": "2027-01-10"}
    catalog = [{"youtube_id": i, "titulo": f"Siria {i}", "publicado_en": d, "resumen": "guerra"} for i, d in dates.items()]
    return analizar.EpisodeSearchIndex(catalog, [[1.0, 0.0]] * 4)


@pytest.mark.parametrize(("kind", "offered", "choice"), [("episodio", {"old", "undated"}, "old"), ("promesa", {"next"}, "next")])
def test_episode_is_matched_only_in_the_right_direction(episode, search_index, kind, offered, choice):
    model = ChoosingModel(youtube_id=choice, confianza=9, motivo="es ese")
    match = analizar.match_episode(model, episode, reference(1, kind), search_index, [1.0, 0.0])
    assert set(model.options) == offered | {"ninguno"}
    assert (match["youtube_id"], match["confianza"]) == (choice, 0.9)
    assert {c["youtube_id"] for c in match["candidatos"]} == offered


def test_episode_can_be_left_unmatched(episode, search_index):
    model = ChoosingModel(youtube_id="ninguno", confianza=0.9, motivo="no encaja")
    match = analizar.match_episode(model, episode, reference(1), search_index, [1.0, 0.0])
    assert (match["youtube_id"], match["confianza"]) == (None, 0.0)
    no_later_episode = episode | {"publicado_en": "2030-01-01"}
    match = analizar.match_episode(model, no_later_episode, reference(1, "promesa"), search_index, [1.0, 0.0])
    assert match["motivo"] == "sin candidatos"


def test_link_is_matched_or_left_empty(episode):
    model = ChoosingModel(url="https://a.es/libro")
    assert analizar.match_link(model, reference(1, "obra"), episode["enlaces"]) == "https://a.es/libro"
    assert model.options == ["https://a.es/libro", "ninguno"]
    assert analizar.match_link(ChoosingModel(url="ninguno"), reference(1, "obra"), episode["enlaces"]) is None
    assert analizar.match_link(model, reference(1, "obra"), []) is None


def test_whole_batch(tmp_path, monkeypatch, ollama, episode, transcript):
    catalog = [{"youtube_id": i, "titulo": t, "publicado_en": d, "resumen": t} for i, t, d in (
        ("old", "Siria sin Asad", "2025-01-01"), ("undated", "Serbia", None), ("now", "Iglesias", "2026-12-17"),
        ("next", "Groenlandia", "2027-01-10"))]
    for name, data in {"lote": {"nombre": "x", "episodios": [episode, {"youtube_id": "sin-transcribir"}]}, "catalogo": catalog,
                       "voces": {"personas": []}, "salida/transcripciones/now": transcript}.items():
        analizar.write_json(tmp_path / f"{name}.json", data)
    monkeypatch.setattr("sys.argv", ["analizar", str(tmp_path), "--salida", "prueba"])
    analizar.main()

    result = analizar.read_json(tmp_path / "salida" / "prueba" / "now.json")
    assert set(result) == {
        "tokens", "modelo_embeddings", "youtube_id", "modelo", "version_prompt", "tiempos", "hablantes",
        "errores_validacion_nombres", "referencias", "descartadas"}
    assert result["tokens"]["llamadas"] == sum(endpoint == "chat" for endpoint, _ in ollama.requests)
    assert list(result["tiempos"]) == ["nombres", "referencias", "verificacion", "emparejado"]
    assert {r["tipo"] for r in result["referencias"]} == {"episodio", "promesa", "obra"}
    valid_targets = {"episodio": {"old", "undated", None}, "promesa": {"next", None}}
    for r in result["referencias"]:
        if r["tipo"] == "obra":
            assert r["enlace"] in {"https://a.es/libro", None}
        else:
            assert r["episodio"]["youtube_id"] in valid_targets[r["tipo"]]
    assert "la cita no aparece en la transcripción" in {r["motivo_descarte"] for r in result["descartadas"]}


def test_missing_model_is_reported(monkeypatch):
    monkeypatch.setattr(llm, "requests", FakeOllama(models=("otro",)))
    with pytest.raises(RuntimeError, match="qwen3:14b no está descargado"):
        llm.OllamaClient()


def test_response_schema_pieces():
    assert llm.object_schema(a=llm.STRING_SCHEMA, b=llm.array_schema(llm.enum_schema(["x"]))) == {
        "type": "object", "required": ["a", "b"],
        "properties": {"a": {"type": "string"}, "b": {"type": "array", "items": {"type": "string", "enum": ["x"]}}}}
