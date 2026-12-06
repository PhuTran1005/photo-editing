#!/usr/bin/env python3
"""One-time, ONLINE model download for developers (end users use the in-app Setup Assistant).

    python scripts/install_model.py                 # default model (Stable Diffusion 1.5 Inpainting)
    python scripts/install_model.py --model sdxl    # higher quality, larger
    python scripts/install_model.py --list

Same downloader as the Setup Assistant: resumable, verified against Hugging Face's SHA-256 checksums,
writes lps_manifest.json, installs into ~/LocalPortraitStudio/Models/<name>/.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from portrait_studio.downloader import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
