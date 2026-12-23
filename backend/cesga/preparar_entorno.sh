#!/bin/bash
# Prepara $STORE/nfm en el CESGA: Python, dependencias y modelos.
# Ollama ya viene instalado en el CESGA: solo se descargan los modelos.
# Se ejecuta UNA vez en el nodo de login (tiene internet; los nodos de cálculo no).
#
#   HF_TOKEN=... bash preparar_entorno.sh
#
# HF_TOKEN: token de Hugging Face con las condiciones de
# pyannote/speaker-diarization-community-1 aceptadas. No se guarda en ningún sitio.
set -euo pipefail
NFM_DIR=${NFM_DIR:-$STORE/nfm}
LLM=${NFM_LLM:-qwen3:14b}
EMBEDDINGS=${NFM_EMBEDDINGS:-qwen3-embedding:0.6b}
WHISPER=${NFM_WHISPER:-large-v3-turbo}
mkdir -p "$NFM_DIR"/{bin,hf,torch,ollama/modelos,codigo}
cd "$NFM_DIR"

echo "== uv y Python 3.12 (uv lo descarga; no hace falta módulo)"
if [ ! -x bin/uv ]; then
    curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$NFM_DIR/bin" INSTALLER_NO_MODIFY_PATH=1 sh
fi
[ -d venv ] || bin/uv venv --python 3.12 venv
bin/uv pip install --python venv/bin/python "whisperx==3.8.6" "requests>=2.32" "numpy" "imageio-ffmpeg"
# ffmpeg estático: no depende de cómo se llame el módulo en el cluster.
ln -sf "$(venv/bin/python -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')" bin/ffmpeg

echo "== modelos $LLM y $EMBEDDINGS"
[ -n "${NFM_OLLAMA_MODULO:-}" ] && module load "$NFM_OLLAMA_MODULO"
command -v ollama >/dev/null || { echo "No encuentro ollama: define NFM_OLLAMA_MODULO" >&2; exit 1; }
# Los modelos van a $STORE: en $HOME (20 GB) no caben con holgura.
export OLLAMA_MODELS=$NFM_DIR/ollama/modelos OLLAMA_HOST=127.0.0.1:$(( 20000 + RANDOM % 20000 ))
ollama serve >/dev/null 2>&1 &
pid=$!
sleep 5
ollama pull "$LLM"
ollama pull "$EMBEDDINGS"
kill $pid

echo "== Whisper $WHISPER, alineador y pyannote"
PATH=$NFM_DIR/bin:$PATH HF_HOME=$NFM_DIR/hf TORCH_HOME=$NFM_DIR/torch venv/bin/python - <<EOF
import os, whisperx
from whisperx.diarize import DiarizationPipeline
whisperx.load_model("$WHISPER", "cpu", compute_type="int8", language="es")
whisperx.load_align_model("es", "cpu")
DiarizationPipeline(token=os.environ["HF_TOKEN"], device="cpu")
print("modelos descargados")
EOF
echo "Listo. Comprueba con: sbatch --test-only -p viz --gres=gpu:t4:1 $NFM_DIR/codigo/backend/cesga/transcribir.sbatch"
