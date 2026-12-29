"""Todo lo que habla con YouTube (yt-dlp) y con las webs de los enlaces.

YouTube corta con "confirma que no eres un bot" si se le hacen muchas peticiones
seguidas: se espera entre peticiones y se procesan pocos vídeos por ejecución.
"""

from __future__ import annotations

import html
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
import yt_dlp

from .config import USER_AGENT

CHANNEL_URL = "https://www.youtube.com/@NFMpodcast/videos"

# Pista original en español. El canal tiene doblajes automáticos (inglés,
# portugués, árabe) y en algunos listados el inglés sale como pista por defecto.
AUDIO_FORMAT = "ba[language^=?es][acodec=opus][abr<=?56]/ba[language^=?es][abr<=?72]/ba[language^=?es]"

# Enlaces de la descripción que no son contenido citado.
IGNORED_DOMAINS = (
    "open.spotify.com/show", "podcasts.apple.com", "ivoox.com", "youtube.com/@", "youtube.com/channel",
    "instagram.com", "twitter.com", "x.com", "tiktok.com", "facebook.com", "linkedin.com", "t.me",
    "whatsapp.com", "wa.me", "linktr.ee", "patreon.com", "bsky.app", "threads.net", "twitch.tv",
)
IGNORED_PATHS = ("/suscribete", "/newsletter", "/tienda", "/membresia", "/hazte-")
FILLER_MARKERS = ("💟", "⭐", "🌏", "mención publicitaria", "Si te gusta este podcast", "suscribirte y apoyarnos")


class YouTubeBlockedError(Exception):
    """YouTube pide iniciar sesión: hay que parar y volver a intentarlo más tarde."""


def _build_options(cookies_path: str | None, **extra_options) -> dict:
    options = {
        "quiet": True,
        "no_warnings": True,
        "extractor_args": {"youtube": {"lang": ["es"]}},
        "sleep_interval_requests": 1.0,
        "retries": 3,
    }
    if cookies_path:
        options["cookiefile"] = cookies_path
    options.update(extra_options)
    return options


def _extract_info(url: str, options: dict, download: bool = False) -> dict:
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            return downloader.extract_info(url, download=download)
    except yt_dlp.utils.DownloadError as error:
        message = str(error).lower()
        # El aviso llega traducido porque se piden los textos en español.
        if any(marker in message for marker in ("not a bot", "no eres un bot", "sign in to confirm", "inicia sesión")):
            raise YouTubeBlockedError(str(error)) from error
        raise


def list_channel_videos(cookies_path: str | None) -> list[dict]:
    info = _extract_info(CHANNEL_URL, _build_options(cookies_path, extract_flat="in_playlist"))
    return [
        {
            "youtube_id": entry["id"],
            "titulo": entry.get("title") or "",
            "duracion_s": int(entry["duration"]) if entry.get("duration") else None,
        }
        for entry in info.get("entries") or []
        if entry and entry.get("id")
    ]


def fetch_metadata(youtube_id: str, cookies_path: str | None) -> dict:
    info = _extract_info(
        f"https://www.youtube.com/watch?v={youtube_id}", _build_options(cookies_path, skip_download=True)
    )
    upload_date = info.get("upload_date")
    return {
        "titulo": info.get("title"),
        "publicado_en": f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:]}" if upload_date else None,
        "descripcion": info.get("description") or "",
    }


def download_audio(youtube_id: str, folder: Path, cookies_path: str | None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    options = _build_options(cookies_path, format=AUDIO_FORMAT, outtmpl=str(folder / f"{youtube_id}.%(ext)s"))
    info = _extract_info(f"https://www.youtube.com/watch?v={youtube_id}", options, download=True)
    language = info.get("language") or ""
    path = folder / f"{youtube_id}.{info['ext']}"
    if language and not language.startswith("es"):
        path.unlink(missing_ok=True)
        raise RuntimeError(f"la pista descargada es {language}, no la original en español")
    return path


# ------------------------------------------------------------------ descripción

def summarize_description(description: str, max_chars: int = 600) -> str:
    """Los primeros párrafos de la descripción, sin la parte de publicidad y redes."""
    paragraphs = []
    for paragraph in description.split("\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if any(marker in paragraph for marker in FILLER_MARKERS) or re.search(r"https?://", paragraph):
            break
        if paragraph.endswith(":") and len(paragraph) < 40:  # encabezados como "Mapas y artículos:"
            continue
        paragraphs.append(paragraph)
    return " ".join(paragraphs)[:max_chars]


def extract_cited_links(description: str) -> list[str]:
    urls = re.findall(r"https?://[^\s<>\"'⁠)]+", description)
    links = []
    for url in urls:
        url = url.rstrip(".,;:⁠")
        parsed_url = urlparse(url.lower())
        is_eom_home = parsed_url.netloc.endswith("elordenmundial.com") and parsed_url.path in ("", "/")
        is_ignored = any(domain in url.lower() for domain in IGNORED_DOMAINS) or any(
            ignored_path in parsed_url.path for ignored_path in IGNORED_PATHS
        )
        if not is_eom_home and not is_ignored and url not in links:
            links.append(url)
    return links


def fetch_link_title(url: str) -> str | None:
    """Título de la página. Para El Orden Mundial, por su API de WordPress."""
    try:
        parsed_url = urlparse(url)
        slug = parsed_url.path.rstrip("/").split("/")[-1]
        if parsed_url.netloc.endswith("elordenmundial.com") and slug:
            response = requests.get(
                "https://elordenmundial.com/wp-json/wp/v2/posts",
                params={"slug": slug, "_fields": "title"},
                headers={"User-Agent": USER_AGENT},
                timeout=15,
            )
            if response.ok and response.json():
                return html.unescape(response.json()[0]["title"]["rendered"])
        response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15, stream=True)
        first_chunk = next(response.iter_content(65536), b"").decode("utf-8", "ignore")
        title_match = re.search(r"<title[^>]*>(.*?)</title>", first_chunk, re.S | re.I)
        return html.unescape(title_match.group(1)).strip()[:300] if title_match else None
    except requests.RequestException:
        return None
    finally:
        time.sleep(0.5)
