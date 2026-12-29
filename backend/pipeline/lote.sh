#!/bin/bash
# Ejecuta los jobs de un lote en esta máquina, sin Slurm.
#   backend/pipeline/lote.sh LOTE transcribir analizar
# Deja el código de salida en LOTE/salida/terminado.
set -uo pipefail
BATCH_DIR=$(realpath "$1"); shift
cd "$(dirname "$0")/../.."
mkdir -p "$BATCH_DIR/salida"
rm -f "$BATCH_DIR/salida/terminado"

free_gpu() {  # Whisper y Qwen no caben a la vez en 12 GB
    ollama stop "${NFM_LLM:-qwen3:14b}" >/dev/null 2>&1 || true
}

exit_code=0
free_gpu
for job in "$@"; do
    .venv/bin/python -m "backend.pipeline.$job" "$BATCH_DIR" >> "$BATCH_DIR/salida/$job.log" 2>&1 || exit_code=$?
done
free_gpu
echo "$exit_code" > "$BATCH_DIR/salida/terminado"
