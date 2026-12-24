#!/bin/bash
# Se ejecuta en ESTE PC. Copia al CESGA el código y los modelos de Hugging Face y
# torch que ya están descargados aquí, para que el cluster no necesite token de
# Hugging Face (pyannote es un modelo con condiciones de uso). Se puede repetir:
# rsync solo manda lo que cambia.
#
#   bash backend/cesga/subir.sh
#   ssh cesga 'bash $STORE/nfm/codigo/backend/cesga/preparar_entorno.sh'
set -euo pipefail
RAIZ=$(cd "$(dirname "$0")/../.." && pwd)
HOST=${NFM_CESGA_HOST:-cesga}
DIR=${NFM_CESGA_DIR:-$(ssh -o BatchMode=yes "$HOST" 'echo $STORE/nfm')}
HUB=${HF_HOME:-$HOME/.cache/huggingface}/hub
TORCH=${TORCH_HOME:-$HOME/.cache/torch}
# large-v3-turbo de whisperx es este repositorio de faster-whisper.
MODELOS=(models--mobiuslabsgmbh--faster-whisper-large-v3-turbo models--pyannote--speaker-diarization-community-1)
ALINEADOR=hub/checkpoints/wav2vec2_voxpopuli_base_10k_asr_es.pt

for m in "${MODELOS[@]}"; do
    [ -d "$HUB/$m" ] || { echo "Falta $HUB/$m: descárgalo antes en este PC" >&2; exit 1; }
done
[ -f "$TORCH/$ALINEADOR" ] || { echo "Falta $TORCH/$ALINEADOR" >&2; exit 1; }

ssh -o BatchMode=yes "$HOST" "mkdir -p $DIR/codigo $DIR/hf/hub $DIR/torch/hub/checkpoints"
echo "== código -> $HOST:$DIR/codigo"
# Solo lo que corre en el cluster; el resto (audios de prueba, orquestador) se queda aquí.
rsync -a --delete --delete-excluded --exclude __pycache__/ \
    --include "/cesga/***" --include "/pipeline/***" --exclude "*" \
    "$RAIZ/backend/" "$HOST:$DIR/codigo/backend/"
echo "== modelos -> $HOST:$DIR/hf y $DIR/torch"
for m in "${MODELOS[@]}"; do
    rsync -a --partial "$HUB/$m" "$HOST:$DIR/hf/hub/"
done
rsync -a --partial "$TORCH/$ALINEADOR" "$HOST:$DIR/torch/hub/checkpoints/"
echo "Listo. Ahora: ssh $HOST 'bash $DIR/codigo/backend/cesga/preparar_entorno.sh'"
