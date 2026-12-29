#!/bin/bash
# Prepara $STORE/nfm en el CESGA: Python, dependencias y modelos. Se ejecuta en el
# nodo de login después de backend/cesga/subir.sh (que copia código y modelos desde
# un PC). Se puede repetir: lo que ya está no se vuelve a hacer.
#
#   ssh cesga 'bash $STORE/nfm/codigo/backend/cesga/preparar_entorno.sh'
#
# Si los modelos de Hugging Face no se copiaron, se pueden descargar pasando
# HF_TOKEN (token con las condiciones de pyannote/speaker-diarization-community-1
# aceptadas). No se guarda en ningún sitio.
set -euo pipefail
NFM_DIR=${NFM_DIR:-$STORE/nfm}
LLM_MODEL=${NFM_LLM:-qwen3:14b}
EMBEDDING_MODEL=${NFM_EMBEDDINGS:-qwen3-embedding:0.6b}
WHISPER_MODEL=${NFM_WHISPER:-large-v3-turbo}
CESGA_SCRIPTS_DIR=$NFM_DIR/codigo/backend/cesga
mkdir -p "$NFM_DIR"/{bin,hf,torch,ollama/modelos,cache}
cd "$NFM_DIR"
# Caché de uv en $STORE: no gasta $HOME y, en el mismo disco que el venv, enlaza en vez de copiar.
export UV_CACHE_DIR=$NFM_DIR/cache/uv UV_PYTHON_INSTALL_DIR=$NFM_DIR/python

echo "== uv y Python 3.12 (uv lo descarga; no hace falta módulo)"
if [ ! -x bin/uv ]; then
    curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$NFM_DIR/bin" INSTALLER_NO_MODIFY_PATH=1 sh
fi
[ -d venv ] || bin/uv venv --python 3.12 venv
# Mismas versiones que en local (restricciones.txt sale de uv.lock).
bin/uv pip install --python venv/bin/python -c "$CESGA_SCRIPTS_DIR/restricciones.txt" \
    "whisperx==3.8.6" requests numpy imageio-ffmpeg
# ffmpeg estático: no depende de los módulos del cluster.
ln -sf "$(venv/bin/python -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')" bin/ffmpeg

echo "== Ollama: $LLM_MODEL y $EMBEDDING_MODEL"
module load cesga/2020 ollama/0.12.9
command -v ollama >/dev/null || { echo "No encuentro ollama tras cargar su módulo" >&2; exit 1; }
# Los modelos van a $STORE: en $HOME (20 GB) no caben con holgura.
export OLLAMA_MODELS=$NFM_DIR/ollama/modelos OLLAMA_HOST=127.0.0.1:$(( 20000 + RANDOM % 20000 ))
ollama serve >"$NFM_DIR/ollama/serve-preparar.log" 2>&1 &
ollama_pid=$!
# Que no quede un ollama suelto en el nodo de login si algo falla.
trap 'kill $ollama_pid 2>/dev/null || true' EXIT
for _ in $(seq 60); do ollama list >/dev/null 2>&1 && break; sleep 1; done
ollama pull "$LLM_MODEL"
ollama pull "$EMBEDDING_MODEL"
ollama list
kill $ollama_pid; wait $ollama_pid 2>/dev/null || true
trap - EXIT

echo "== Whisper $WHISPER_MODEL, alineador y pyannote"
if [ -z "${HF_TOKEN:-}" ]; then
    # Sin token: comprobar que los modelos copiados cargan sin conexión, como en los jobs.
    export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
fi
PATH=$NFM_DIR/bin:$PATH HF_HOME=$NFM_DIR/hf TORCH_HOME=$NFM_DIR/torch venv/bin/python - <<EOF
import os, whisperx
from whisperx.diarize import DiarizationPipeline
whisperx.load_model("$WHISPER_MODEL", "cpu", compute_type="int8", language="es")
whisperx.load_align_model("es", "cpu")
DiarizationPipeline(token=os.environ.get("HF_TOKEN"), device="cpu")
print("modelos listos")
EOF
echo "Listo."
