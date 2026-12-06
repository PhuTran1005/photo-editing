#!/bin/bash
# One-time, ONLINE download of an inpainting model into ~/LocalPortraitStudio/Models.
#   ./install_model.sh                        # default: Stable Diffusion 1.5 Inpainting (~2.7 GB, 512 px)
#   ./install_model.sh --model dreamshaper8   # DreamShaper 8 Inpainting (photorealistic SD 1.5 fine-tune)
#   ./install_model.sh --model sdxl           # SDXL Inpainting (~6.9 GB, 1024 px, 16 GB+ RAM)
#   ./install_model.sh --list
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python ]]; then
  echo "Run ./setup_mac.sh first."
  exit 1
fi
HF_HUB_DISABLE_TELEMETRY=1 exec .venv/bin/python scripts/install_model.py "$@"
