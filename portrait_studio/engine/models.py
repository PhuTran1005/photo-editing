"""Find and validate locally installed inpainting checkpoints without importing torch.

A valid model is a diffusers-format folder (``model_index.json`` plus component
sub-folders) whose UNet is inpainting-native (9 input channels). Base
text-to-image checkpoints are rejected with an explanation, because masked
editing with them is unreliable.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

MANIFEST = "lps_manifest.json"
WEIGHT_SUFFIXES = (".safetensors", ".bin")
WEIGHTED_COMPONENTS = {"unet", "vae", "text_encoder", "text_encoder_2", "safety_checker", "image_encoder"}

KNOWN_MODELS = {
    # key: (repo id, display name, approx download, note)
    "sd15": ("stable-diffusion-v1-5/stable-diffusion-inpainting", "Stable Diffusion 1.5 Inpainting",
             "2.7 GB", "Official Stable Diffusion inpainting checkpoint (Rombach et al., 2022). 512 px. Default."),
    "dreamshaper8": ("Lykon/dreamshaper-8-inpainting", "DreamShaper 8 Inpainting",
                     "2.7 GB", "Photorealistic SD 1.5 fine-tune. 512 px."),
    "sdxl": ("diffusers/stable-diffusion-xl-1.0-inpainting-0.1", "SDXL 1.0 Inpainting 0.1",
             "6.9 GB", "Highest quality, 1024 px. Needs 16 GB+ unified memory; slower."),
}
DEFAULT_MODEL = "sd15"
DEFAULT_FOLDER = KNOWN_MODELS[DEFAULT_MODEL][0].split("/")[-1]

# Small helper model installed next to the editing model: pixel-accurate face/hair/clothes/background
# labels for smart selection and precise face protection.
PARSER_KEY = "faceparse"
PARSER_FOLDER = "face-parsing"
HELPER_MODELS = {
    PARSER_KEY: ("jonathandinu/face-parsing", "Portrait analysis (face parsing)", "0.3 GB",
                 "SegFormer-B5 fine-tuned on CelebAMask-HQ. Licensed for non-commercial research and educational "
                 "use only."),
}


def find_parser(models_dir: Path) -> Path | None:
    """The installed (or built-in) portrait-parsing model folder, if any."""
    roots = [Path(models_dir)]
    bundled = bundled_models_dir()
    if bundled is not None:
        roots.append(bundled)
    for root in roots:
        p = root / PARSER_FOLDER
        if (p / "config.json").exists() and any(p.glob("*.safetensors")):
            return p
    return None


@dataclass
class ModelCheck:
    path: str
    ok: bool = False
    name: str = ""
    pipeline_class: str = ""
    family: str = "unknown"          # sd15 | sd2 | sdxl | unknown
    native_res: int = 512
    size_bytes: int = 0
    variant: str | None = None
    has_safety_checker: bool = False
    repo_id: str | None = None
    license: str | None = None
    manifest: bool = False
    builtin: bool = False            # shipped inside the app bundle (read-only)
    installed_at: str | None = None
    installed_by: str | None = None
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return f"{self.name} · {self.native_res}×{self.native_res}"


def _json(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def discover_models(models_dir: Path) -> list[Path]:
    root = Path(models_dir)
    if not root.is_dir():
        return []
    # Hidden folders are in-progress downloads/copies and are never offered as models. The default model comes
    # first, so it is the one used when several are installed and none was chosen.
    return sorted((p for p in root.iterdir()
                   if p.is_dir() and not p.name.startswith(".") and (p / "model_index.json").exists()),
                  key=lambda p: (p.name != DEFAULT_FOLDER, p.name.lower()))


def _folder_size(path: Path) -> int:
    total = 0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d != ".cache"]
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def check_model(path) -> ModelCheck:
    p = Path(path).expanduser()
    check = ModelCheck(path=str(p), name=p.name)
    if not p.is_dir():
        check.problems.append(f"Folder not found: {p}")
        return check
    index_path = p / "model_index.json"
    if not index_path.exists():
        check.problems.append("model_index.json is missing (this is not a diffusers-format model folder).")
        return check
    try:
        index = _json(index_path)
    except (OSError, ValueError) as exc:
        check.problems.append(f"model_index.json can't be read ({exc}).")
        return check

    check.pipeline_class = str(index.get("_class_name", ""))
    components = {k: v for k, v in index.items()
                  if not k.startswith("_") and isinstance(v, list) and len(v) == 2 and v[0] and v[1]}
    has_fp16_only = False
    for comp in components:
        d = p / comp
        if not d.is_dir():
            check.problems.append(f"Component folder “{comp}/” is missing.")
            continue
        if comp in WEIGHTED_COMPONENTS:
            weights = [f for f in os.listdir(d) if f.endswith(WEIGHT_SUFFIXES)]
            if not weights:
                check.problems.append(f"No weight files in “{comp}/”. The download may be incomplete.")
            elif all(".fp16." in f for f in weights):
                has_fp16_only = True
            if not (d / "config.json").exists():
                check.problems.append(f"“{comp}/config.json” is missing.")
    check.has_safety_checker = "safety_checker" in components
    check.variant = "fp16" if has_fp16_only else None

    try:
        unet_cfg = _json(p / "unet" / "config.json")
        vae_cfg = _json(p / "vae" / "config.json")
        in_ch = int(unet_cfg.get("in_channels", 0))
        if in_ch != 9:
            check.problems.append(
                f"This checkpoint is not inpainting-native (its UNet has {in_ch} input channels; "
                "inpainting needs 9). Install an inpainting checkpoint such as SD 1.5 Inpainting.")
        sample = unet_cfg.get("sample_size", 64)
        sample = sample[0] if isinstance(sample, list) else sample
        factor = 2 ** (len(vae_cfg.get("block_out_channels", [0, 0, 0, 0])) - 1)
        check.native_res = int(sample) * int(factor)
    except (OSError, ValueError, TypeError):
        if not check.problems:
            check.problems.append("UNet or VAE configuration can't be read.")

    if "XL" in check.pipeline_class:
        check.family = "sdxl"
    else:
        try:
            hidden = _json(p / "text_encoder" / "config.json").get("hidden_size")
            check.family = "sd2" if hidden == 1024 else "sd15"
        except (OSError, ValueError):
            check.family = "sd15"

    manifest_path = p / MANIFEST
    if manifest_path.exists():
        try:
            manifest = _json(manifest_path)
            check.manifest = True
            check.name = manifest.get("display_name") or check.name
            check.repo_id = manifest.get("repo_id")
            check.license = manifest.get("license")
            check.installed_at = manifest.get("installed_at")
            check.installed_by = manifest.get("installed_by")
            for item in manifest.get("files", []):
                fp = p / item["path"]
                if not fp.exists():
                    check.problems.append(f"Missing file listed in the install manifest: {item['path']}")
                elif fp.stat().st_size != item.get("size", -1):
                    check.problems.append(f"Size mismatch for {item['path']} (incomplete or modified file).")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            check.warnings.append(f"Install manifest can't be read ({exc}).")
    else:
        check.warnings.append("No install manifest: file integrity can't be verified (folder copied manually).")

    check.size_bytes = _folder_size(p)
    check.ok = not check.problems
    return check


def verify_checksums(path, progress=None, should_stop=None) -> tuple[bool, list[str]]:
    """Recompute SHA-256 for every manifest file. Slow (reads gigabytes)."""
    p = Path(path)
    try:
        manifest = _json(p / MANIFEST)
    except (OSError, ValueError) as exc:
        return False, [f"Manifest unavailable: {exc}"]
    files = [f for f in manifest.get("files", []) if f.get("sha256")]
    bad: list[str] = []
    for i, item in enumerate(files):
        if should_stop and should_stop():
            return False, ["Stopped"]
        if progress:
            progress(i, len(files), item["path"])
        digest = hashlib.sha256()
        try:
            with open(p / item["path"], "rb") as fh:
                for block in iter(lambda: fh.read(1 << 22), b""):
                    digest.update(block)
        except OSError as exc:
            bad.append(f"{item['path']}: {exc}")
            continue
        if digest.hexdigest() != item["sha256"]:
            bad.append(f"{item['path']}: checksum mismatch")
    if progress:
        progress(len(files), len(files), "")
    return not bad, bad


def ai_dependencies() -> dict[str, bool]:
    return {name: importlib.util.find_spec(name) is not None
            for name in ("torch", "diffusers", "transformers", "accelerate", "safetensors")}


def bundled_models_dir() -> Path | None:
    """Models shipped inside the packaged app (Contents/Resources/models), if any."""
    import os
    import sys

    candidates = []
    if os.environ.get("LPS_BUNDLED_MODELS"):
        candidates.append(Path(os.environ["LPS_BUNDLED_MODELS"]))
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        candidates.append(exe.parent.parent / "Resources" / "models")       # macOS .app bundle
        candidates.append(Path(getattr(sys, "_MEIPASS", exe.parent)) / "models")
    for c in candidates:
        if c.is_dir():
            return c
    return None


def all_model_folders(models_dir: Path) -> list[tuple[Path, bool]]:
    """(folder, builtin) for every installed model: the user's model folder first, then built-in ones."""
    found = [(p, False) for p in discover_models(models_dir)]
    bundled = bundled_models_dir()
    if bundled is not None:
        found += [(p, True) for p in discover_models(bundled)]
    return found


def check_any(folder: Path, builtin: bool = False) -> ModelCheck:
    c = check_model(folder)
    c.builtin = builtin
    return c


def resolve_model(models_dir: Path, selected: str = "") -> ModelCheck | None:
    """The selected model folder, else the first valid installed or built-in model.
    Returns the failing check when nothing is valid, or None when nothing is installed."""
    if selected and Path(selected).expanduser().is_dir():
        bundled = bundled_models_dir()
        return check_any(Path(selected), bool(bundled and Path(selected).resolve().is_relative_to(bundled.resolve())))
    first_bad = None
    for folder, builtin in all_model_folders(models_dir):
        c = check_any(folder, builtin)
        if c.ok:
            return c
        first_bad = first_bad or c
    if selected:
        return check_model(selected)
    return first_bad
