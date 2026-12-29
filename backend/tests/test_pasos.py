from __future__ import annotations

import json

import pytest

from backend.orquestador import __main__ as cli
from backend.orquestador import config, pasos, resolver, voces, youtube

ANA, LUIS = [1.0, 0.0], [0.0, 1.0]


class FakeExecutor:
    def __init__(self, free=True, state="terminado") -> None:
        self.free, self.state, self.calls = free, state, []

    def is_free(self, submitted):
        return self.free

    def submit(self, batch_dir, stages):
        self.calls.append(("submit", stages))
        return "77"

    def get_state(self, external_id, batch_dir):
        return self.state

    def fetch_results(self, batch_dir):
        self.calls.append(("fetch", batch_dir.name))

    def clean_up(self, batch_dir):
        self.calls.append(("clean", batch_dir.name))


@pytest.fixture
def settings(tmp_path):
    return config.Settings("url", "local", 2, 5, "cesga", "", None, tmp_path)


@pytest.fixture
def executor(monkeypatch, connection):
    fake = FakeExecutor()
    monkeypatch.setattr(pasos, "create_executor", lambda settings: fake)
    monkeypatch.setattr(pasos, "connect", lambda url: connection)
    return fake


def pending(youtube_id: str, identifier: int) -> dict:
    return {"id": identifier, "youtube_id": youtube_id, "titulo": "T", "publicado_en": "2026-01-01", "duracion_s": 10,
            "descripcion": "D", "enlaces": []}


def test_sync_saves_long_videos_and_their_metadata(monkeypatch, settings, connection):
    videos = [{"youtube_id": "a", "titulo": "A", "duracion_s": 4000}, {"youtube_id": "short", "titulo": "S", "duracion_s": 60},
              {"youtube_id": "none", "titulo": "N", "duracion_s": None}]
    monkeypatch.setattr(pasos, "connect", lambda url: connection)
    monkeypatch.setattr(youtube, "list_channel_videos", lambda cookies: videos)
    monkeypatch.setattr(youtube, "fetch_link_title", lambda url: "Web")
    connection.answer("order by id limit", {"id": 1, "youtube_id": "a"}, {"id": 2, "youtube_id": "gone"}, {"id": 3, "youtube_id": "bot"})
    connection.answer("count(*)", {"n": 2})

    def metadata(youtube_id, cookies):
        if youtube_id == "a":
            return {"titulo": "A2", "publicado_en": "2026-01-01", "descripcion": "ver https://a.es/x"}
        raise youtube.YouTubeBlockedError("bot") if youtube_id == "bot" else RuntimeError("privado")

    monkeypatch.setattr(youtube, "fetch_metadata", metadata)
    pasos.sync_episodes(settings)
    assert connection.params_of("insert into episodios") == [videos[:1]]
    [(published, description, links, title, episode_id)] = connection.params_of("update episodios set")
    assert (published, description, title, episode_id) == ("2026-01-01", "ver https://a.es/x", "A2", 1)
    assert links.obj == [{"url": "https://a.es/x", "titulo": "Web"}]
    assert connection.params_of("insert into trabajos") == [(1,)]


def test_submit_prepares_the_batch_files(monkeypatch, settings, connection, executor):
    connection.answer("where t.tipo", pending("a", 1), pending("bad", 2))
    connection.answer("from episodios e order by", {"youtube_id": "z", "titulo": "Z", "publicado_en": None, "descripcion": "Uno\nDos:"})
    connection.answer("from huellas h join personas", {"nombre": "Ana", "huella": "[1,0]", "revisada": True})

    def download(youtube_id, folder, cookies):
        if youtube_id == "bad":
            raise RuntimeError("sin audio")
        return folder / f"{youtube_id}.opus"

    monkeypatch.setattr(youtube, "download_audio", download)
    pasos.submit_batch(settings)
    [batch_dir] = (settings.data_dir / "lotes").iterdir()
    batch = json.loads((batch_dir / "lote.json").read_text())
    assert batch["nombre"] == batch_dir.name
    assert batch["episodios"] == [{k: v for k, v in pending("a", 1).items() if k != "id"} | {"audio": "a.opus"}]
    assert json.loads((batch_dir / "catalogo.json").read_text()) == [
        {"youtube_id": "z", "titulo": "Z", "publicado_en": None, "resumen": "Uno"}]
    assert json.loads((batch_dir / "voces.json").read_text()) == {"personas": [{"nombre": "Ana", "huellas": [[1, 0]]}]}
    assert executor.calls == [("submit", ["transcripcion", "analisis"])]
    assert connection.params_of("case when intentos") == [(3, "sin audio", 2, "transcripcion")]
    assert connection.params_of("unnest") == [([1], s, batch_dir.name, "77") for s in ("transcripcion", "analisis")]


def test_submit_does_nothing_when_busy(settings, connection, executor):
    executor.free = False
    connection.answer("where t.tipo", pending("a", 1))
    pasos.submit_batch(settings)
    assert executor.calls == []
    assert connection.params_of("where t.tipo") == []  # it does not even look for work


def test_reanalysis_sends_the_saved_transcript(settings, connection, executor):
    connection.answer("update trabajos t set", {"n": 1})
    connection.answer("where t.tipo", pending("a", 1))
    connection.answer("select datos from transcripciones", {"datos": {"turnos": []}})
    pasos.reanalyze_episodes(settings, ["a"])
    [batch_dir] = (settings.data_dir / "lotes").iterdir()
    assert json.loads((batch_dir / "salida/transcripciones/a.json").read_text()) == {"turnos": []}
    assert executor.calls == [("submit", ["analisis"])]
    assert connection.params_of("where t.tipo") == [{"tipo": "analisis", "ids": ["a"], "limite": 6}]


def test_collect_saves_results_and_records_failures(monkeypatch, settings, connection, executor):
    connection.answer("select distinct lote", {"lote": "L", "externo_id": "77"})
    connection.answer("select t.episodio_id", *(
        {"episodio_id": i, "tipo": kind, "youtube_id": name}
        for i, kind, name in ((1, "transcripcion", "ok"), (2, "transcripcion", "bad"), (1, "analisis", "ok"),
                              (2, "analisis", "bad"), (3, "analisis", "lost"))))
    output = settings.data_dir / "lotes" / "L" / "salida"
    for path, text in {"transcripciones/ok.json": '"T"', "transcripciones/lost.json": "1", "analisis/ok.json": '"A"',
                       "errores/bad-transcripcion.txt": "traza"}.items():
        (output / path).parent.mkdir(parents=True, exist_ok=True)
        (output / path).write_text(text)
    saved = []
    monkeypatch.setattr(pasos, "save_transcript", lambda _, i, data: saved.append((i, data)))
    monkeypatch.setattr(pasos, "save_analysis", lambda _, i, data: saved.append((i, data)))
    pasos.collect_finished_batches(settings)
    assert saved == [(1, "T"), (1, "A")]
    assert connection.params_of("estado = 'hecho'") == [(1, "transcripcion"), (1, "analisis")]
    assert connection.params_of("set estado = 'pendiente', actualizado_en") == [(2,)]
    assert connection.params_of("case when intentos") == [
        (3, "traza", 2, "transcripcion"), (3, "sin resultado (lote terminado)", 3, "analisis")]
    assert executor.calls == [("fetch", "L"), ("clean", "L")]


def test_collect_leaves_running_batches_alone(settings, connection, executor):
    executor.state = "corriendo"
    connection.answer("select distinct lote", {"lote": "L", "externo_id": "77"})
    pasos.collect_finished_batches(settings)
    assert executor.calls == []


def test_new_transcript_keeps_the_voices_reviewed_by_hand(connection):
    connection.answer("origen = 'manual' and huella", {"persona_id": 9, "estado": "confirmada", "huella": "[1,0]"},
                      {"persona_id": 8, "estado": "confirmada", "huella": "[-1,0]"})
    speakers = {"SPEAKER_00": {"huella": LUIS, "segundos": 5.0, "inicio": 1.0, "fin": 4.0},
                "SPEAKER_01": {"huella": ANA, "segundos": 6.0, "clips": [{"inicio": 0, "fin": 3}, {"inicio": 5, "fin": 9}]},
                "SPEAKER_02": {"huella": None, "segundos": 1.0}}
    pasos.save_transcript(connection, 1, {"hablantes": speakers})
    assert connection.params_of("insert into huellas") == [
        (1, "SPEAKER_00", 1.0, 4.0, "[0.0, 1.0]", 5.0), (1, "SPEAKER_01", 5, 9, "[1.0, 0.0]", 6.0),
        (1, "SPEAKER_02", None, None, None, 1.0)]
    assert connection.params_of("update huellas set") == [(9, "confirmada", 1, "SPEAKER_01")]


def test_analysis_is_saved_respecting_reviewed_references(connection):
    connection.answer("insert into personas", {"id": 5})
    connection.answer("insert into obras", {"id": 6})
    connection.answer("estado <> 'dudosa'", {"tipo": "episodio", "segundo": 100})
    base = {"cita": "c", "descripcion": "d", "confianza": 0.5, "obra_tipo": "libro", "titulo": "T", "autor": "N/A"}
    pasos.save_analysis(connection, 1, {
        "hablantes": {"SPEAKER_00": {"nombre": "Ana", "origen": "voz", "acuerdo": True, "confianza": 0.8},
                      "SPEAKER_01": {"nombre": None, "origen": None, "acuerdo": True, "confianza": 0.0}},
        "referencias": [base | {"tipo": "episodio", "segundo": 130, "episodio": {"youtube_id": "x"}},
                        base | {"tipo": "promesa", "segundo": 130, "episodio": {"youtube_id": "y"}},
                        base | {"tipo": "obra", "segundo": 200, "enlace": "https://a.es"}]})
    assert connection.params_of("update huellas set") == [
        (5, "voz", 0.8, "confirmada", 1, "SPEAKER_00"), (None, None, 0.0, "dudosa", 1, "SPEAKER_01")]
    inserted = [(p[1], p[2], p[3], p[4], p[7].obj) for p in connection.params_of("insert into referencias")]
    detail = {"obra_tipo": "libro", "titulo": "T", "autor": "N/A", "ventana": None, "coincidencia_cita": None, "minuto": None}
    assert inserted == [(130, "promesa", "y", None, detail | {"emparejado": {"youtube_id": "y"}}),
                        (200, "obra", None, 6, detail | {"enlace": "https://a.es"})]
    assert connection.params_of("insert into obras") == [("libro", "T", None, "https://a.es")]


def test_work_without_link_is_reused_by_title(connection):
    connection.answer("select id from obras", {"id": 3})
    assert pasos.get_or_create_work_id(connection, "raro", "T", None, None) == 3
    assert connection.params_of("select id from obras") == [("otro", "T")]


def test_resolver_links_only_similar_titles(monkeypatch, settings, connection):
    rows = [{"id": i, "descripcion": "crisis en Siria", "detalle": {"obra_tipo": kind, "titulo": title, "autor": "Ana"}}
            for i, kind, title in ((1, "libro", "Historia de Siria"), (2, "articulo", ""), (3, "pelicula", "Cónclave"))]
    connection.answer("from referencias", *rows)
    monkeypatch.setattr(resolver, "connect", lambda url: connection)
    monkeypatch.setattr(resolver, "get_or_create_work_id", lambda _, *work: work)
    monkeypatch.setattr(resolver, "search_open_library", lambda title, author: [
        {"titulo": "Otra cosa", "autor": None, "url": "u0"}, {"titulo": "Historia de Siria", "autor": None, "url": "u1"}])
    monkeypatch.setattr(resolver, "search_el_orden_mundial", lambda query: [{"titulo": "Nada que ver", "autor": None, "url": "u2"}])
    resolver.resolve_works(settings)
    updates = connection.params_of("update referencias")
    assert [(work, identifier) for work, _, identifier in updates] == [
        (("libro", "Historia de Siria", "Ana", "u1"), 1), (None, 2), (("pelicula", "Cónclave", "Ana", None), 3)]
    assert [u[1].obj["resolucion"]["elegido"] for u in updates] == ["u1", None, None]
    assert [c["parecido"] for c in updates[0][1].obj["resolucion"]["candidatos"]] == [1.0, 0.0]


def test_voices_are_listed_and_assigned(monkeypatch, settings, connection, capsys):
    monkeypatch.setattr(voces, "connect", lambda url: connection)
    connection.answer("select id, titulo", {"id": 1, "titulo": "Título"})
    connection.answer("from huellas h left join", {"etiqueta": "SPEAKER_00", "nombre": None, "origen": None, "confianza": None,
                                                   "estado": "dudosa", "segundos": 90.0, "inicio": 65.0, "fin": 70.0})
    connection.answer("insert into personas", {"id": 5})
    connection.answer("update huellas h", {"id": 1})
    voces.list_voices(settings, "abc")
    voces.assign_voice(settings, "abc", "SPEAKER_00", " Ana ")
    voces.assign_voice(settings, "abc", "SPEAKER_00", "-")
    output = capsys.readouterr().out
    assert "SPEAKER_00  ? (sin nombre, dudosa)  1.5 min\n   01:05-01:10  https://youtu.be/abc?t=65" in output
    assert "abc SPEAKER_00: nadie" in output
    assert connection.params_of("update huellas h") == [(5, "confirmada", "abc", "SPEAKER_00"), (None, "descartada", "abc", "SPEAKER_00")]


def test_cycle_runs_every_step_even_if_one_fails(monkeypatch, settings, connection, capsys):
    done = []

    def broken(settings):
        raise RuntimeError("roto")

    monkeypatch.setattr(cli, "connect", lambda url: connection)
    connection.answer("select exists", {"faltan": False})
    monkeypatch.setattr(pasos, "sync_episodes", lambda settings: done.append("sincronizar"))
    monkeypatch.setattr(cli, "STEPS", {"recoger": broken, "sincronizar": None, "enviar": lambda settings: done.append("enviar")})
    cli.run_cycle(settings)
    cli.run_cycle(settings)  # already synchronized less than 12 hours ago
    assert done == ["sincronizar", "enviar", "enviar"]
    assert "recoger falló: RuntimeError: roto" in capsys.readouterr().out


def test_command_line_dispatch(monkeypatch, settings):
    called = []
    monkeypatch.setattr(config, "load_settings", lambda: settings)
    monkeypatch.setattr(pasos, "reanalyze_episodes", lambda settings, ids: called.append(ids))
    monkeypatch.setattr(voces, "assign_voice", lambda settings, *args: called.append(args))
    monkeypatch.setitem(cli.STEPS, "enviar", lambda settings: called.append("enviar"))
    for args in (["reanalizar", "a", "b"], ["voces", "a", "SPEAKER_00", "Ana"], ["enviar"]):
        monkeypatch.setattr("sys.argv", ["orquestador", *args])
        cli.main()
    assert called == [["a", "b"], ("a", "SPEAKER_00", "Ana"), "enviar"]
    monkeypatch.setattr("sys.argv", ["orquestador", "nada"])
    with pytest.raises(SystemExit):
        cli.main()
