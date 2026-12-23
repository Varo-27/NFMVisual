#!/bin/bash
# Entorno de los jobs en el CESGA. Lo cargan transcribir.sbatch y analizar.sbatch.
# NFM_DIR es la carpeta preparada por preparar_entorno.sh (por defecto $STORE/nfm).
NFM_DIR=${NFM_DIR:-$STORE/nfm}

export HF_HOME=$NFM_DIR/hf
export TORCH_HOME=$NFM_DIR/torch
export HF_HUB_OFFLINE=1          # los nodos no descargan nada: todo está en $NFM_DIR
export TRANSFORMERS_OFFLINE=1
export OLLAMA_MODELS=$NFM_DIR/ollama/modelos
# Ollama viene instalado en el CESGA. Si es un módulo, NFM_OLLAMA_MODULO=<nombre>.
[ -n "${NFM_OLLAMA_MODULO:-}" ] && module load "$NFM_OLLAMA_MODULO"
export NFM_OLLAMA_BIN=$(command -v ollama)
export NFM_OLLAMA_ARRANCAR=1
export PATH=$NFM_DIR/venv/bin:$NFM_DIR/bin:$PATH   # bin/ffmpeg es estático
