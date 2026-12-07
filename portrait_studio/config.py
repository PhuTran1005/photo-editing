"""Application folders and user preferences (stored as plain, inspectable JSON)."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .fsutil import atomic_write_json, make_private_dir, read_json


def app_root() -> Path:
    """Root folder for everything the app owns. ``LPS_HOME`` overrides it (tests, studies)."""
    env = os.environ.get("LPS_HOME")
    return Path(env).expanduser() if env else Path.home() / "LocalPortraitStudio"


QUALITY_PRESETS = {
    # name: (label, steps) with the DPM++ 2M Karras sampler
    "fast": ("Fast", 18),
    "balanced": ("Balanced", 25),
    "best": ("Best", 40),
}

# Added to the user's description (when "photo-realism boost" is on) and the default "avoid" text.
PHOTO_SUFFIX = ", professional photograph, photorealistic, natural lighting, realistic fabric texture, sharp focus"
DEFAULT_NEGATIVE = ("cartoon, illustration, painting, cgi, 3d render, blurry, lowres, jpeg artifacts, deformed, "
                    "disfigured, bad anatomy, extra limbs, watermark, text, oversaturated, plastic skin, repetitive pattern, mesh")

STRENGTH_PRESETS = {
    "light": ("Light", 0.35),           # keeps the structure (face edits): adjusts details, not the person
    "subtle": ("Subtle", 0.75),
    "strong": ("Strong", 0.9),
    "replace": ("Replace", 1.0),
}

SOFTNESS_PRESETS = {
    "low": ("Crisp", 0.004),
    "medium": ("Natural", 0.009),
    "high": ("Soft", 0.018),
}


@dataclass
class Settings:
    # Storage
    sessions_dir: str = ""
    models_dir: str = ""
    persist_sessions: bool = True        # write working files to the session folder
    store_prompts: bool = True           # keep prompts in session.json (else memory only)
    clear_on_exit: bool = False
    exclude_from_backup: bool = True     # macOS Time Machine exclusion for the workspace
    # Engine
    engine: str = "diffusion"            # "diffusion" | "demo" (non-AI, for UI testing)
    model_path: str = ""                 # "" = first valid model in models_dir
    device: str = "auto"                 # auto | mps | cuda | cpu
    precision: str = "auto"              # auto | half | full
    memory_saver: bool = True            # attention slicing
    preload_model: bool = True           # load model in the background when a photo is opened
    safety_filter: bool = True           # use the checkpoint's safety checker if it ships one
    # Editing defaults
    quality: str = "balanced"
    strength: str = "replace"
    softness: str = "medium"
    guidance: float = 7.5
    results_per_run: int = 1
    negative_prompt: str = DEFAULT_NEGATIVE
    photo_boost: bool = True             # append PHOTO_SUFFIX to the description
    preflight: bool = True               # show the pre-flight summary before every run
    # Appearance
    theme: str = "system"                # system | light | dark
    reduce_motion: str = "system"        # system | on | off
    # Export defaults
    last_export_dir: str = ""
    export_format: str = "png"
    export_size: int = 512
    strip_metadata: bool = True
    ai_note: bool = False
    # First-run experience
    onboarded: bool = False              # Setup Assistant was completed or dismissed
    seen_editor_tips: bool = False
    show_advanced: bool = False          # advanced engine/study settings visible
    # Research study mode
    study_mode: bool = False
    study_consent: bool = False
    participant_id: str = ""
    privacy_ui: str = "lifecycle"        # lifecycle | minimal  (study condition)
    ask_acceptability: bool = True


# Defaults from earlier versions that are upgraded automatically if the user never changed them.
OLD_DEFAULTS = {"negative_prompt": "blurry, distorted, deformed, disfigured, extra limbs, low quality, watermark, text"}


class SettingsStore:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else app_root()
        self.path = self.root / "settings.json"
        self.data = Settings()
        self.load_error: str | None = None
        self.load()

    # -- persistence -------------------------------------------------------------
    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = read_json(self.path)
        except (OSError, ValueError) as exc:
            self.load_error = f"Preferences file could not be read ({exc}); defaults are used."
            return
        defaults = Settings()
        for f in fields(Settings):
            if f.name in raw:
                value = raw[f.name]
                if OLD_DEFAULTS.get(f.name) == value:      # untouched old default: take the improved one
                    continue
                expected = type(getattr(defaults, f.name))
                if expected is float and isinstance(value, int):
                    value = float(value)
                if isinstance(value, expected):
                    setattr(self.data, f.name, value)

    def save(self) -> None:
        make_private_dir(self.root)
        atomic_write_json(self.path, asdict(self.data))

    def update(self, **changes) -> set[str]:
        changed = set()
        for key, value in changes.items():
            if not hasattr(self.data, key):
                raise KeyError(key)
            if getattr(self.data, key) != value:
                setattr(self.data, key, value)
                changed.add(key)
        if changed:
            self.save()
        return changed

    # -- folders -----------------------------------------------------------------
    @property
    def sessions_dir(self) -> Path:
        return Path(self.data.sessions_dir).expanduser() if self.data.sessions_dir else self.root / "Sessions"

    @property
    def models_dir(self) -> Path:
        return Path(self.data.models_dir).expanduser() if self.data.models_dir else self.root / "Models"

    @property
    def reports_dir(self) -> Path:
        return self.root / "Reports"

    @property
    def study_dir(self) -> Path:
        return self.root / "Study"

    def ensure_dirs(self) -> None:
        make_private_dir(self.root)
        make_private_dir(self.sessions_dir)
        self.models_dir.mkdir(parents=True, exist_ok=True)

    @property
    def steps(self) -> int:
        return QUALITY_PRESETS.get(self.data.quality, QUALITY_PRESETS["balanced"])[1]
