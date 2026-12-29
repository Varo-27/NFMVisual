from __future__ import annotations

from backend.pipeline import transcribir


def word(text, start=None, end=None, speaker=None):
    return {"word": text, "start": start, "end": end, "speaker": speaker}


def test_whisper_hint_uses_title_and_first_paragraphs():
    hint = transcribir.build_whisper_prompt({"titulo": "Siria", "descripcion": "Uno\n\nDos\nTres"})
    assert hint == "No es el fin del mundo, el podcast de El Orden Mundial. Siria Uno Dos"


def test_turns_split_by_speaker_and_fill_missing_data():
    turns = transcribir.build_turns([{"words": [
        word("En"), word("2026", None, None, "SPEAKER_01"), word("hola", 1.0, 1.5, "SPEAKER_01"),
        word(" ", 1.5, 1.6, "SPEAKER_01"), word("sí", 2.0, 2.25, "SPEAKER_00")]}, {}])
    assert turns == [
        {"hablante": "SPEAKER_01", "inicio": 0.0, "fin": 1.5, "texto": "En 2026 hola",
         "palabras": [[0.0, 0.0, "En"], [0.0, 0.0, "2026"], [1.0, 1.5, "hola"]]},
        {"hablante": "SPEAKER_00", "inicio": 2.0, "fin": 2.25, "texto": "sí", "palabras": [[2.0, 2.25, "sí"]]},
    ]


def test_long_turn_is_cut_at_the_end_of_a_sentence():
    words = [word("a", 0, 1, "S"), word("b", 31, 32, "S"), word("c.", 32, 33, "S"), word("d", 33, 34, "S")]
    assert [t["texto"] for t in transcribir.build_turns([{"words": words}])] == ["a b c.", "d"]


def test_clean_spans_exclude_overlaps_and_edges():
    spans = transcribir.find_solo_spans([(0, 10, "A"), (10.5, 20, "A"), (4, 6, "B"), (30, 30.3, "B")])
    assert spans == {"A": [(0.25, 3.75), (6.25, 19.75)], "B": []}


def test_voice_sample_is_the_longest_span_trimmed_to_its_center():
    assert transcribir.choose_voice_sample([(0, 5), (10, 50)]) == (15.0, 45.0)
    assert transcribir.choose_voice_sample([(0, 5)]) == (0, 5)
    assert transcribir.choose_voice_sample([(0, 2.9)]) is None
    assert transcribir.choose_voice_sample([]) is None


def test_batch_saves_results_records_errors_and_stops_at_the_deadline(tmp_path, monkeypatch):
    class FakeTranscriber:
        def transcribe_episode(self, audio, episode):
            if episode["youtube_id"] == "bad":
                raise RuntimeError("audio roto")
            return {"duracion_s": 10, "tiempos": {}}

    episodes = [{"youtube_id": i, "titulo": i, "audio": f"{i}.opus", "duracion_s": d}
                for i, d in (("bad", 10), ("good", 10), ("long", 10**9))]
    (tmp_path / "audio").mkdir()
    for episode in episodes:
        (tmp_path / "audio" / episode["audio"]).touch()
    transcribir.write_json(tmp_path / "lote.json", {"nombre": "x", "episodios": episodes})
    monkeypatch.setattr(transcribir, "EpisodeTranscriber", FakeTranscriber)
    monkeypatch.setattr("sys.argv", ["transcribir", str(tmp_path), "--hasta", str(transcribir.time.time() + 3600)])
    transcribir.main()
    assert [p.name for p in (tmp_path / "salida" / "transcripciones").iterdir()] == ["good.json"]
    assert "audio roto" in (tmp_path / "salida" / "errores" / "bad-transcripcion.txt").read_text()
    assert sorted(p.name for p in (tmp_path / "audio").iterdir()) == ["bad.opus", "long.opus"]
