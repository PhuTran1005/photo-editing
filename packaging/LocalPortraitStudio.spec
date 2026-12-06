# -*- mode: python ; coding: utf-8 -*-
# PyInstaller recipe for the self-contained app. Used by packaging/macos/build_dmg.sh on a Mac
# (produces "Local Portrait Studio.app"); the same recipe builds a folder app on Linux for testing.
#
#   pyinstaller packaging/LocalPortraitStudio.spec --noconfirm
#
# Environment (optional, set by build_dmg.sh):
#   LPS_ICNS                path to AppIcon.icns
#   LPS_CODESIGN_IDENTITY   "Developer ID Application: ..." (default: ad-hoc signature)

import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).resolve().parent          # noqa: F821 - provided by PyInstaller
sys.path.insert(0, str(ROOT))
from portrait_studio import APP_NAME, __version__  # noqa: E402

IS_MAC = sys.platform == "darwin"

# Optional backends and test code that diffusers/transformers reference but this app never uses.
SKIP = ("flax", "onnx", "_jax", "tensorflow", "_tf_", "openvino", "torch_npu", "mindspore", "paddle", ".tests",
        "deepspeed", "bitsandbytes", "gguf", "quanto", "torchao", "nunchaku", "k_diffusion", "invisible_watermark")


def keep(name: str) -> bool:
    return not any(s in name for s in SKIP)


hiddenimports = collect_submodules("portrait_studio")
# diffusers and transformers import pipeline/model classes lazily by name, which static analysis
# can't see: collect what loading SD 1.5 / SDXL inpainting checkpoints needs.
hiddenimports += collect_submodules("diffusers", filter=keep)
hiddenimports += collect_submodules("transformers.models.clip", filter=keep)
hiddenimports += collect_submodules("transformers.models.segformer", filter=keep)   # portrait analysis
hiddenimports += ["safetensors.torch", "accelerate", "certifi", "pillow_heif"]

datas = collect_data_files("cv2", includes=["data/*.xml"])       # Haar face detector
datas += collect_data_files("certifi")
datas += collect_data_files("diffusers", includes=["**/*.json"])
for pkg in ("diffusers", "transformers", "torch", "accelerate", "safetensors", "huggingface_hub", "tokenizers",
            "numpy", "Pillow", "tqdm", "regex", "requests", "packaging", "filelock", "pyyaml", "certifi",
            "pillow_heif", "PySide6", "opencv-python-headless"):
    try:
        datas += copy_metadata(pkg)
    except Exception:
        pass

excludes = ["tkinter", "matplotlib", "IPython", "jupyter", "notebook", "pytest", "torchvision", "torchaudio",
            "tensorflow", "jax", "flax", "onnxruntime", "pandas", "scipy.spatial.tests",
            "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick", "PySide6.Qt3DCore",
            "PySide6.Qt3DRender", "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtMultimedia", "PySide6.QtPdf",
            "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtBluetooth", "PySide6.QtNetworkAuth",
            "PySide6.QtPositioning", "PySide6.QtSensors", "PySide6.QtSerialPort", "PySide6.QtWebSockets"]

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT)],
    hiddenimports=hiddenimports,
    datas=datas,
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="LocalPortraitStudio",
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=os.environ.get("LPS_CODESIGN_IDENTITY") or None,
    entitlements_file=str(ROOT / "packaging" / "macos" / "entitlements.plist") if IS_MAC else None,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="LocalPortraitStudio")

if IS_MAC:
    usage = "Local Portrait Studio opens the photo you choose and saves exports where you choose. Nothing is uploaded."
    app = BUNDLE(
        coll,
        name=f"{APP_NAME}.app",
        icon=os.environ.get("LPS_ICNS"),
        bundle_identifier="edu.ai618.team5.localportraitstudio",
        version=__version__,
        info_plist={
            "CFBundleName": APP_NAME,
            "CFBundleDisplayName": APP_NAME,
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            "LSMinimumSystemVersion": "12.0",
            "LSApplicationCategoryType": "public.app-category.photography",
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,          # follow Light/Dark appearance
            "NSHumanReadableCopyright": "AI618 Team 5 · runs entirely on this Mac",
            "NSDesktopFolderUsageDescription": usage,
            "NSDocumentsFolderUsageDescription": usage,
            "NSDownloadsFolderUsageDescription": usage,
            "NSRemovableVolumesUsageDescription": usage,
            "CFBundleDocumentTypes": [{
                "CFBundleTypeName": "Image",
                "CFBundleTypeRole": "Viewer",
                "LSHandlerRank": "Alternate",
                "LSItemContentTypes": ["public.jpeg", "public.png", "public.heic", "org.webmproject.webp",
                                       "public.tiff"],
            }],
        },
    )
