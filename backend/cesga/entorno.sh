#!/bin/bash
# Entorno de los jobs en el CESGA. Lo cargan transcribir.sbatch y analizar.sbatch.
# NFM_DIR es la carpeta preparada por preparar_entorno.sh (por defecto $STORE/nfm).
NFM_DIR=${NFM_DIR:-$STORE/nfm}

export HF_HOME=$NFM_DIR/hf
export TORCH_HOME=$NFM_DIR/torch
export HF_HUB_OFFLINE=1          # todo está ya en $NFM_DIR: los jobs no descargan nada
export TRANSFORMERS_OFFLINE=1
export OLLAMA_MODELS=$NFM_DIR/ollama/modelos
export OLLAMA_TMPDIR=${TMPDIR:-/tmp}   # lo recomienda el módulo del CESGA
# Ollama es un módulo del CESGA. Sin comillas: son dos módulos separados por espacio.
module load ${NFM_OLLAMA_MODULO:-cesga/2020 ollama/0.12.9}
export NFM_OLLAMA_BIN=$(command -v ollama)
export NFM_OLLAMA_ARRANCAR=1
export NFM_EMBEDDINGS_GPU=1     # en la T4 (16 GB) caben Qwen3-14B y el modelo de embeddings
export PATH=$NFM_DIR/venv/bin:$NFM_DIR/bin:$PATH   # bin/ffmpeg es estático
