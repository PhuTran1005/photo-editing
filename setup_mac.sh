#!/bin/bash
# Local Portrait Studio: one-time setup on macOS.
# Needs the internet ONCE to download Python packages. The app itself never connects.
set -euo pipefail
cd "$(dirname "$0")"

bold() { printf "\033[1m%s\033[0m\n" "$1"; }
bold "Local Portrait Studio · one-time setup"
echo "Downloads Python packages into ./.venv (about 1 GB). Nothing is installed system-wide."
echo

ARCH="$(uname -m)"
if [[ "$(uname)" != "Darwin" ]]; then
  echo "Note: this script targets macOS; continuing anyway on $(uname)."
fi

# Find Python 3.10 - 3.13 (Homebrew or python.org). macOS's built-in 3.9 is too old.
PY=""
for c in python3.12 python3.11 python3.13 python3.10 python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if command -v "$c" >/dev/null 2>&1; then
    v=$("$c" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true)
    case "$v" in 3.10|3.11|3.12|3.13) PY="$(command -v "$c")"; break ;; esac
  fi
done
if [[ -z "$PY" ]]; then
  echo "Python 3.10-3.13 is required."
  echo "Install it with Homebrew:  brew install python@3.12"
  echo "or from https://www.python.org/downloads/macos/ , then run this script again."
  exit 1
fi
echo "Using $PY ($("$PY" --version 2>&1))"

if [[ ! -d .venv ]]; then
  "$PY" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
export HF_HUB_DISABLE_TELEMETRY=1 PIP_DISABLE_PIP_VERSION_CHECK=1
python -m pip install --upgrade pip wheel
python -m pip install -r requirements.txt

if [[ "$ARCH" == "arm64" ]]; then
  python -m pip install -r requirements-ai.txt
else
  echo
  echo "Intel Mac detected. PyTorch's last Intel-macOS release (2.2.2, CPU only) will be used."
  echo "Generation will be slow (several minutes per image). Apple Silicon is strongly recommended."
  python -m pip install "torch==2.2.2" "numpy<2" "transformers<4.46" "diffusers<0.32" accelerate safetensors huggingface_hub
fi

echo
bold "Checking the installation…"
python - <<'EOF'
import PySide6, cv2, numpy, PIL
print(f"  PySide6 {PySide6.__version__} · OpenCV {cv2.__version__} · NumPy {numpy.__version__} · Pillow {PIL.__version__}")
try:
    import torch, diffusers
    mps = bool(getattr(torch.backends, "mps", None)) and torch.backends.mps.is_available()
    print(f"  PyTorch {torch.__version__} · diffusers {diffusers.__version__} · Apple GPU (MPS): {'yes' if mps else 'no'}")
except Exception as exc:
    print("  AI libraries could not be imported:", exc)
EOF
chmod +x run.sh install_model.sh "Local Portrait Studio.command" scripts/make_app.sh 2>/dev/null || true
echo
bold "Setup complete."
echo "Next (still online, once):  ./install_model.sh      # ~2.7 GB inpainting model"
echo "Then, offline any time:     ./run.sh                # or double-click 'Local Portrait Studio.command'"
echo "Optional:                   ./scripts/make_app.sh   # builds 'Local Portrait Studio.app' for Finder/Dock"
