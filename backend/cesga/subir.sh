#!/bin/bash
# Se ejecuta en ESTE PC. Copia al CESGA el código y los modelos de Hugging Face y
# torch que ya están descargados aquí, para que el cluster no necesite token de
# Hugging Face (pyannote es un modelo con condiciones de uso). Se puede repetir:
# rsync solo manda lo que cambia.
#
#   bash backend/cesga/subir.sh
#   ssh cesga 'bash $STORE/nfm/codigo/backend/cesga/preparar_entorno.sh'
set -euo pipefail
PROJECT_ROOT=$(cd "$(dirname "$0")/../.." && pwd)
REMOTE_HOST=${NFM_CESGA_HOST:-cesga}
REMOTE_DIR=${NFM_CESGA_DIR:-$(ssh -o BatchMode=yes "$REMOTE_HOST" 'echo $STORE/nfm')}
HF_HUB_DIR=${HF_HOME:-$HOME/.cache/huggingface}/hub
TORCH_DIR=${TORCH_HOME:-$HOME/.cache/torch}
# large-v3-turbo de whisperx es este repositorio de faster-whisper.
MODELS=(models--mobiuslabsgmbh--faster-whisper-large-v3-turbo models--pyannote--speaker-diarization-community-1)
ALIGNMENT_MODEL_PATH=hub/checkpoints/wav2vec2_voxpopuli_base_10k_asr_es.pt

for model in "${MODELS[@]}"; do
    [ -d "$HF_HUB_DIR/$model" ] || { echo "Falta $HF_HUB_DIR/$model: descárgalo antes en este PC" >&2; exit 1; }
done
[ -f "$TORCH_DIR/$ALIGNMENT_MODEL_PATH" ] || { echo "Falta $TORCH_DIR/$ALIGNMENT_MODEL_PATH" >&2; exit 1; }

ssh -o BatchMode=yes "$REMOTE_HOST" "mkdir -p $REMOTE_DIR/codigo $REMOTE_DIR/hf/hub $REMOTE_DIR/torch/hub/checkpoints"
echo "== código -> $REMOTE_HOST:$REMOTE_DIR/codigo"
# Solo lo que corre en el cluster; el resto (audios de prueba, orquestador) se queda aquí.
rsync -a --delete --delete-excluded --exclude __pycache__/ \
    --include "/cesga/***" --include "/pipeline/***" --exclude "*" \
    "$PROJECT_ROOT/backend/" "$REMOTE_HOST:$REMOTE_DIR/codigo/backend/"
echo "== modelos -> $REMOTE_HOST:$REMOTE_DIR/hf y $REMOTE_DIR/torch"
for model in "${MODELS[@]}"; do
    rsync -a --partial "$HF_HUB_DIR/$model" "$REMOTE_HOST:$REMOTE_DIR/hf/hub/"
done
rsync -a --partial "$TORCH_DIR/$ALIGNMENT_MODEL_PATH" "$REMOTE_HOST:$REMOTE_DIR/torch/hub/checkpoints/"
echo "Listo. Ahora: ssh $REMOTE_HOST 'bash $REMOTE_DIR/codigo/backend/cesga/preparar_entorno.sh'"
