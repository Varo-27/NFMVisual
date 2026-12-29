#!/bin/bash
#SBATCH -p viz
#SBATCH --gres=gpu:t4:1
#SBATCH -c 8
#SBATCH --mem=32G
#SBATCH -t 08:00:00
# Corre un job del pipeline (transcribir o analizar) sobre un lote. Lo lanza el
# orquestador con --export=BATCH_DIR=...,NFM_DIR=... y --chdir=$NFM_DIR/codigo; NFM_DIR es
# la carpeta que prepara preparar_entorno.sh.
set -euo pipefail

export HF_HOME=$NFM_DIR/hf
export TORCH_HOME=$NFM_DIR/torch
export HF_HUB_OFFLINE=1          # todo está ya en $NFM_DIR: los jobs no descargan nada
export TRANSFORMERS_OFFLINE=1
export OLLAMA_MODELS=$NFM_DIR/ollama/modelos
export OLLAMA_TMPDIR=${TMPDIR:-/tmp}   # lo recomienda el módulo del CESGA
export NFM_OLLAMA_ARRANCAR=1    # cada job arranca su propio ollama en un puerto libre
export NFM_EMBEDDINGS_GPU=1     # en la T4 (16 GB) caben Qwen3-14B y el modelo de embeddings
module load cesga/2020 ollama/0.12.9
export PATH=$NFM_DIR/venv/bin:$NFM_DIR/bin:$PATH   # bin/ffmpeg es estático

nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
# Deja de empezar episodios 10 minutos antes del límite de 8 h.
deadline=$(( $(date +%s) + 8 * 3600 - 600 ))
python -m "backend.pipeline.$1" "$BATCH_DIR" --hasta "$deadline"
