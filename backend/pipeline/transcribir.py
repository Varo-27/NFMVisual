"""Job 1: transcribe, alinea y diariza los audios de un lote.

    python -m backend.pipeline.transcribir LOTE [--modelo large-v3-turbo] [--hasta EPOCH]

Lee LOTE/lote.json y LOTE/audio/, y deja LOTE/salida/transcripciones/<youtube_id>.json.
Los modelos se cargan una vez por lote. Cada episodio se guarda al terminarlo y su
audio se borra; si el job muere, el siguiente sigue por donde iba.
"""

from __future__ import annotations

import argparse
import dataclasses
import gc
import os
import time
import traceback
from importlib.metadata import version
from pathlib import Path

from .comun import Reloj, escribir_json, leer_json, log

MAX_TURNO_S = 30  # un turno largo se corta al final de frase pasado este tiempo
MARGEN_S = 180  # no empezar un episodio si no da tiempo a acabarlo antes de --hasta


def pista_para_whisper(episodio: dict) -> str:
    """Texto que orienta a Whisper con los nombres propios del episodio.

    El título y el primer párrafo de la descripción traen los participantes y los
    nombres que salen (p. ej. "Zohran Mamdani"), que es donde más falla.
    """
    descripcion = (episodio.get("descripcion") or "").strip()
    parrafos = [p.strip() for p in descripcion.split("\n") if p.strip()]
    texto = " ".join([episodio["titulo"], *parrafos[:2]])
    texto = f"No es el fin del mundo, el podcast de El Orden Mundial. {texto}"
    return texto[:700]


def construir_turnos(segmentos: list[dict]) -> list[dict]:
    """Agrupa las palabras alineadas en turnos de un solo hablante.

    Un turno se corta cuando cambia el hablante, o al final de una frase si ya
    dura más de MAX_TURNO_S, para que los tiempos sigan siendo útiles.
    """
    palabras = []
    for seg in segmentos:
        for w in seg.get("words", []):
            texto = w.get("word", "").strip()
            if texto:
                palabras.append(
                    {"t": texto, "i": w.get("start"), "f": w.get("end"), "h": w.get("speaker")}
                )
    if not palabras:
        return []

    # Palabras sin tiempo (números, símbolos que el alineador no reconoce):
    # heredan el de sus vecinas.
    ultimo = 0.0
    for p in palabras:
        if p["i"] is None:
            p["i"] = ultimo
        if p["f"] is None:
            p["f"] = p["i"]
        ultimo = p["f"]
    # Palabras sin hablante: el del turno anterior (o el siguiente, al principio).
    actual = next((p["h"] for p in palabras if p["h"]), "SPEAKER_00")
    for p in palabras:
        if p["h"] is None:
            p["h"] = actual
        actual = p["h"]

    turnos: list[dict] = []
    for p in palabras:
        t = turnos[-1] if turnos else None
        cortar = (
            t is None
            or p["h"] != t["hablante"]
            or (p["i"] - t["inicio"] > MAX_TURNO_S and t["palabras"][-1][2][-1:] in ".?!")
        )
        if cortar:
            turnos.append({"hablante": p["h"], "inicio": round(p["i"], 2), "fin": 0, "palabras": []})
            t = turnos[-1]
        t["palabras"].append([round(p["i"], 2), round(p["f"], 2), p["t"]])
        t["fin"] = round(p["f"], 2)
    for t in turnos:
        t["texto"] = " ".join(w[2] for w in t["palabras"])
    return turnos


# ------------------------------------------------------------------ clips de voz
# Además de la huella media de cada hablante, unos pocos fragmentos suyos con su
# propia huella: cubren micros y momentos distintos, sirven para revisar escuchando
# (el vídeo de YouTube en ese segundo) y, si no se parecen entre sí, delatan que
# pyannote juntó dos voces en una etiqueta.

CLIPS_POR_HABLANTE = 5
LARGO_CLIP = 8.0
MINIMO_CLIP = 3.0


def _unir(tramos: list[tuple[float, float]], hueco: float = 0.0) -> list[tuple[float, float]]:
    unidos: list[list[float]] = []
    for a, b in sorted(tramos):
        if unidos and a <= unidos[-1][1] + hueco:
            unidos[-1][1] = max(unidos[-1][1], b)
        else:
            unidos.append([a, b])
    return [(a, b) for a, b in unidos]


def _restar(tramos: list[tuple[float, float]], quitar: list[tuple[float, float]]) -> list[tuple[float, float]]:
    resultado = []
    for a, b in tramos:
        trozos = [(a, b)]
        for qa, qb in quitar:
            if qb <= a or qa >= b:
                continue
            trozos = [t for x, y in trozos for t in ((x, min(y, qa)), (max(x, qb), y)) if t[1] - t[0] > 0]
        resultado.extend(trozos)
    return resultado


def tramos_limpios(segmentos: list[tuple[float, float, str]], margen: float = 0.25) -> dict[str, list[tuple[float, float]]]:
    """Por hablante, los tramos en que habla él solo (sin solaparse con otro),
    recortados un poco por los bordes, donde la diarización es menos fiable."""
    limpios = {}
    for h in {s for _, _, s in segmentos}:
        propios = _unir([(a, b) for a, b, s in segmentos if s == h], hueco=0.3)
        ajenos = _unir([(a, b) for a, b, s in segmentos if s != h])
        limpios[h] = [(a + margen, b - margen) for a, b in _restar(propios, ajenos) if b - a > 2 * margen]
    return limpios


def elegir_clips(tramos: list[tuple[float, float]], duracion: float, n: int = CLIPS_POR_HABLANTE,
                 largo: float = LARGO_CLIP, minimo: float = MINIMO_CLIP) -> list[tuple[float, float]]:
    """Hasta n clips de como mucho `largo` segundos, repartidos por el episodio: se
    divide en n franjas y en cada una se toma el tramo limpio más largo."""
    utiles = [t for t in tramos if t[1] - t[0] >= minimo]
    elegidos: list[tuple[float, float]] = []
    for k in range(n):
        f0, f1 = duracion * k / n, duracion * (k + 1) / n
        franja = [t for t in utiles if f0 <= (t[0] + t[1]) / 2 < f1]
        if franja:
            elegidos.append(max(franja, key=lambda t: t[1] - t[0]))
    for t in sorted(utiles, key=lambda t: t[0] - t[1]):  # franjas vacías: los más largos
        if len(elegidos) >= n:
            break
        if t not in elegidos:
            elegidos.append(t)
    clips = []
    for a, b in sorted(elegidos):
        if b - a > largo:
            centro = (a + b) / 2
            a, b = centro - largo / 2, centro + largo / 2
        clips.append((round(a, 2), round(b, 2)))
    return clips


def coherencia(vectores: list[list[float]]) -> float | None:
    """Similitud coseno media entre los clips de un hablante (None si hay menos de 2)."""
    import numpy as np

    if len(vectores) < 2:
        return None
    v = np.array(vectores, dtype=np.float32)
    v /= np.linalg.norm(v, axis=1, keepdims=True).clip(min=1e-9)
    sim = v @ v.T
    return round(float(sim[np.triu_indices(len(v), 1)].mean()), 3)


class Transcriptor:
    def __init__(self, modelo: str, batch: int, device: str = "cuda") -> None:
        import torch
        import whisperx
        from whisperx.diarize import DiarizationPipeline

        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.allow_tf32 = True
        self.whisperx = whisperx
        self.device = device
        self.batch = batch
        self.nombre_modelo = modelo
        compute = "float16" if device == "cuda" else "int8"
        log(f"Cargando Whisper {modelo} ({compute})")
        self.asr = whisperx.load_model(modelo, device, compute_type=compute, language="es")
        self.opciones_base = self.asr.options
        log("Cargando alineador (es)")
        self.alineador, self.meta_alineador = whisperx.load_align_model("es", device)
        log("Cargando pyannote")
        self.diarizador = DiarizationPipeline(token=os.environ.get("HF_TOKEN"), device=device)

    def version(self) -> dict:
        return {
            "asr": self.nombre_modelo,
            "alineacion": "torchaudio/VOXPOPULI_ASR_BASE_10K_ES",
            "diarizacion": "pyannote/speaker-diarization-community-1",
            "whisperx": version("whisperx"),
        }

    def clips(self, audio, df, duracion: float) -> dict[str, list[dict]]:
        """Clips de voz limpia de cada hablante con su huella, calculada con el mismo
        modelo de embeddings que usa pyannote para las huellas medias."""
        import numpy as np
        import torch

        segmentos = list(zip(df["start"].astype(float), df["end"].astype(float), df["speaker"], strict=True))
        embedder = self.diarizador.model._embedding
        resultado: dict[str, list[dict]] = {}
        for h, tramos in tramos_limpios(segmentos).items():
            suyos = []
            for a, b in elegir_clips(tramos, duracion):
                trozo = np.ascontiguousarray(audio[int(a * 16000) : int(b * 16000)], dtype=np.float32)
                with torch.inference_mode():
                    vector = embedder(torch.from_numpy(trozo)[None, None])[0]
                if np.isfinite(vector).all():
                    suyos.append({"inicio": a, "fin": b, "huella": [round(float(x), 5) for x in vector]})
            resultado[h] = suyos
        return resultado

    def procesar(self, audio_path: Path, episodio: dict, pista: bool = True) -> dict:
        import torch

        reloj = Reloj()
        with reloj.medir("carga_audio"):
            audio = self.whisperx.load_audio(str(audio_path))
        duracion = len(audio) / 16000

        prompt = pista_para_whisper(episodio) if pista else None
        self.asr.options = dataclasses.replace(self.opciones_base, initial_prompt=prompt)
        log(f"  transcripción ({duracion / 60:.0f} min de audio)")
        with reloj.medir("transcripcion"):
            resultado = self.asr.transcribe(audio, batch_size=self.batch, language="es")
        log("  alineación")
        with reloj.medir("alineacion"):
            resultado = self.whisperx.align(
                resultado["segments"], self.alineador, self.meta_alineador, audio, self.device
            )
        log("  diarización")
        with reloj.medir("diarizacion"):
            df, huellas = self.diarizador(audio, return_embeddings=True)
            resultado = self.whisperx.assign_word_speakers(df, resultado)
        if self.device == "cuda":
            torch.cuda.empty_cache()

        segundos = (df["end"] - df["start"]).groupby(df["speaker"]).sum().to_dict()
        with reloj.medir("clips"):
            clips = self.clips(audio, df, duracion)
        hablantes = {}
        for h in sorted(set(df["speaker"])):
            suyos = clips.get(h, [])
            hablantes[h] = {
                "segundos": round(float(segundos.get(h, 0.0)), 1),
                "huella": [round(x, 5) for x in (huellas or {}).get(h, [])],
                "clips": suyos,
                "coherencia": coherencia([c["huella"] for c in suyos]),
            }
        return {
            "youtube_id": episodio["youtube_id"],
            "duracion_s": round(duracion, 1),
            "idioma": "es",
            "version": self.version(),
            "pista_whisper": prompt,
            "tiempos": reloj.tiempos,
            "hablantes": hablantes,
            "turnos": construir_turnos(resultado["segments"]),
        }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("lote", type=Path)
    ap.add_argument("--modelo", default=os.environ.get("NFM_WHISPER", "large-v3-turbo"))
    ap.add_argument("--batch", type=int, default=int(os.environ.get("NFM_WHISPER_BATCH", "16")))
    ap.add_argument("--hasta", type=float, default=None, help="epoch: no empezar episodios que no acaben antes")
    ap.add_argument("--sin-pista", action="store_true", help="no pasar el título y la descripción a Whisper")
    ap.add_argument("--conservar-audio", action="store_true")
    args = ap.parse_args()

    lote = leer_json(args.lote / "lote.json")
    salida = args.lote / "salida" / "transcripciones"
    errores = args.lote / "salida" / "errores"
    pendientes = [e for e in lote["episodios"] if not (salida / f"{e['youtube_id']}.json").exists()]
    log(f"Lote {lote['nombre']}: {len(pendientes)} episodios por transcribir")
    if not pendientes:
        return

    transcriptor = Transcriptor(args.modelo, args.batch)
    factor = 0.12  # segundos de cálculo por segundo de audio; se ajusta con lo medido
    for ep in pendientes:
        yid = ep["youtube_id"]
        audio = args.lote / "audio" / ep["audio"]
        estimado = factor * (ep.get("duracion_s") or 7200) + MARGEN_S
        if args.hasta and time.time() + estimado > args.hasta:
            log(f"Sin tiempo para {yid} (estimado {estimado:.0f} s): se queda para otro lote")
            break
        log(f"Transcribiendo {yid}: {ep['titulo']}")
        t0 = time.time()
        try:
            datos = transcriptor.procesar(audio, ep, pista=not args.sin_pista)
        except Exception:
            errores.mkdir(parents=True, exist_ok=True)
            (errores / f"{yid}-transcripcion.txt").write_text(traceback.format_exc(), encoding="utf-8")
            log(f"Error en {yid}; sigo con el siguiente")
            gc.collect()
            continue
        escribir_json(salida / f"{yid}.json", datos)
        transcurrido = time.time() - t0
        factor = max(factor, transcurrido / max(datos["duracion_s"], 1))
        log(f"Hecho {yid} en {transcurrido:.0f} s ({datos['tiempos']})")
        if not args.conservar_audio:
            audio.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
