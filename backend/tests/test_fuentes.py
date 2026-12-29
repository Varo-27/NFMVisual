"""The sources outside the project: the podcast feed, YouTube, El Orden Mundial and Open Library."""

from __future__ import annotations

import json

import pytest

from backend.orquestador import __main__ as cli
from backend.orquestador import config, podcast, resolver, youtube

from .fake_ollama import FakeResponse

FEED = """<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>
<item><title>3. Siria, por El Orden Mundial</title><pubDate>Tue, 03 Feb 2026 05:00:00 -0000</pubDate>
<itunes:duration>1:01:05</itunes:duration><itunes:episodeType>bonus</itunes:episodeType><guid> g3 </guid></item>
<item><title>1. Serbia</title><pubDate>Tue, 06 Jan 2026 05:00:00 -0000</pubDate><itunes:duration>6539</itunes:duration></item>
<item><title>Tráiler</title><pubDate>ayer</pubDate><itunes:duration>x</itunes:duration></item>
</channel></rss>"""


class FakeYoutubeDL:
    info: dict = {}
    error: Exception | None = None
    options: dict = {}

    def __init__(self, options) -> None:
        FakeYoutubeDL.options = options

    def __enter__(self):
        return self

    def __exit__(self, *_) -> None:
        pass

    def extract_info(self, url, download):
        if self.error:
            raise self.error
        return self.info


@pytest.fixture
def downloader(monkeypatch):
    monkeypatch.setattr(youtube.yt_dlp, "YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(FakeYoutubeDL, "error", None)
    return FakeYoutubeDL


def test_feed_is_saved_sorted_and_reviewed(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(podcast.requests, "get", lambda *_, **__: FakeResponse(content=FEED.encode()))
    path = tmp_path / "new" / "episodios.json"
    cli.save_episode_list(path)
    trailer, serbia, syria = json.loads(path.read_text(encoding="utf-8"))
    assert syria == {"numero": 3, "titulo": "Siria", "publicado_en": "2026-02-03", "duracion_s": 3665, "tipo": "bonus",
                     "guid": "g3", "enlace": None}
    assert (serbia["duracion_s"], serbia["tipo"]) == (6539, "full")
    assert (trailer["numero"], trailer["publicado_en"], trailer["duracion_s"]) == (None, None, None)
    assert podcast.summarize_episodes([serbia, serbia, syria, trailer]) == {
        "total": 4, "por_tipo": {"full": 3, "bonus": 1}, "con_fecha": 3, "con_duracion": 3, "sin_numero": ["Tráiler"],
        "numeros_que_faltan": [2], "numeros_repetidos": [1]}
    assert "numeros_que_faltan: [2]" in capsys.readouterr().out


def test_channel_and_metadata(downloader):
    downloader.info = {"entries": [{"id": "a", "title": "A", "duration": 10.7}, None, {"id": "b"}]}
    assert youtube.list_channel_videos("cookies.txt") == [
        {"youtube_id": "a", "titulo": "A", "duracion_s": 10}, {"youtube_id": "b", "titulo": "", "duracion_s": None}]
    assert downloader.options["cookiefile"] == "cookies.txt"
    assert downloader.options["extract_flat"] == "in_playlist"
    downloader.info = {"title": "A", "upload_date": "20260203"}
    assert youtube.fetch_metadata("a", None) == {"titulo": "A", "publicado_en": "2026-02-03", "descripcion": ""}


def test_bot_check_is_told_apart_from_other_errors(downloader):
    downloader.error = youtube.yt_dlp.utils.DownloadError("Inicia sesión para confirmar que no eres un bot")
    with pytest.raises(youtube.YouTubeBlockedError):
        youtube.fetch_metadata("a", None)
    downloader.error = youtube.yt_dlp.utils.DownloadError("Private video")
    with pytest.raises(youtube.yt_dlp.utils.DownloadError):
        youtube.fetch_metadata("a", None)


def test_only_spanish_audio_is_accepted(downloader, tmp_path):
    downloader.info = {"ext": "webm", "language": "es-ES"}
    assert youtube.download_audio("a", tmp_path / "audio", None) == tmp_path / "audio" / "a.webm"
    downloader.info = {"ext": "webm", "language": "en"}
    (tmp_path / "audio" / "a.webm").touch()
    with pytest.raises(RuntimeError, match="la pista descargada es en"):
        youtube.download_audio("a", tmp_path / "audio", None)
    assert not (tmp_path / "audio" / "a.webm").exists()


def test_description_summary_and_links():
    description = "Primero.\n\nMapas:\nSegundo.\n⭐ Anuncio\nTercero. https://x.com/eom https://elordenmundial.com/ (https://a.es/b)."
    assert youtube.summarize_description(description) == "Primero. Segundo."
    assert youtube.extract_cited_links(description + " https://a.es/b https://elordenmundial.com/suscribete") == ["https://a.es/b"]


def test_link_title(monkeypatch):
    def get(url, **_):
        if "wp-json" in url:
            return FakeResponse([{"title": {"rendered": "Mapa &amp; guerra"}}])
        return FakeResponse(content=b"<title> Otra\n web </title>")

    monkeypatch.setattr(youtube.requests, "get", get)
    assert youtube.fetch_link_title("https://elordenmundial.com/mapa/") == "Mapa & guerra"
    assert youtube.fetch_link_title("https://a.es/b") == "Otra\n web"


def test_work_searches(monkeypatch):
    monkeypatch.setattr(resolver.requests, "get", lambda *_, **__: FakeResponse([{"title": "Siria &amp; Asad", "url": "u"}]))
    assert resolver.search_el_orden_mundial("siria") == [{"titulo": "Siria & Asad", "url": "u", "autor": None, "fuente": "elordenmundial"}]
    book = {"title": "Siria", "key": "/works/1", "author_name": ["A", "B", "C"], "first_publish_year": 1990}
    monkeypatch.setattr(resolver.requests, "get", lambda *_, **__: FakeResponse({"docs": [book]}))
    assert resolver.search_open_library("Siria", None) == [
        {"titulo": "Siria", "autor": "A, B", "url": "https://openlibrary.org/works/1", "anio": 1990, "fuente": "openlibrary"}]


def test_configuration_comes_from_the_environment(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("# nota\nNFM_BD_URL='postgres://x'\nNFM_LOTE=3\n")
    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(config.os, "environ", {"NFM_LOTE": "4"})
    loaded = config.load_settings()
    assert (loaded.database_url, loaded.batch_size, loaded.executor_name) == ("postgres://x", 4, "local")
    monkeypatch.setattr(config.os, "environ", {})
    (tmp_path / ".env").unlink()
    with pytest.raises(SystemExit):
        config.load_settings()
