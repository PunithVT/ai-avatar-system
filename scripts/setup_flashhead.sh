#!/usr/bin/env bash
# Install SoulX-FlashHead Lite as an optional avatar engine.
#
#   bash scripts/setup_flashhead.sh
#
# In Docker, run it inside the backend container (backend/models is mounted,
# so what it installs survives the container):
#
#   docker compose exec -T -e BACKEND_DIR=/app backend bash -s < scripts/setup_flashhead.sh
#
# HARDWARE: an NVIDIA GPU with about 9 GB of free VRAM; upstream measures
# real-time speed on an RTX 4090. DISK: about 16 GB.
#
# It gets its own virtualenv (models/SoulX-FlashHead/venv). It needs torch 2.7
# and MuseTalk needs 2.2, so sharing the backend's would break the default.
set -euo pipefail

if [ -z "${BACKEND_DIR:-}" ]; then
  BACKEND_DIR="$(cd "$(dirname "$0")/.." && pwd)/backend"
fi
FLASH_DIR="$BACKEND_DIR/models/SoulX-FlashHead"
PYTHON="$FLASH_DIR/venv/bin/python"

# flashhead_worker.py uses upstream's internals, so the versions are fixed.
# After changing one, run a real sentence through the engine.
CODE_REV=8ca0f753181ec972eb6eff8455638f0878a74317
MODEL_REV=74d81686a7bd750b276ec1ade295bc4077c5868a
WAV2VEC_REV=22aad52d435eb6dbaf354bdad9b0da84ce7d6156

echo "=== SoulX-FlashHead Lite Setup ==="
echo "Target : $FLASH_DIR"
echo ""
echo "LICENCE: FlashHead is Apache-2.0, but the Lite model decodes with the"
echo "LTX-Video 0.9 VAE, whose own licence appears to allow research use only."
echo "Settle that before using this engine commercially:"
echo "  https://github.com/Soul-AILab/SoulX-FlashHead/issues/88"
echo ""

# Before the download, not after it.
echo "[1/4] Checking hardware..."
if ! command -v nvidia-smi >/dev/null 2>&1 || ! nvidia-smi -L >/dev/null 2>&1; then
  echo "ERROR: no NVIDIA GPU detected. FlashHead cannot run without one." >&2
  echo "       Stay on AVATAR_ENGINE=musetalk or simple." >&2
  exit 1
fi
VRAM_MB="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -n1 | tr -d ' ')"
echo "      $(nvidia-smi --query-gpu=name --format=csv,noheader | head -n1): ${VRAM_MB} MB"
if [ "$VRAM_MB" -lt 10000 ]; then
  echo "ERROR: ${VRAM_MB} MB of VRAM is not enough; FlashHead Lite uses about 9 GB." >&2
  exit 1
fi
if ! command -v cc >/dev/null 2>&1 && ! command -v gcc >/dev/null 2>&1; then
  echo "      NOTE: no C compiler. FlashHead will run, but slower: install gcc."
fi

echo "[2/4] Fetching the code..."
mkdir -p "$FLASH_DIR"
if [ ! -d "$FLASH_DIR/.git" ]; then
  git -C "$FLASH_DIR" init -q
  git -C "$FLASH_DIR" remote add origin https://github.com/Soul-AILab/SoulX-FlashHead.git
fi
git -C "$FLASH_DIR" fetch -q --depth 1 origin "$CODE_REV"
git -C "$FLASH_DIR" checkout -q "$CODE_REV"

echo "[3/4] Installing Python packages into its own environment..."
if ! "$PYTHON" -c "" 2>/dev/null; then
  if command -v uv >/dev/null 2>&1; then
    uv venv -q --clear --seed --python 3.11 "$FLASH_DIR/venv"
  elif command -v python3.11 >/dev/null 2>&1; then
    python3.11 -m venv --clear "$FLASH_DIR/venv"
  else
    echo "ERROR: Python 3.11 not found. Install it, or uv (https://docs.astral.sh/uv/)." >&2
    exit 1
  fi
fi
# Upstream's requirements.txt also lists its demo UI and training tools; this
# is what inference imports.
"$PYTHON" -m pip install -q torch==2.7.1 torchvision==0.22.1 \
  --index-url https://download.pytorch.org/whl/cu128
"$PYTHON" -m pip install -q "numpy<2.4" diffusers==0.36.0 \
  transformers==4.57.3 accelerate==1.12.0 xfuser==0.4.5 einops==0.8.2 \
  loguru==0.8.0 pyyaml==6.0.5 pillow==13.0.0 safetensors==0.8.0 pyloudnorm==0.2.0

echo "[4/4] Downloading weights (about 8 GB)..."
"$PYTHON" - "$FLASH_DIR/models" "$MODEL_REV" "$WAV2VEC_REV" <<'PYEOF'
import sys

from huggingface_hub import snapshot_download

target, model_rev, wav2vec_rev = sys.argv[1:]
snapshot_download(
    "Soul-AILab/SoulX-FlashHead-1_3B",
    revision=model_rev,
    local_dir=f"{target}/SoulX-FlashHead-1_3B",
    # Not the Pro model: another 6.5 GB this engine does not use.
    allow_patterns=["*.json", "README.md", "Model_Lite/*", "VAE_LTX/*"],
    ignore_patterns=["Model_Pro/*"],
)
snapshot_download(
    "facebook/wav2vec2-base-960h",
    revision=wav2vec_rev,
    local_dir=f"{target}/wav2vec2-base-960h",
    allow_patterns=["*.json", "model.safetensors"],
)
PYEOF

echo ""
echo "Checking that it imports and sees the GPU..."
(cd "$FLASH_DIR" && PYTHONPATH="$FLASH_DIR" "$PYTHON" -c "
import sys, types
import torch
assert torch.cuda.is_available(), 'this torch build cannot use the GPU (driver too old for CUDA 12.8?)'
# The face-crop step is left out, as in flashhead_worker.py.
facecrop = types.ModuleType('flash_head.utils.facecrop')
facecrop.process_image = None
sys.modules[facecrop.__name__] = facecrop
import flash_head.inference, flash_head.ltx_video.ltx_vae
")

cat <<'DONE'

=== Done ===

Turn it on in .env, then restart the backend:

    AVATAR_ENGINE=flashhead

The first start takes several minutes while the models compile. /health shows
"flashhead (worker ready)" when it is usable, and "lipsync_fps" after the first
reply: it has to stay above 25 for live conversation.
DONE
