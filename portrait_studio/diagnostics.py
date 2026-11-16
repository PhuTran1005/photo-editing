"""Offline self-check: verifiable local readiness checks, no external requests."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from . import __version__, netguard
from .fsutil import IS_MAC, display_path, free_space, human_size, make_private_dir, time_machine_is_excluded

PASS, WARN, FAIL, INFO = "pass", "warn", "fail", "info"


def open_internet_sockets(pids: list[int]) -> tuple[int | None, list[str]]:
    """Count internet sockets held by our processes using lsof (None when lsof is unavailable)."""
    lsof = shutil.which("lsof") or ("/usr/sbin/lsof" if os.path.exists("/usr/sbin/lsof") else None)
    if not lsof or not pids:
        return None, []
    try:
        res = subprocess.run([lsof, "-nP", "-a", "-i", "-p", ",".join(str(p) for p in pids)],
                             capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None, []
    lines = [ln for ln in res.stdout.splitlines()[1:] if ln.strip()]
    return len(lines), lines


class SelfCheck(QObject):
    finished = Signal(dict)
    status = Signal(str)

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.items: list[dict] = []
        self.probe: dict | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._probe_timeout)
        self.running = False

    def add(self, status: str, title: str, detail: str) -> None:
        self.items.append({"status": status, "title": title, "detail": detail})

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        self.items = []
        self.probe = None
        self.started = time.time()
        ctx = self.ctx
        self.status.emit("Checking files and policies…")
        self.add(INFO, "System", f"{platform.platform()} · {platform.machine()} · Python {sys.version.split()[0]} · "
                                 f"app {__version__}")
        # Workspace
        sessions = ctx.settings.sessions_dir
        try:
            make_private_dir(sessions)
            with tempfile.NamedTemporaryFile(dir=sessions, prefix=".lps-selfcheck-", delete=True) as fh:
                fh.write(b"ok")
            free = free_space(sessions)
            self.add(PASS if free > 2e9 else WARN, "Session workspace is writable",
                     f"{display_path(sessions)} · {human_size(free)} free" +
                     ("" if free > 2e9 else " (low: versions need ~5–15 MB each)"))
        except OSError as exc:
            self.add(FAIL, "Session workspace is not writable", f"{display_path(sessions)}: {exc}. Choose another "
                                                                "folder in Settings.")
        # Network guard in this process
        test = netguard.self_test()
        self.add(PASS if test["ok"] else FAIL, "Network guard intercepts outbound attempts (editor process)",
                 test["detail"] + f". Blocked app requests this run: {netguard.blocked_count()}.")
        offline = all(os.environ.get(k) == v for k, v in netguard.OFFLINE_ENV.items())
        self.add(PASS if offline else WARN, "Library offline switches set",
                 "HF_HUB_OFFLINE, TRANSFORMERS_OFFLINE, telemetry opt-outs" if offline else "Some switches missing")
        # Model
        ctx.refresh_model()
        r = ctx.readiness()
        m = ctx.model
        if r["status"] == "demo":
            self.add(WARN, "Demo engine selected", "Generation uses a non-AI fill. Choose a model in Settings.")
        elif m is None:
            self.add(FAIL, "Inpainting model", f"No model folder in {display_path(ctx.settings.models_dir)}. "
                                               "Run install_model.sh once while online.")
        elif not m.ok:
            self.add(FAIL, "Inpainting model", "; ".join(m.problems[:3]))
        else:
            self.add(PASS, "Inpainting model", f"{m.name} · {m.pipeline_class} · {m.native_res} px · "
                                               f"{human_size(m.size_bytes)} · {display_path(m.path)}")
            if m.manifest:
                self.add(PASS, "Model files match the install manifest", "File list and sizes verified (use "
                                                                         "“Verify checksums” for SHA-256).")
            else:
                self.add(WARN, "No install manifest", "Integrity can't be verified for a manually copied model.")
        deps = ctx.deps
        missing = [k for k in ("torch", "diffusers", "transformers") if not deps.get(k)]
        if missing and not ctx.demo:
            self.add(FAIL, "AI libraries", f"Missing: {', '.join(missing)}. Run setup_mac.sh once while online.")
            self._finish()
            return
        if ctx.demo or missing:
            self._finish()
            return
        # Engine probe (imports torch inside the engine process; can take a while the first time)
        self.status.emit("Starting the local engine to check the accelerator…")
        ctx.engine.probed.connect(self._on_probe)
        self._timer.start(180_000)
        ctx.engine.probe()

    def _on_probe(self, ev: dict) -> None:
        if not self.running or self.probe is not None:
            return
        self._timer.stop()
        try:
            self.ctx.engine.probed.disconnect(self._on_probe)
        except (RuntimeError, TypeError):
            pass
        info = ev.get("info", {})
        self.probe = info
        if info.get("torch_error") or info.get("error"):
            self.add(FAIL, "AI libraries load in the engine", info.get("torch_error") or info.get("error"))
        else:
            self.add(PASS, "AI libraries load in the engine",
                     f"torch {info.get('torch')} · diffusers {info.get('diffusers', '?')}")
            if info.get("mps"):
                self.add(PASS, "Accelerator", "Apple GPU available through Metal Performance Shaders (MPS)")
            elif info.get("cuda"):
                self.add(PASS, "Accelerator", "CUDA GPU available")
            else:
                self.add(WARN, "Accelerator", "No GPU backend available: generation runs on the CPU and is slow.")
        guard = self.ctx.engine.guard_active
        self.add(PASS if guard else FAIL, "Network guard active in the engine process",
                 "The inference worker installed the same guard before importing any library." if guard
                 else "The engine did not report an active guard.")
        self._finish()

    def _probe_timeout(self) -> None:
        try:
            self.ctx.engine.probed.disconnect(self._on_probe)
        except (RuntimeError, TypeError):
            pass
        if self.running and self.probe is None:
            self.add(WARN, "Engine check timed out", "The engine did not answer within 3 minutes (first start can be "
                                                     "slow). Try again.")
            self._finish()

    def _finish(self) -> None:
        ctx = self.ctx
        pids = [os.getpid()] + ([ctx.engine.pid] if ctx.engine.pid else [])
        count, lines = open_internet_sockets(pids)
        if count is None:
            self.add(INFO, "Open internet sockets (lsof)", "lsof is not available; skipped.")
        else:
            self.add(PASS if count == 0 else FAIL, "Open internet sockets (lsof)",
                     f"{count} internet socket(s) held by the app's processes (PIDs {', '.join(map(str, pids))})"
                     + ("" if count == 0 else ": " + "; ".join(lines[:3])))
        if IS_MAC:
            excl = time_machine_is_excluded(ctx.settings.sessions_dir)
            if excl is True:
                self.add(PASS, "Time Machine", "Session workspace is excluded from backups.")
            elif excl is False:
                self.add(INFO, "Time Machine", "Session workspace may be included in backups (see Settings).")
        report = {
            "time": time.time(), "duration_s": round(time.time() - self.started, 1), "items": self.items,
            "probe": self.probe, "ok": all(i["status"] != FAIL for i in self.items),
        }
        report["path"] = self._write(report)
        ctx.last_self_check = report
        self.running = False
        self.finished.emit(report)

    def _write(self, report: dict) -> str | None:
        folder = self.ctx.settings.reports_dir
        try:
            make_private_dir(folder)
            path = folder / f"self-check-{time.strftime('%Y%m%d-%H%M%S')}.txt"
            lines = [f"Local Portrait Studio offline self-check · {time.strftime('%Y-%m-%d %H:%M:%S')}",
                     "Generated on this computer; nothing was sent anywhere.", ""]
            for item in report["items"]:
                lines.append(f"[{item['status'].upper():4s}] {item['title']}\n       {item['detail']}")
            lines.append("")
            lines.append("Scope: application-level checks. This is not an OS-wide network audit or a security "
                         "certification.")
            path.write_text("\n".join(lines), encoding="utf-8")
            return str(path)
        except OSError:
            return None
