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

from .comun import StepTimer, write_json, save_error_trace, read_json, log

MAX_TURN_SECONDS = 30  # un turno largo se corta al final de frase pasado este tiempo
DEADLINE_MARGIN_SECONDS = 180  # no empezar un episodio si no da tiempo a acabarlo antes de --hasta
WHISPER_BATCH_SIZE = 16


def build_whisper_prompt(episode: dict) -> str:
    """Texto que orienta a Whisper con los nombres propios del episodio.

    El título y el primer párrafo de la descripción traen los participantes y los
    nombres que salen (p. ej. "Zohran Mamdani"), que es donde más falla.
    """
    paragraphs = [paragraph.strip() for paragraph in episode["descripcion"].split("\n") if paragraph.strip()]
    prompt = " ".join(["No es el fin del mundo, el podcast de El Orden Mundial.", episode["titulo"], *paragraphs[:2]])
    return prompt[:700]


def build_turns(segments: list[dict]) -> list[dict]:
    """Agrupa las palabras alineadas en turnos de un solo hablante.

    Un turno se corta cuando cambia el hablante, o al final de una frase si ya
    dura más de MAX_TURN_SECONDS, para que los tiempos sigan siendo útiles.
    """
    words = []
    for segment in segments:
        for aligned_word in segment.get("words", []):
            text = aligned_word.get("word", "").strip()
            if text:
                words.append(
                    {
                        "text": text,
                        "start": aligned_word.get("start"),
                        "end": aligned_word.get("end"),
                        "speaker": aligned_word.get("speaker"),
                    }
                )

    # Palabras sin tiempo (números, símbolos que el alineador no reconoce):
    # heredan el de sus vecinas.
    last_end = 0.0
    for word in words:
        if word["start"] is None:
            word["start"] = last_end
        if word["end"] is None:
            word["end"] = word["start"]
        last_end = word["end"]
    # Palabras sin hablante: el del turno anterior (o el siguiente, al principio).
    current_speaker = next((word["speaker"] for word in words if word["speaker"]), "SPEAKER_00")
    for word in words:
        if word["speaker"] is None:
            word["speaker"] = current_speaker
        current_speaker = word["speaker"]

    turns: list[dict] = []
    for word in words:
        turn = turns[-1] if turns else None
        starts_new_turn = (
            turn is None
            or word["speaker"] != turn["hablante"]
            or (word["start"] - turn["inicio"] > MAX_TURN_SECONDS and turn["palabras"][-1][2][-1:] in ".?!")
        )
        if starts_new_turn:
            turns.append({"hablante": word["speaker"], "inicio": round(word["start"], 2), "fin": 0, "palabras": []})
            turn = turns[-1]
        turn["palabras"].append([round(word["start"], 2), round(word["end"], 2), word["text"]])
        turn["fin"] = round(word["end"], 2)
    for turn in turns:
        turn["texto"] = " ".join(word[2] for word in turn["palabras"])
    return turns


# ------------------------------------------------------------------ huella de voz
# Una huella por voz y episodio, sacada de un solo fragmento largo en que habla sola:
# se puede escuchar para revisarla (el vídeo de YouTube en ese segundo). Medido entre
# episodios con trozos de 8 s, una misma persona baja a 0,64 y dos distintas llegan a
# 0,59; juntando 24 s, 0,79 y 0,60. Por eso se busca una intervención larga.

MAX_SAMPLE_SECONDS = 30.0
MIN_SAMPLE_SECONDS = 3.0


def _merge_spans(spans: list[tuple[float, float]], max_gap: float = 0.0) -> list[tuple[float, float]]:
    merged: list[list[float]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + max_gap:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def _subtract_spans(
    spans: list[tuple[float, float]], excluded_spans: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    remaining = []
    for start, end in spans:
        pieces = [(start, end)]
        for excluded_start, excluded_end in excluded_spans:
            if excluded_end <= start or excluded_start >= end:
                continue
            pieces = [
                piece
                for piece_start, piece_end in pieces
                for piece in (
                    (piece_start, min(piece_end, excluded_start)),
                    (max(piece_start, excluded_end), piece_end),
                )
                if piece[1] - piece[0] > 0
            ]
        remaining.extend(pieces)
    return remaining


def find_solo_spans(
    segments: list[tuple[float, float, str]], edge_margin: float = 0.25
) -> dict[str, list[tuple[float, float]]]:
    """Por hablante, los tramos en que habla él solo (sin solaparse con otro),
    recortados un poco por los bordes, donde la diarización es menos fiable."""
    solo_spans = {}
    for speaker in {segment_speaker for _, _, segment_speaker in segments}:
        own_spans = _merge_spans(
            [(start, end) for start, end, segment_speaker in segments if segment_speaker == speaker], max_gap=1.0
        )
        other_spans = _merge_spans(
            [(start, end) for start, end, segment_speaker in segments if segment_speaker != speaker]
        )
        solo_spans[speaker] = [
            (start + edge_margin, end - edge_margin)
            for start, end in _subtract_spans(own_spans, other_spans)
            if end - start > 2 * edge_margin
        ]
    return solo_spans


def choose_voice_sample(spans: list[tuple[float, float]]) -> tuple[float, float] | None:
    """La intervención más larga en que habla sola, recortada por el centro a
    MAX_SAMPLE_SECONDS. None si ninguna llega a MIN_SAMPLE_SECONDS."""
    start, end = max(spans, key=lambda span: span[1] - span[0], default=(0.0, 0.0))
    if end - start < MIN_SAMPLE_SECONDS:
        return None
    if end - start > MAX_SAMPLE_SECONDS:
        center = (start + end) / 2
        start, end = center - MAX_SAMPLE_SECONDS / 2, center + MAX_SAMPLE_SECONDS / 2
    return round(start, 2), round(end, 2)


class EpisodeTranscriber:
    def __init__(self) -> None:
        import torch
        import whisperx
        from whisperx.diarize import DiarizationPipeline

        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.allow_tf32 = True
        self.whisperx = whisperx
        self.model_name = os.environ.get("NFM_WHISPER", "large-v3-turbo")
        log(f"Cargando Whisper {self.model_name}")
        self.asr = whisperx.load_model(self.model_name, "cuda", compute_type="float16", language="es")
        self.default_asr_options = self.asr.options
        log("Cargando alineador (es)")
        self.alignment_model, self.alignment_metadata = whisperx.load_align_model("es", "cuda")
        log("Cargando pyannote")
        self.diarizer = DiarizationPipeline(token=os.environ.get("HF_TOKEN"), device="cuda")

    def describe_versions(self) -> dict:
        return {
            "asr": self.model_name,
            "alineacion": "torchaudio/VOXPOPULI_ASR_BASE_10K_ES",
            "diarizacion": "pyannote/speaker-diarization-community-1",
            "whisperx": version("whisperx"),
        }

    def extract_voiceprints(self, audio, diarization) -> dict[str, dict]:
        """La huella de cada hablante y el fragmento del que sale, calculada con el
        modelo de embeddings de pyannote."""
        import numpy as np
        import torch

        segments = list(
            zip(
                diarization["start"].astype(float),
                diarization["end"].astype(float),
                diarization["speaker"],
                strict=True,
            )
        )
        embed_audio = self.diarizer.model._embedding
        voiceprints: dict[str, dict] = {}
        for speaker, spans in find_solo_spans(segments).items():
            sample = choose_voice_sample(spans)
            if not sample:
                continue
            start, end = sample
            sample_audio = np.ascontiguousarray(audio[int(start * 16000) : int(end * 16000)], dtype=np.float32)
            with torch.inference_mode():
                embedding = embed_audio(torch.from_numpy(sample_audio)[None, None])[0]
            if np.isfinite(embedding).all():
                voiceprints[speaker] = {
                    "inicio": start,
                    "fin": end,
                    "huella": [round(float(value), 5) for value in embedding],
                }
        return voiceprints

    def transcribe_episode(self, audio_path: Path, episode: dict) -> dict:
        import torch

        timer = StepTimer()
        with timer.measure("carga_audio"):
            audio = self.whisperx.load_audio(str(audio_path))
        duration = len(audio) / 16000

        prompt = build_whisper_prompt(episode)
        self.asr.options = dataclasses.replace(self.default_asr_options, initial_prompt=prompt)
        log(f"  transcripción ({duration / 60:.0f} min de audio)")
        with timer.measure("transcripcion"):
            transcription = self.asr.transcribe(audio, batch_size=WHISPER_BATCH_SIZE, language="es")
        log("  alineación")
        with timer.measure("alineacion"):
            transcription = self.whisperx.align(
                transcription["segments"], self.alignment_model, self.alignment_metadata, audio, "cuda"
            )
        log("  diarización")
        with timer.measure("diarizacion"):
            diarization = self.diarizer(audio)
            transcription = self.whisperx.assign_word_speakers(diarization, transcription)
        torch.cuda.empty_cache()

        with timer.measure("huellas"):
            voiceprints = self.extract_voiceprints(audio, diarization)
        speaking_seconds = (diarization["end"] - diarization["start"]).groupby(diarization["speaker"]).sum()
        missing_voiceprint = {"inicio": None, "fin": None, "huella": None}
        speakers = {
            speaker: {"segundos": round(float(seconds), 1), **voiceprints.get(speaker, missing_voiceprint)}
            for speaker, seconds in speaking_seconds.items()
        }
        return {
            "youtube_id": episode["youtube_id"],
            "duracion_s": round(duration, 1),
            "idioma": "es",
            "version": self.describe_versions(),
            "pista_whisper": prompt,
            "tiempos": timer.durations,
            "hablantes": speakers,
            "turnos": build_turns(transcription["segments"]),
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("batch_dir", metavar="lote", type=Path)
    parser.add_argument(
        "--hasta", dest="deadline", metavar="EPOCH", type=float, default=float("inf"),
        help="no empezar episodios que no acaben antes",
    )
    args = parser.parse_args()

    batch = read_json(args.batch_dir / "lote.json")
    output_dir = args.batch_dir / "salida" / "transcripciones"
    pending = [episode for episode in batch["episodios"] if not (output_dir / f"{episode['youtube_id']}.json").exists()]
    log(f"Lote {batch['nombre']}: {len(pending)} episodios por transcribir")
    if not pending:
        return

    transcriber = EpisodeTranscriber()
    compute_ratio = 0.12  # segundos de cálculo por segundo de audio; se ajusta con lo medido
    for episode in pending:
        youtube_id = episode["youtube_id"]
        audio_path = args.batch_dir / "audio" / episode["audio"]
        estimated_seconds = compute_ratio * episode["duracion_s"] + DEADLINE_MARGIN_SECONDS
        if time.time() + estimated_seconds > args.deadline:
            log(f"Sin tiempo para {youtube_id} (estimado {estimated_seconds:.0f} s): se queda para otro lote")
            break
        log(f"Transcribiendo {youtube_id}: {episode['titulo']}")
        started_at = time.time()
        try:
            transcript = transcriber.transcribe_episode(audio_path, episode)
        except Exception:
            save_error_trace(args.batch_dir, youtube_id, "transcripcion")
            gc.collect()
            continue
        write_json(output_dir / f"{youtube_id}.json", transcript)
        elapsed_seconds = time.time() - started_at
        compute_ratio = max(compute_ratio, elapsed_seconds / max(transcript["duracion_s"], 1))
        log(f"Hecho {youtube_id} en {elapsed_seconds:.0f} s ({transcript['tiempos']})")
        audio_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
