#!/bin/bash
#SBATCH -J nfm-analizar
#SBATCH -p viz
#SBATCH --gres=gpu:t4:1
#SBATCH -c 8
#SBATCH --mem=32G
#SBATCH -t 08:00:00
# Lo lanza el orquestador detrás del de transcripción (afterany: también analiza
# lo que dio tiempo a transcribir si aquel se quedó sin tiempo).
set -euo pipefail
source "$NFM_DIR/codigo/backend/cesga/entorno.sh"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
hasta=$(( $(date +%s) + 8 * 3600 - 600 ))
# El job arranca su propio ollama en un puerto libre (NFM_OLLAMA_ARRANCAR=1).
python -m backend.pipeline.analizar "$LOTE" --modelo "${NFM_LLM:-qwen3:14b}" --hasta "$hasta"
