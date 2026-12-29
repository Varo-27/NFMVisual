"""Job 1: transcribe, alinea y diariza los audios de un lote.

    python -m backend.pipeline.transcribir LOTE [--hasta EPOCH]

Lee LOTE/lote.json y LOTE/audio/, y deja LOTE/salida/transcripciones/<youtube_id>.json.
Los modelos se cargan una vez por lote. Cada episodio se guarda al terminarlo y su
audio se borra; si el job muere, el siguiente sigue por donde iba. El modelo de
Whisper se elige con NFM_WHISPER.
"""

from __future__ import annotations

import argparse
import dataclasses
import gc
import os
import time
from importlib.metadata import version
from pathlib import Path

from .comun import Reloj, escribir_json, guardar_error, leer_json, log

MAX_TURNO_S = 30  # un turno largo se corta al final de frase pasado este tiempo
MARGEN_S = 180  # no empezar un episodio si no da tiempo a acabarlo antes de --hasta
BATCH = 16


def pista_para_whisper(episodio: dict) -> str:
    """Texto que orienta a Whisper con los nombres propios del episodio.

    El título y el primer párrafo de la descripción traen los participantes y los
    nombres que salen (p. ej. "Zohran Mamdani"), que es donde más falla.
    """
    parrafos = [p.strip() for p in episodio["descripcion"].split("\n") if p.strip()]
    texto = " ".join(["No es el fin del mundo, el podcast de El Orden Mundial.", episodio["titulo"], *parrafos[:2]])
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


# ------------------------------------------------------------------ huella de voz
# Una huella por voz y episodio, sacada de un solo fragmento largo en que habla sola:
# se puede escuchar para revisarla (el vídeo de YouTube en ese segundo). Medido entre
# episodios con trozos de 8 s, una misma persona baja a 0,64 y dos distintas llegan a
# 0,59; juntando 24 s, 0,79 y 0,60. Por eso se busca una intervención larga.

LARGO_FRAGMENTO = 30.0
MINIMO_FRAGMENTO = 3.0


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
        propios = _unir([(a, b) for a, b, s in segmentos if s == h], hueco=1.0)
        ajenos = _unir([(a, b) for a, b, s in segmentos if s != h])
        limpios[h] = [(a + margen, b - margen) for a, b in _restar(propios, ajenos) if b - a > 2 * margen]
    return limpios


def elegir_fragmento(tramos: list[tuple[float, float]]) -> tuple[float, float] | None:
    """La intervención más larga en que habla sola, recortada por el centro a
    LARGO_FRAGMENTO. None si ninguna llega a MINIMO_FRAGMENTO."""
    a, b = max(tramos, key=lambda t: t[1] - t[0], default=(0.0, 0.0))
    if b - a < MINIMO_FRAGMENTO:
        return None
    if b - a > LARGO_FRAGMENTO:
        centro = (a + b) / 2
        a, b = centro - LARGO_FRAGMENTO / 2, centro + LARGO_FRAGMENTO / 2
    return round(a, 2), round(b, 2)


class Transcriptor:
    def __init__(self) -> None:
        import torch
        import whisperx
        from whisperx.diarize import DiarizationPipeline

        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.allow_tf32 = True
        self.whisperx = whisperx
        self.modelo = os.environ.get("NFM_WHISPER", "large-v3-turbo")
        log(f"Cargando Whisper {self.modelo}")
        self.asr = whisperx.load_model(self.modelo, "cuda", compute_type="float16", language="es")
        self.opciones_base = self.asr.options
        log("Cargando alineador (es)")
        self.alineador, self.meta_alineador = whisperx.load_align_model("es", "cuda")
        log("Cargando pyannote")
        self.diarizador = DiarizationPipeline(token=os.environ.get("HF_TOKEN"), device="cuda")

    def version(self) -> dict:
        return {
            "asr": self.modelo,
            "alineacion": "torchaudio/VOXPOPULI_ASR_BASE_10K_ES",
            "diarizacion": "pyannote/speaker-diarization-community-1",
            "whisperx": version("whisperx"),
        }

    def huellas(self, audio, df) -> dict[str, dict]:
        """La huella de cada hablante y el fragmento del que sale, calculada con el
        modelo de embeddings de pyannote."""
        import numpy as np
        import torch

        segmentos = list(zip(df["start"].astype(float), df["end"].astype(float), df["speaker"], strict=True))
        embedder = self.diarizador.model._embedding
        resultado: dict[str, dict] = {}
        for h, tramos in tramos_limpios(segmentos).items():
            fragmento = elegir_fragmento(tramos)
            if not fragmento:
                continue
            a, b = fragmento
            trozo = np.ascontiguousarray(audio[int(a * 16000) : int(b * 16000)], dtype=np.float32)
            with torch.inference_mode():
                vector = embedder(torch.from_numpy(trozo)[None, None])[0]
            if np.isfinite(vector).all():
                resultado[h] = {"inicio": a, "fin": b, "huella": [round(float(x), 5) for x in vector]}
        return resultado

    def procesar(self, audio_path: Path, episodio: dict) -> dict:
        import torch

        reloj = Reloj()
        with reloj.medir("carga_audio"):
            audio = self.whisperx.load_audio(str(audio_path))
        duracion = len(audio) / 16000

        prompt = pista_para_whisper(episodio)
        self.asr.options = dataclasses.replace(self.opciones_base, initial_prompt=prompt)
        log(f"  transcripción ({duracion / 60:.0f} min de audio)")
        with reloj.medir("transcripcion"):
            resultado = self.asr.transcribe(audio, batch_size=BATCH, language="es")
        log("  alineación")
        with reloj.medir("alineacion"):
            resultado = self.whisperx.align(
                resultado["segments"], self.alineador, self.meta_alineador, audio, "cuda"
            )
        log("  diarización")
        with reloj.medir("diarizacion"):
            df = self.diarizador(audio)
            resultado = self.whisperx.assign_word_speakers(df, resultado)
        torch.cuda.empty_cache()

        with reloj.medir("huellas"):
            huellas = self.huellas(audio, df)
        segundos = (df["end"] - df["start"]).groupby(df["speaker"]).sum()
        sin_huella = {"inicio": None, "fin": None, "huella": None}
        hablantes = {
            h: {"segundos": round(float(s), 1), **huellas.get(h, sin_huella)} for h, s in segundos.items()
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
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lote", type=Path)
    ap.add_argument("--hasta", type=float, default=float("inf"), help="epoch: no empezar episodios que no acaben antes")
    args = ap.parse_args()

    lote = leer_json(args.lote / "lote.json")
    salida = args.lote / "salida" / "transcripciones"
    pendientes = [e for e in lote["episodios"] if not (salida / f"{e['youtube_id']}.json").exists()]
    log(f"Lote {lote['nombre']}: {len(pendientes)} episodios por transcribir")
    if not pendientes:
        return

    transcriptor = Transcriptor()
    factor = 0.12  # segundos de cálculo por segundo de audio; se ajusta con lo medido
    for ep in pendientes:
        yid = ep["youtube_id"]
        audio = args.lote / "audio" / ep["audio"]
        estimado = factor * ep["duracion_s"] + MARGEN_S
        if time.time() + estimado > args.hasta:
            log(f"Sin tiempo para {yid} (estimado {estimado:.0f} s): se queda para otro lote")
            break
        log(f"Transcribiendo {yid}: {ep['titulo']}")
        t0 = time.time()
        try:
            datos = transcriptor.procesar(audio, ep)
        except Exception:
            guardar_error(args.lote, yid, "transcripcion")
            gc.collect()
            continue
        escribir_json(salida / f"{yid}.json", datos)
        transcurrido = time.time() - t0
        factor = max(factor, transcurrido / max(datos["duracion_s"], 1))
        log(f"Hecho {yid} en {transcurrido:.0f} s ({datos['tiempos']})")
        audio.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
