"""Application state shared by all views (the stores described in the design spec)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from . import netguard
from .config import SettingsStore
from .engine.client import EngineClient
from .engine.models import ModelCheck, ai_dependencies, find_parser, resolve_model
from .fsutil import display_path, make_private_dir, time_machine_exclude
from .session import Session


class StudyLog:
    """Local-only interaction log for consented research sessions. Never stores prompts or images."""

    def __init__(self, ctx: "AppContext"):
        self.ctx = ctx

    @property
    def active(self) -> bool:
        s = self.ctx.settings.data
        return s.study_mode and s.study_consent and bool(s.participant_id.strip())

    @property
    def path(self) -> Path:
        pid = "".join(ch for ch in self.ctx.settings.data.participant_id if ch.isalnum() or ch in "-_") or "P"
        return self.ctx.settings.study_dir / f"{pid}_{time.strftime('%Y%m%d')}.jsonl"

    def log(self, event: str, **fields) -> None:
        if not self.active:
            return
        record = {"t": round(time.time(), 3), "event": event,
                  "participant": self.ctx.settings.data.participant_id,
                  "condition": self.ctx.settings.data.privacy_ui,
                  "session": self.ctx.session.id if self.ctx.session else None, **fields}
        try:
            make_private_dir(self.path.parent)
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        except OSError:
            pass


class AppContext(QObject):
    sessionChanged = Signal()       # a session was opened or closed
    sessionUpdated = Signal()       # versions, exports or files changed
    modelStatusChanged = Signal()
    settingsChanged = Signal(set)
    netguardChanged = Signal()
    toastRequested = Signal(str, str)

    ENGINE_KEYS = {"engine", "model_path", "device", "precision", "memory_saver", "safety_filter", "models_dir"}

    def __init__(self, settings: SettingsStore | None = None, parent=None):
        super().__init__(parent)
        self.settings = settings or SettingsStore()
        self.settings.ensure_dirs()
        self.engine = EngineClient(self)
        self.session: Session | None = None
        self.model: ModelCheck | None = None
        self.deps = ai_dependencies()
        self.started_at = time.time()
        # folder -> {"root": sessions root, "protect": original + export paths}, for "clear on quit"
        self.sessions_this_run: dict[Path, dict] = {}
        self.last_self_check: dict | None = None
        self.backup_excluded: bool | None = None
        self.seconds_per_step: dict[str, float] = {}     # measured on this Mac, per engine configuration
        self.study = StudyLog(self)
        netguard.add_listener(lambda _ev: self.netguardChanged.emit())
        self.engine.loaded.connect(lambda _info: self.modelStatusChanged.emit())
        self.engine.stateChanged.connect(lambda _s: self.modelStatusChanged.emit())
        self.refresh_model()
        self.apply_backup_exclusion()

    # -- model readiness ---------------------------------------------------------
    def refresh_model(self) -> None:
        self.deps = ai_dependencies()
        s = self.settings
        self.model = None if s.data.engine == "demo" else resolve_model(s.models_dir, s.data.model_path)
        # Portrait analysis (precise face protection, smart select) needs the helper model + AI libraries.
        has_libs = self.deps.get("torch") and self.deps.get("transformers")
        self.parser = find_parser(s.models_dir) if has_libs else None
        self.engine.invalidate(self.engine_key())
        self.modelStatusChanged.emit()

    @property
    def demo(self) -> bool:
        return self.settings.data.engine == "demo"

    def readiness(self) -> dict:
        """What the UI may claim about generation readiness. Never claims READY without evidence."""
        if self.demo:
            return {"status": "demo", "ok": True, "title": "Demo engine (non-AI)",
                    "detail": "A built-in non-AI fill for trying the interface. Switch to a model in Settings."}
        missing = [k for k in ("torch", "diffusers", "transformers") if not self.deps.get(k)]
        if missing:
            return {"status": "deps", "ok": False, "title": "AI libraries not installed",
                    "detail": f"Missing: {', '.join(missing)}. Run setup_mac.sh once while online."}
        if self.model is None:
            return {"status": "missing", "ok": False, "title": "No model installed",
                    "detail": f"No inpainting model found in {display_path(self.settings.models_dir)}."}
        if not self.model.ok:
            return {"status": "invalid", "ok": False, "title": "Model files need attention",
                    "detail": self.model.problems[0] if self.model.problems else "Model check failed."}
        loaded = self.engine.loaded_key == self.engine_key()
        return {"status": "ready", "ok": True, "title": self.model.name, "loaded": loaded,
                "detail": f"{self.model.summary()} · {'loaded in memory' if loaded else 'loads on first use'}"}

    def engine_key(self) -> str:
        s = self.settings.data
        if self.demo:
            return "demo"
        path = self.model.path if self.model else ""
        return "|".join(str(v) for v in ("diffusion", path, s.device, s.precision, s.memory_saver, s.safety_filter))

    def engine_config(self) -> dict:
        s = self.settings.data
        if self.demo:
            return {"key": "demo", "engine": "demo"}
        m = self.model
        return {"key": self.engine_key(), "engine": "diffusion", "model_path": m.path, "device": s.device,
                "precision": s.precision, "variant": m.variant, "has_safety_checker": m.has_safety_checker,
                "safety_filter": s.safety_filter, "family": m.family, "native_res": m.native_res,
                "memory_saver": s.memory_saver}

    @property
    def native_res(self) -> int:
        return 512 if self.demo or self.model is None else self.model.native_res

    def model_label(self) -> str:
        if self.demo:
            return "Demo engine (non-AI)"
        return self.model.name if self.model else "No model"

    def available_models(self) -> list[ModelCheck]:
        from .engine.models import all_model_folders, check_any

        return [check_any(p, builtin) for p, builtin in all_model_folders(self.settings.models_dir)]

    def preload(self) -> None:
        if self.settings.data.preload_model and self.readiness()["ok"] and not self.engine.busy:
            self.engine.load(self.engine_config())

    # -- settings ----------------------------------------------------------------
    def update_settings(self, **changes) -> set[str]:
        changed = self.settings.update(**changes)
        if changed & self.ENGINE_KEYS:
            self.refresh_model()
        if "sessions_dir" in changed:
            self.settings.ensure_dirs()
            self.apply_backup_exclusion()
        if "exclude_from_backup" in changed:
            self.apply_backup_exclusion()
        if changed:
            self.settingsChanged.emit(changed)
        return changed

    def apply_backup_exclusion(self) -> None:
        if self.settings.data.exclude_from_backup:
            self.backup_excluded = time_machine_exclude(self.settings.sessions_dir)
        else:
            self.backup_excluded = None

    # -- sessions ----------------------------------------------------------------
    def open_session(self, session: Session) -> None:
        if self.session is not None:
            self.session.close()
        self.session = session
        if session.dir:
            self.sessions_this_run[session.dir] = {"root": session.sessions_root,
                                                   "protect": session.protected_paths}
        self.study.log("session_open", persist=session.persist, resumed=bool(session.edits))
        self.sessionChanged.emit()
        self.preload()

    def close_session(self) -> None:
        if self.session is not None:
            self.study.log("session_close", versions=len(self.session.edits), exports=len(self.session.exports))
            if self.session.dir in self.sessions_this_run:
                self.sessions_this_run[self.session.dir]["protect"] = self.session.protected_paths
            self.session.close()
        self.session = None
        self.sessionChanged.emit()

    def blocked_count(self) -> int:
        return netguard.blocked_count()
