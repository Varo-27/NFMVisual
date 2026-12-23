#!/bin/bash
#SBATCH -J nfm-transcribir
#SBATCH -p viz
#SBATCH --gres=gpu:t4:1
#SBATCH -c 8
#SBATCH --mem=32G
#SBATCH -t 08:00:00
# Lo lanza el orquestador con --export=LOTE=...,NFM_DIR=... y --chdir=$NFM_DIR/codigo.
set -euo pipefail
source "$NFM_DIR/codigo/backend/cesga/entorno.sh"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
# Deja de empezar episodios 10 minutos antes del límite de 8 h.
hasta=$(( $(date +%s) + 8 * 3600 - 600 ))
python -m backend.pipeline.transcribir "$LOTE" --modelo "${NFM_WHISPER:-large-v3-turbo}" --hasta "$hasta"
