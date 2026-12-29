#!/bin/bash
# Ejecuta los jobs de un lote en esta máquina, sin Slurm.
#   backend/pipeline/lote.sh LOTE transcribir analizar
# Deja el código de salida en LOTE/salida/terminado.
set -uo pipefail
LOTE=$(realpath "$1"); shift
cd "$(dirname "$0")/../.."
mkdir -p "$LOTE/salida"
rm -f "$LOTE/salida/terminado"

liberar_gpu() {  # Whisper y Qwen no caben a la vez en 12 GB
    ollama stop "${NFM_LLM:-qwen3:14b}" >/dev/null 2>&1 || true
}

codigo=0
liberar_gpu
for job in "$@"; do
    .venv/bin/python -m "backend.pipeline.$job" "$LOTE" >> "$LOTE/salida/$job.log" 2>&1 || codigo=$?
done
liberar_gpu
echo "$codigo" > "$LOTE/salida/terminado"
