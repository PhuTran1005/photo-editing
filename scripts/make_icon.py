#!/usr/bin/env python3
"""Render the app icon into a macOS .iconset folder (then: iconutil -c icns AppIcon.iconset)."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QGuiApplication  # noqa: E402

from portrait_studio.ui.icons import app_icon_pixmap  # noqa: E402

SIZES = [(16, 1), (16, 2), (32, 1), (32, 2), (128, 1), (128, 2), (256, 1), (256, 2), (512, 1), (512, 2)]


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "AppIcon.iconset")
    out.mkdir(parents=True, exist_ok=True)
    app = QGuiApplication(sys.argv[:1])  # noqa: F841 - needed for QPixmap
    for size, scale in SIZES:
        name = f"icon_{size}x{size}{'@2x' if scale == 2 else ''}.png"
        app_icon_pixmap(size * scale).save(str(out / name))
    print(f"Wrote {len(SIZES)} icon images to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
