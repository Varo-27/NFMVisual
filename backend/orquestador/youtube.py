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

# Pista original en español. El canal tiene doblajes automáticos (inglés,
# portugués, árabe) y en algunos listados el inglés sale como pista por defecto.
FORMATO_AUDIO = "ba[language^=?es][acodec=opus][abr<=?56]/ba[language^=?es][abr<=?72]/ba[language^=?es]"

UA = "Mozilla/5.0 (X11; Linux x86_64) nfm-visu/0.1"

# Enlaces de la descripción que no son contenido citado.
DOMINIOS_IGNORADOS = (
    "open.spotify.com/show", "podcasts.apple.com", "ivoox.com", "youtube.com/@", "youtube.com/channel",
    "instagram.com", "twitter.com", "x.com", "tiktok.com", "facebook.com", "linkedin.com", "t.me",
    "whatsapp.com", "wa.me", "linktr.ee", "patreon.com", "bsky.app", "threads.net", "twitch.tv",
)
RUTAS_IGNORADAS = ("/suscribete", "/newsletter", "/tienda", "/membresia", "/hazte-")
MARCAS_RELLENO = ("💟", "⭐", "🌏", "mención publicitaria", "Si te gusta este podcast", "suscribirte y apoyarnos")


class Bloqueado(Exception):
    """YouTube pide iniciar sesión: hay que parar y volver a intentarlo más tarde."""


def _opciones(cookies: str | None, **extra) -> dict:
    op = {
        "quiet": True,
        "no_warnings": True,
        "extractor_args": {"youtube": {"lang": ["es"]}},
        "sleep_interval_requests": 1.0,
        "retries": 3,
    }
    if cookies:
        op["cookiefile"] = cookies
    op.update(extra)
    return op


def _extraer(url: str, op: dict, download: bool = False) -> dict:
    try:
        with yt_dlp.YoutubeDL(op) as ydl:
            return ydl.extract_info(url, download=download)
    except yt_dlp.utils.DownloadError as e:
        texto = str(e).lower()
        # El aviso llega traducido porque se piden los textos en español.
        if any(m in texto for m in ("not a bot", "no eres un bot", "sign in to confirm", "inicia sesión")):
            raise Bloqueado(str(e)) from e
        raise


def listar_canal(url: str, cookies: str | None = None) -> list[dict]:
    info = _extraer(url, _opciones(cookies, extract_flat="in_playlist"))
    return [
        {"youtube_id": e["id"], "titulo": e.get("title") or "", "duracion_s": int(e["duration"]) if e.get("duration") else None}
        for e in info.get("entries") or []
        if e and e.get("id")
    ]


def metadatos(youtube_id: str, cookies: str | None = None) -> dict:
    info = _extraer(f"https://www.youtube.com/watch?v={youtube_id}", _opciones(cookies, skip_download=True))
    fecha = info.get("upload_date")
    return {
        "titulo": info.get("title"),
        "publicado_en": f"{fecha[:4]}-{fecha[4:6]}-{fecha[6:]}" if fecha else None,
        "duracion_s": info.get("duration"),
        "descripcion": info.get("description") or "",
    }


def descargar_audio(youtube_id: str, carpeta: Path, cookies: str | None = None) -> Path:
    carpeta.mkdir(parents=True, exist_ok=True)
    op = _opciones(cookies, format=FORMATO_AUDIO, outtmpl=str(carpeta / f"{youtube_id}.%(ext)s"))
    info = _extraer(f"https://www.youtube.com/watch?v={youtube_id}", op, download=True)
    idioma = info.get("language") or ""
    ruta = carpeta / f"{youtube_id}.{info['ext']}"
    if idioma and not idioma.startswith("es"):
        ruta.unlink(missing_ok=True)
        raise RuntimeError(f"la pista descargada es {idioma}, no la original en español")
    return ruta


# ------------------------------------------------------------------ descripción

def resumen(descripcion: str, maximo: int = 600) -> str:
    """Los primeros párrafos de la descripción, sin la parte de publicidad y redes."""
    partes = []
    for p in descripcion.split("\n"):
        p = p.strip()
        if not p:
            continue
        if any(m in p for m in MARCAS_RELLENO) or re.search(r"https?://", p):
            break
        if p.endswith(":") and len(p) < 40:  # encabezados como "Mapas y artículos:"
            continue
        partes.append(p)
    return " ".join(partes)[:maximo]


def enlaces(descripcion: str) -> list[str]:
    urls = re.findall(r"https?://[^\s<>\"'⁠)]+", descripcion)
    vistos, resultado = set(), []
    for u in urls:
        u = u.rstrip(".,;:⁠")
        bajo = u.lower()
        if any(d in bajo for d in DOMINIOS_IGNORADOS) or any(r in urlparse(bajo).path for r in RUTAS_IGNORADAS):
            continue
        if urlparse(bajo).netloc.endswith("elordenmundial.com") and urlparse(bajo).path in ("", "/"):
            continue
        if u not in vistos:
            vistos.add(u)
            resultado.append(u)
    return resultado


def titulo_enlace(url: str) -> str | None:
    """Título de la página. Para El Orden Mundial, por su API de WordPress."""
    try:
        p = urlparse(url)
        if p.netloc.endswith("elordenmundial.com"):
            slug = [s for s in p.path.split("/") if s]
            if slug:
                r = requests.get(
                    "https://elordenmundial.com/wp-json/wp/v2/posts",
                    params={"slug": slug[-1], "_fields": "title"},
                    headers={"User-Agent": UA},
                    timeout=15,
                )
                if r.ok and r.json():
                    return html.unescape(r.json()[0]["title"]["rendered"])
        r = requests.get(url, headers={"User-Agent": UA}, timeout=15, stream=True)
        trozo = next(r.iter_content(65536, decode_unicode=False), b"").decode("utf-8", "ignore")
        m = re.search(r"<title[^>]*>(.*?)</title>", trozo, re.S | re.I)
        return html.unescape(m.group(1)).strip()[:300] if m else None
    except requests.RequestException:
        return None
    finally:
        time.sleep(0.5)
