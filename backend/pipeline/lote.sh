#!/bin/bash
# Ejecuta las etapas de un lote en esta máquina, sin Slurm.
#   backend/pipeline/lote.sh LOTE transcripcion analisis
# Deja el código de salida en LOTE/salida/terminado.
set -uo pipefail
LOTE=$(realpath "$1"); shift
cd "$(dirname "$0")/../.."
PY=${NFM_PYTHON:-.venv/bin/python}
LLM=${NFM_LLM:-qwen3:14b}
mkdir -p "$LOTE/salida"
rm -f "$LOTE/salida/terminado"

liberar_gpu() {  # Whisper y Qwen no caben a la vez en 12 GB
    command -v ollama >/dev/null && ollama stop "$LLM" >/dev/null 2>&1 || true
}

codigo=0
for etapa in "$@"; do
    case $etapa in
        transcripcion)
            liberar_gpu
            $PY -m backend.pipeline.transcribir "$LOTE" >> "$LOTE/salida/transcribir.log" 2>&1 || codigo=$?
            ;;
        analisis)
            $PY -m backend.pipeline.analizar "$LOTE" --modelo "$LLM" >> "$LOTE/salida/analizar.log" 2>&1 || codigo=$?
            liberar_gpu
            ;;
        *) echo "etapa desconocida: $etapa" >&2; codigo=2 ;;
    esac
done
echo "$codigo" > "$LOTE/salida/terminado"
